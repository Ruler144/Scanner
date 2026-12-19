"""Exercise the real on-disk archive with temporary synthetic fixtures."""
import stat
import subprocess
import sys
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from radio.archive import Archive, StorageLimit
from radio.model import Channel, Clip

CHANNEL = Channel(name="Dispatch", system="North", department="Valley", site="Ridge",
                  talkgroup="430", unit="002", hz=851_600_000, modulation="P25", kind="trunked")
PCM = b"\x00\x01\x00\xff" * 1_000  # quarter second of manufactured samples
CALL = Clip(1_700_000_000.125, CHANNEL, ("packet_gap",), PCM)
BUDGET = 8 << 20


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "demo"
        self.start()

    def start(self, budget=BUDGET, reserve=0):
        if hasattr(self, "store"):
            self.store.close()
        self.store = Archive(self.root, "demo", budget, reserve)
        self.addCleanup(self.store.close)

    def assert_playable(self, id, data):
        with wave.open(str(self.store.path(id)), "rb") as wav:
            self.assertEqual(wav.getnchannels(), 1)
            self.assertEqual(wav.getsampwidth(), 2)
            self.assertEqual(wav.getframerate(), 8000)
            self.assertEqual(wav.getnframes(), len(data) // 2)
            self.assertEqual(wav.readframes(len(data)), data)

    def test_roundtrip_permissions_and_restart(self):
        id = self.store.save(CALL)
        self.assertRegex(id, r"^[0-9a-f]{32}$")
        path = self.store.path(id)
        self.assertEqual(path.name, id + ".wav")
        for directory in (self.root, path.parent):
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        for file in (path, path.with_name("index.sqlite3")):
            self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
        self.store.bookmark(id, True)
        self.start()
        self.assert_playable(id, PCM)
        expected = dict(asdict(CHANNEL), id=id, start=CALL.start, duration=0.25,
                        bookmarked=True, flags=["packet_gap"], source="demo")
        self.assertEqual(self.store.search(), [expected])
        self.store.bookmark(id, False)
        self.assertEqual(self.store.search(bookmarked=True), [])

    def test_one_writer_and_source_per_archive(self):
        self.store.save(CALL)
        with self.assertRaises(BlockingIOError):
            Archive(self.root, "demo", BUDGET, 0)
        self.store.close()
        with self.assertRaises(ValueError):
            Archive(self.root, "hardware", BUDGET, 0)
        self.start()
        self.assertEqual(self.store.search()[0]["source"], "demo")

    def test_symbolic_link_and_private_directory_checks(self):
        other = self.root.parent / "other"
        other.mkdir(mode=0o700)
        alias = self.root.parent / "hardware"
        alias.symlink_to(other)
        with self.assertRaises(PermissionError):
            Archive(alias, "hardware", BUDGET, 0)
        self.assertFalse((other / "archive").exists())
        other.chmod(0o755)
        with self.assertRaises(PermissionError):
            Archive(other, "demo", BUDGET, 0)

    def test_untrusted_labels_and_ids(self):
        injection = """../<script>alert(1)</script>' OR 1=1 --"""
        id = self.store.save(replace(CALL, channel=replace(CHANNEL, name=injection)))
        self.store.save(CALL)
        self.assertEqual([row["id"] for row in self.store.search(name=injection)], [id])
        self.assertEqual(self.store.search(system=injection), [])
        self.assertEqual(self.store.path(id).parent, self.root / "archive")
        for bad in ("", ".", "../index.sqlite3", id + "\n", "a" * 32, "/etc/passwd", "\x00"):
            with self.subTest(bad=bad):
                with self.assertRaises(KeyError):
                    self.store.path(bad)
                with self.assertRaises(KeyError):
                    self.store.bookmark(bad, True)

    def test_no_overwrite_or_link_following(self):
        id = self.store.save(CALL)
        path = self.store.path(id)
        with patch("radio.archive.secrets.token_hex", return_value=id):
            with self.assertRaises(FileExistsError):
                self.store.save(replace(CALL, pcm=b"\x01\x02"))
        self.assert_playable(id, PCM)
        duplicate = path.with_suffix(".duplicate")
        path.rename(duplicate)
        with self.assertRaises(KeyError):
            self.store.path(id)
        path.symlink_to(duplicate)
        with self.assertRaises(KeyError):
            self.store.path(id)

    def test_budget_and_disk_reserve(self):
        first = self.store.save(CALL)
        used = self.store.stats(1)["used"]
        self.start(budget=used + len(PCM))
        with self.assertRaises(StorageLimit):
            self.store.save(CALL)
        self.assertTrue(self.store.stats(1)["limited"])
        self.assertEqual(self.store.stats(1)["used"], used)
        self.assert_playable(first, PCM)
        reserve = 1 << 20
        self.start(reserve=reserve)
        with patch("radio.archive.shutil.disk_usage", return_value=SimpleNamespace(free=reserve)):
            with self.assertRaises(StorageLimit):
                self.store.save(CALL)
            self.assertTrue(self.store.stats(1)["limited"])
        self.store.save(CALL)
        self.assertEqual(self.store.stats(1)["count"], 2)
        self.assertFalse(self.store.stats(1)["limited"])

    def test_retention_preview_excludes_bookmarks_and_exact_cutoff(self):
        old = self.store.save(CALL)
        saved = self.store.save(CALL)
        self.store.bookmark(saved, True)
        cutoff = CALL.start + 1
        self.store.save(replace(CALL, start=cutoff))
        self.store.save(replace(CALL, start=cutoff + 1))
        with patch("radio.archive.time", return_value=cutoff + 86400):
            stats = self.store.stats(1)
            self.assertEqual(stats["eligible_count"], 1)
            self.assertEqual(stats["eligible_bytes"], self.store.path(old).stat().st_size)
            self.store.bookmark(old, True)
            self.assertEqual(self.store.stats(1)["eligible_count"], 0)
        self.assertEqual(len(self.store.search()), 4)
        self.assert_playable(saved, PCM)
        self.assert_playable(old, PCM)

    def test_exact_filters_and_pagination(self):
        first = self.store.save(CALL)
        second = self.store.save(replace(CALL, start=CALL.start + 1,
                                        channel=Channel(hz=155_300_000)))
        self.assertEqual(self.store.search(limit=1)[0]["id"], second)
        self.assertEqual(self.store.search(offset=1)[0]["id"], first)
        self.assertEqual(self.store.search(limit=-1), [])
        self.assertEqual(self.store.search(start=CALL.start, end=CALL.start + 1)[0]["id"], first)
        self.assertFalse(self.store.search(end=CALL.start))
        for key in ("name", "system", "talkgroup", "unit", "hz"):
            result = self.store.search(**{key: getattr(CHANNEL, key)})
            self.assertEqual([row["id"] for row in result], [first])
        self.assertEqual(self.store.search(source="hardware"), [])
        self.assertEqual(len(self.store.search(source="demo")), 2)

    def test_utc_ranges_across_chicago_clock_changes(self):
        zone = ZoneInfo("America/Chicago")
        fall = datetime(2025, 11, 2, 1, 30, tzinfo=zone)
        first, second = (fall.replace(fold=i).timestamp() for i in (0, 1))
        self.assertEqual(second - first, 3600)
        early = self.store.save(replace(CALL, start=first))
        late = self.store.save(replace(CALL, start=second))
        self.assertEqual([r["id"] for r in self.store.search(end=second)], [early])
        self.assertEqual([r["id"] for r in self.store.search(start=second)], [late])
        with patch("radio.archive.time", return_value=second):
            self.assertEqual([r["count"] for r in self.store.history()], [1, 1])
        spring = datetime(2025, 3, 9, 1, 59, 59, tzinfo=zone)
        third = self.store.save(replace(CALL, start=spring.timestamp() + 1))
        record = self.store.search(end=first)[0]
        self.assertEqual(record["id"], third)
        self.assertEqual(datetime.fromtimestamp(record["start"], zone).hour, 3)

    def test_48_hour_history_groups_voice_hops_and_distinguishes_conventional(self):
        self.store.save(CALL)
        unknown = self.store.save(replace(CALL, channel=Channel()))
        self.store.save(replace(CALL, channel=replace(CHANNEL, hz=856_000_000)))
        self.store.save(replace(CALL, start=CALL.start - 48 * 3600))
        for hz in (150_000_000, 154_000_000):
            ch = Channel(system="North", name="Analog", hz=hz, kind="conventional")
            self.store.save(replace(CALL, channel=ch))
        with patch("radio.archive.time", return_value=CALL.start):
            rows = self.store.history()
        self.assertEqual(len(rows), 4)
        missing = next(r for r in rows if r["kind"] == "unknown")
        matching = self.store.search(start=missing["start"], end=missing["start"] + 3600,
                                     kind=missing["kind"])
        self.assertEqual([r["id"] for r in matching], [unknown])
        self.assertEqual({r["hz"] for r in rows}, {None, 150_000_000, 154_000_000})
        group = next(r for r in rows if r["talkgroup"] == "430")
        self.assertEqual(group["count"], 2)
        self.assertEqual(group["seconds"], 0.5)
        self.assertEqual(group["start"] % 3600, 0)

    def test_abrupt_exit_recovers_whole_samples_and_never_serves_header_only(self):
        self.store.close()
        script = """
import os, sys
from radio import archive
from radio.model import Channel, Clip
real_write = archive._write
def crash(fd, data):
    if data == b'12345678':
        real_write(fd, data[:int(sys.argv[2])])
        os._exit(57)
    real_write(fd, data)
archive._write = crash
store = archive.Archive(sys.argv[1], 'demo', 8 << 20, 0)
store.save(Clip(1, Channel(name='Example'), ('packet_gap',), b'12345678'))
"""
        for size in (5, 8, 0):
            proc = subprocess.run([sys.executable, "-c", script, str(self.root), str(size)],
                                  timeout=10, check=False)
            self.assertEqual(proc.returncode, 57)
        self.start()
        rows = self.store.search()
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertIn("packet_gap", row["flags"])
            self.assertIn("interrupted", row["flags"])
            expected = b"1234" if "truncated" in row["flags"] else b"12345678"
            self.assert_playable(row["id"], expected)
        self.assertEqual(self.store.stats(1)["damaged"], 1)
        self.start()
        self.assertEqual(self.store.search(), rows)

    def test_parallel_access(self):
        def one(index):
            id = self.store.save(replace(CALL, start=CALL.start + index))
            self.store.bookmark(id, True)
            self.assert_playable(id, PCM)
            self.assertGreater(self.store.stats(1)["count"], 0)
            self.assertTrue(self.store.search(bookmarked=True))
            return id

        with ThreadPoolExecutor(4) as pool:
            ids = list(pool.map(one, range(24)))
        self.assertEqual([r["id"] for r in self.store.search(bookmarked=True)], ids[::-1])

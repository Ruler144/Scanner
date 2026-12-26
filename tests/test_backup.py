"""Synthetic stopped backups, offline integrity checks and recovery drills."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from tests.actions import perform
from radio.archive import Archive
from radio.auth import Auth, setup
from radio.daily import Daily
from radio.health import Health
from radio.jobs import Jobs
from radio.model import Channel, Clip
from radio.roots import validate_root
from tests.test_jobs import exchange, private, WORD
from tools import backup

PASS = "synthetic backup owner"
STAMP = 1739999880.125
PCM = b"\x01\x00" * 8000


def contents(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def execute(path, statement):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(statement)


class BackupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as directory:
            setup(Path(directory), PASS)
            cls.owner = (Path(directory) / "owner.hash").read_bytes()

    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.base / "live"
        self.snapshot = self.base / "backup"
        self.restored = self.base / "restore"
        self.data = self.root / "demo"
        self.index = self.data / "archive/index.sqlite3"
        self.root.mkdir(mode=0o700)
        validate_root(self.root, "demo", initialize=True)
        private(self.root / "owner.hash", self.owner)
        with closing(Archive(self.data, "demo", 16 << 20, 0)) as archive:
            self.key = archive.save(Clip(STAMP, Channel(name="Training"), (), PCM))
            self.wav = archive.path(self.key)
            archive.bookmark(self.key, True)

    def derivatives(self):
        with closing(Archive(self.data, "demo", 16 << 20, 0)) as archive:
            health = Health(self.data)
            health.event("gap", STAMP)
            health._persist(STAMP)
            daily = Daily(self.data, archive, health)
            inbox, results = exchange(self.base)
            ready = dict(time=time.time(), mode="demo", models={"tiny.en": 123},
                         hashes={"tiny.en": "a" * 64})
            private(results / "ready.json", json.dumps(ready).encode())
            with closing(Jobs(self.data, "demo", archive, inbox, results)) as jobs:
                daily.enable(jobs)
                jobs.configure({"mode": "demand", "summary": True})
                perform(jobs, self.key, "queue")
                jobs.tick()
                job = json.loads(next(inbox.glob("*.json")).read_bytes())
                reply = job | dict(status="ok", data=WORD, elapsed=2.0, rss=10)
                private(results / (job["token"] + ".json"), json.dumps(reply).encode())
                jobs.tick()
                jobs.correct(self.key, 0, "Owner correction", jobs.transcript(self.key)["revision"])
                removed = archive.save(Clip(STAMP + 86400, Channel(), (), PCM))
                perform(jobs, removed, "remove")
                daily.schedule(True, "03:17")
                daily.generate("2025-02-19")
                return removed

    def create(self):
        return backup.create(self.root, self.snapshot, "demo")

    def refused(self):
        with self.assertRaises((OSError, ValueError, sqlite3.Error)):
            self.create()
        self.assertFalse(self.snapshot.exists())

    def test_independent_recovery_with_derived_data_and_login(self):
        removed = self.derivatives()
        original = contents(self.root)
        before = {p: p.stat().st_ctime_ns for p in self.root.rglob("*")}
        digest = self.create()
        self.assertEqual(original, contents(self.root))
        self.assertEqual(before, {p: p.stat().st_ctime_ns for p in self.root.rglob("*")})
        self.assertEqual(digest, hashlib.sha256((self.snapshot / backup.MANIFEST).read_bytes()).hexdigest())
        with self.assertRaises(ValueError):
            validate_root(self.snapshot, "demo")
        self.root.rename(self.base / "offline")
        backup.verify(self.snapshot, "demo", digest)
        backup.restore(self.snapshot, self.restored, "demo", digest)
        validate_root(self.restored, "demo")
        self.assertEqual(contents(self.restored), original)
        for root in (self.snapshot, self.restored):
            for item in (root, *root.rglob("*")):
                self.assertEqual(stat.S_IMODE(item.stat().st_mode), 0o700 if item.is_dir() else 0o600)
                self.assertEqual(item.stat().st_uid, os.geteuid())
        self.assertTrue(Auth(self.restored, False).login(PASS))
        data = self.restored / "demo"
        with closing(Archive(data, "demo", 16 << 20, 0)) as archive:
            item = archive.get(self.key)
            self.assertTrue(item["bookmarked"])
            self.assertEqual(item["start"], STAMP)
            self.assertEqual(archive.path(self.key).read_bytes()[44:], PCM)
            health = Health(data)
            self.assertEqual(health.coverage(STAMP - 60, STAMP + 60)["gaps"], 1)
            daily = Daily(data, archive, health)
            exchange_root = self.base / "fresh"
            exchange_root.mkdir(mode=0o700)
            with closing(Jobs(data, "demo", archive, *exchange(exchange_root))) as jobs:
                daily.enable(jobs)
                view = jobs.transcript(self.key)
                self.assertEqual(view["original"], WORD)
                self.assertEqual(view["segments"][0]["text"], "Owner correction")
                self.assertEqual(len(view["edits"]), 1)
                self.assertTrue(jobs.transcript(removed)["removed"])
                self.assertTrue(jobs.suppressed("2025-02-20"))
                self.assertEqual(daily.schedule()["clock"], "03:17")
                self.assertTrue(daily.schedule()["enabled"])
                with closing(sqlite3.connect(daily.path)) as db:
                    self.assertEqual(db.execute("SELECT day FROM reports").fetchall(), [("2025-02-19",)])

    def test_trial_rejects_protected_backup_and_quarantined_roots(self):
        digest = self.create()
        backup.restore(self.snapshot, self.restored, "demo", digest)
        for root in (self.root, self.snapshot, self.restored):
            before = contents(root)
            with self.subTest(root=root), self.assertRaises(RuntimeError):
                Auth(root, trial=True)
            self.assertEqual(before, contents(root))

        trial = self.base / ".radio-demo"
        trial.mkdir(mode=0o700)
        self.assertTrue(Auth(trial, trial=True).login(""))
        (trial / "demo").mkdir(mode=0o700)
        self.assertTrue(Auth(trial, trial=True).login(""))
        for marker in (backup.INCOMPLETE, backup.MANIFEST, ".relay-mode", "owner.hash"):
            private(trial / marker, b"")
            with self.subTest(marker=marker), self.assertRaises(RuntimeError):
                Auth(trial, trial=True)
            (trial / marker).unlink()
        (trial / "demo").rmdir()
        (trial / "demo").symlink_to(self.data)
        with self.assertRaises(RuntimeError):
            Auth(trial, trial=True)

    def test_pending_report_notification_roundtrip_and_replay(self):
        self.derivatives()
        day = "2025-02-19"
        with closing(Archive(self.data, "demo", 16 << 20, 0)) as archive:
            def unavailable(_):
                raise OSError("simulated unavailable daily database")

            with closing(Jobs(self.data, "demo", archive, self.base / "inbox",
                              self.base / "results", on_change=unavailable)) as jobs:
                with self.assertRaises(OSError):
                    jobs.correct(self.key, 0, "Second correction", jobs.transcript(self.key)["revision"])
                self.assertTrue(jobs.report_pending(day))
        digest = self.create()
        backup.restore(self.snapshot, self.restored, "demo", digest)
        data = self.restored / "demo"
        new_exchange = self.base / "fresh"
        new_exchange.mkdir(mode=0o700)
        with closing(Archive(data, "demo", 16 << 20, 0)) as archive:
            daily = Daily(data, archive, Health(data))
            with closing(Jobs(data, "demo", archive, *exchange(new_exchange),
                              on_remove=daily.remove, on_change=daily.changed)) as jobs:
                daily.enable(jobs)
                self.assertTrue(jobs.report_pending(day))
                jobs.tick()
                self.assertFalse(jobs.report_pending(day))
                self.assertEqual(jobs.transcript(self.key)["segments"][0]["text"], "Second correction")
                with closing(sqlite3.connect(daily.path)) as db:
                    row = db.execute("SELECT state,generation FROM reports WHERE day=?", (day,)).fetchone()
                    self.assertEqual(row, ("pending", 2))

    def test_pending_report_schema_data_and_required_v2_table(self):
        self.derivatives()
        path = self.data / "jobs.sqlite3"
        execute(path, "INSERT INTO report_changes VALUES ('2025-02-30',0)")
        self.refused()
        execute(path, "DROP TABLE report_changes")
        execute(path, "CREATE TABLE report_changes(day TEXT PRIMARY KEY, removed INTEGER)")
        execute(path, "INSERT INTO report_changes VALUES ('2025-02-19',2)")
        self.refused()
        execute(path, "ALTER TABLE report_changes RENAME COLUMN removed TO wrong")
        self.refused()
        execute(path, "DROP TABLE report_changes")
        # Only jobs schema 1 can predate the additive migration.
        self.refused()

    def test_missing_v2_columns_and_partial_migrations(self):
        self.derivatives()
        for filename, table, column in (
            ("jobs", "settings", "scope"), ("jobs", "jobs", "reason"),
            ("jobs", "jobs", "request_id"), ("jobs", "jobs", "scope"),
            ("daily", "reports", "snapshot"), ("daily", "reports", "request_id"),
            ("daily", "reports", "abstentions"), ("daily", "progress", "scope"),
        ):
            with self.subTest(filename=filename, table=table, column=column):
                path = self.data / (filename + ".sqlite3")
                execute(path, f"ALTER TABLE {table} RENAME COLUMN {column} TO wrong")
                self.refused()
                execute(path, f"ALTER TABLE {table} RENAME COLUMN wrong TO {column}")
        for name in ("jobs.sqlite3", "daily.sqlite3"):
            execute(self.data / name, "PRAGMA user_version=1")
            self.refused()
            execute(self.data / name, "PRAGMA user_version=2")
        execute(self.data / "jobs.sqlite3", "UPDATE settings SET scope=''")
        self.refused()

    def test_command_line_without_ai_or_project_dependencies(self):
        script = Path(backup.__file__).resolve()

        def run(*args, success=True):
            result = subprocess.run([sys.executable, "-ISB", script, *args], capture_output=True,
                                    text=True, cwd=self.base, timeout=15)
            self.assertEqual(result.returncode == 0, success, result.stderr)
            self.assertNotIn(self.owner.decode(), result.stdout + result.stderr)
            self.assertNotIn(self.key, result.stdout + result.stderr)
            return result.stdout.strip()

        run("create", "demo", self.root, self.snapshot, success=False)
        digest = run("create", "demo", self.root, self.snapshot, "--stopped")
        self.assertRegex(digest, "^[0-9a-f]{64}$")
        run("verify", "demo", self.snapshot, "--sha256", digest)
        run("restore", "demo", self.snapshot, self.restored, "--sha256", digest, success=False)
        run("restore", "demo", self.snapshot, self.restored, "--sha256", digest, "--stopped")
        self.assertEqual(contents(self.root), contents(self.restored))

    def test_locked_archive_foreign_modes_and_v2_marker(self):
        with closing(Archive(self.data, "demo", 16 << 20, 0)):
            self.refused()
        for marker in (b"relay-v2 hardware data\n", b"relay-v2 demo inbox\n", b"relay-v3 demo data\n"):
            private(self.root / ".relay-mode", marker)
            self.refused()
        private(self.root / ".relay-mode", b"relay-v2 demo data\n")
        execute(self.index, "UPDATE calls SET source='hardware'")
        self.refused()
        execute(self.index, "UPDATE calls SET source='demo'")
        execute(self.index, "UPDATE archive SET source='hardware'")
        self.refused()

    def test_other_mode_requires_an_independent_synthetic_root(self):
        hardware = self.base / "fake-hardware"
        hardware.mkdir(mode=0o700)
        validate_root(hardware, "hardware", initialize=True)
        private(hardware / "owner.hash", self.owner)
        with closing(Archive(hardware / "hardware", "hardware", 16 << 20, 0)) as archive:
            archive.save(Clip(STAMP, Channel(), (), PCM))
        digest = backup.create(hardware, self.snapshot, "hardware")
        with self.assertRaises((OSError, ValueError)):
            backup.restore(self.snapshot, self.restored, "demo", digest)
        backup.restore(self.snapshot, self.restored, "hardware", digest)
        self.assertEqual(contents(self.restored), contents(hardware))

    def test_traversal_alias_overlap_and_existing_destinations(self):
        alias = self.base / "alias"
        alias.symlink_to(self.root)
        for source, target in ((alias, self.snapshot), (self.data / "..", self.snapshot),
                               (self.root, alias / "new"), (self.root, self.root),
                               (self.root, self.index.parent / "new"),
                               (self.root, self.root / ".." / "new")):
            with self.subTest(source=source, target=target), self.assertRaises((OSError, ValueError)):
                backup.create(source, target, "demo")
        original = contents(self.root)
        digest = self.create()
        for target in (self.root, self.snapshot, self.snapshot / "into-backup", self.data / "nested"):
            with self.subTest(target=target), self.assertRaises((OSError, ValueError)):
                backup.restore(self.snapshot, target, "demo", digest)
        self.assertEqual(contents(self.root), original)
        backup.verify(self.snapshot, "demo", digest)

    def test_files_must_be_private_single_link_and_regular(self):
        for item in (self.wav, self.root / "owner.hash", self.index, self.data):
            with self.subTest(item=item):
                original = item.stat().st_mode
                item.chmod(0o755 if item.is_dir() else 0o644)
                self.refused()
                item.chmod(original)
                saved = item.rename(self.base / "linked")
                item.symlink_to(saved)
                self.refused()
                item.unlink()
                saved.rename(item)
        (self.base / "linked").hardlink_to(self.wav)
        self.refused()

    def test_bad_owner_journals_and_unexpected_files(self):
        for item in (self.root / ".migration-v2", self.data / "inbox", self.index.parent / "index.sqlite3-wal",
                     self.data / "jobs.sqlite3-journal", self.index.parent / ("e"*32 + ".wav")):
            private(item, b"x")
            self.refused()
            item.unlink()
        private(self.root / "owner.hash", b"$argon2id$invalid")
        self.refused()

    def test_unpublished_or_damaged_recordings_and_databases(self):
        execute(self.index, "UPDATE calls SET state='pending'")
        self.refused()
        execute(self.index, "UPDATE calls SET state='ready'")
        original = self.wav.read_bytes()
        self.wav.unlink()
        self.refused()
        for invalid in (original[:-2], b"bad!" + original[4:]):
            private(self.wav, invalid)
            self.refused()
        private(self.wav, original)
        execute(self.index, "PRAGMA user_version=2")
        self.refused()
        private(self.index, b"corrupt sqlite")
        self.refused()

    def test_interrupted_writes_do_not_block_backup_or_restore(self):
        # Process death at two points: before the WAV exists, and with a
        # partial header. Startup marks both as damaged.
        lost, partial = "a"*32, "b"*32
        for key in (lost, partial):
            execute(self.index, f"""INSERT INTO calls(id,source,start,kind,name,system,department,site,
                    talkgroup,unit,hz,modulation,flags,size) VALUES ('{key}','demo',{STAMP},'unknown',
                    '','','','','','',NULL,'','[]',16044)""")
        fragment = self.index.parent / (partial + ".wav")
        private(fragment, b"RIFF\x00")
        self.refused()  # not yet recovered
        with closing(Archive(self.data, "demo", 16 << 20, 0)) as archive:
            self.assertEqual(archive.stats(1)["damaged"], 2)
        before = contents(self.root)
        digest = backup.create(self.root, self.snapshot, "demo")
        backup.restore(self.snapshot, self.restored, "demo", digest)
        self.assertEqual(contents(self.restored), before)
        with closing(Archive(self.restored / "demo", "demo", 16 << 20, 0)) as archive:
            self.assertEqual([row["id"] for row in archive.search()], [self.key])
            for key in (lost, partial):
                with self.assertRaises(KeyError):
                    archive.path(key)
        # A damaged label must not hide a missing, changed or added file.
        self.snapshot = self.base / "second"
        private(fragment, b"RIFF\x00\x00")
        self.refused()
        fragment.unlink()
        self.refused()
        private(fragment, b"RIFF\x00")
        private(self.index.parent / (lost + ".wav"), b"unexpected")
        self.refused()

    def test_auxiliary_versions_mode_and_audio_must_match(self):
        self.derivatives()
        for filename in backup.AUXILIARY:
            path = self.data / filename
            version = 1 if filename == "health.sqlite3" else 2
            execute(path, "PRAGMA user_version=99")
            self.refused()
            if version == 1:
                execute(path, "PRAGMA user_version=2")
                self.refused()
            execute(path, f"PRAGMA user_version={version}")
        execute(self.data / "jobs.sqlite3", "UPDATE settings SET mode='hardware'")
        self.refused()
        execute(self.data / "jobs.sqlite3", "UPDATE settings SET mode='demo'")
        private(self.wav, self.wav.read_bytes()[:-2] + b"\0\0")
        self.refused()

    def test_detect_tampering_even_with_rewritten_manifest(self):
        digest = self.create()
        for bad in (None, "", "a"*64):
            with self.assertRaises(ValueError):
                backup.verify(self.snapshot, "demo", bad)
        manifest = self.snapshot / backup.MANIFEST
        wav = self.snapshot / self.wav.relative_to(self.root)
        original = wav.read_bytes()
        private(wav, original[:-2] + b"\0\0")
        with self.assertRaises(ValueError):
            backup.verify(self.snapshot, "demo", digest)
        forged = manifest.read_bytes().replace(hashlib.sha256(original).hexdigest().encode(),
                                               hashlib.sha256(wav.read_bytes()).hexdigest().encode())
        private(manifest, forged)
        with self.assertRaises(ValueError):
            backup.restore(self.snapshot, self.restored, "demo", digest)
        private(manifest, b"../outside\n")
        with self.assertRaises(ValueError):
            backup.restore(self.snapshot, self.restored, "demo", hashlib.sha256(manifest.read_bytes()).hexdigest())
        self.assertFalse(self.restored.exists())

    def test_interrupted_copies_are_unservable_and_cannot_overwrite(self):
        digest = self.create()
        with patch.object(backup.shutil, "copyfileobj", side_effect=OSError("synthetic disk full")):
            with self.assertRaises(OSError):
                backup.restore(self.snapshot, self.restored, "demo", digest)
        self.assertTrue((self.restored / backup.INCOMPLETE).exists())
        with self.assertRaises(ValueError):
            validate_root(self.restored, "demo")
        with self.assertRaises(ValueError):
            backup.restore(self.snapshot, self.restored, "demo", digest)
        backup.verify(self.snapshot, "demo", digest)

    def test_corrupt_transfer_is_detected_before_publication(self):
        with patch.object(backup.shutil, "copyfileobj", return_value=None):
            with self.assertRaises(ValueError):
                self.create()
        self.assertTrue((self.snapshot / backup.INCOMPLETE).exists())
        with self.assertRaises(ValueError):
            validate_root(self.snapshot, "demo")

    def test_source_changes_during_copy_quarantine_destination(self):
        copy = backup.shutil.copyfileobj

        def rewrite(src, dst, **kwargs):
            copy(src, dst, **kwargs)
            os.utime(self.wav, (STAMP, STAMP))

        with patch.object(backup.shutil, "copyfileobj", side_effect=rewrite):
            with self.assertRaisesRegex(ValueError, "Source changed"):
                self.create()
        self.assertTrue((self.snapshot / backup.INCOMPLETE).exists())

    def test_metadata_and_required_schema(self):
        execute(self.index, "UPDATE calls SET flags='not JSON'")
        self.refused()
        execute(self.index, "UPDATE calls SET flags='[]'")
        execute(self.index, "ALTER TABLE calls RENAME COLUMN site TO wrong")
        self.refused()

    def test_missing_sidecar_and_missing_credentials(self):
        self.derivatives()
        (self.data / "jobs.sqlite3").unlink()
        self.refused()
        (self.data / "daily.sqlite3").unlink()
        (self.root / "owner.hash").unlink()
        self.refused()

    def test_verify_rejects_relocated_links_even_when_contents_match(self):
        digest = self.create()
        for file in (backup.MANIFEST, "owner.hash", self.wav.relative_to(self.root)):
            linked = self.snapshot / file
            saved = linked.rename(self.base / "saved")
            linked.symlink_to(saved)
            with self.assertRaises((OSError, ValueError)):
                backup.verify(self.snapshot, "demo", digest)
            linked.unlink()
            saved.rename(linked)

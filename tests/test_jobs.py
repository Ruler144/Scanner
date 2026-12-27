"""Offline trust-boundary checks with scripted worker replies, no inference."""
import json
import os
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.actions import perform
from radio.archive import Archive
from radio.jobs import CHICAGO, Conflict, Jobs, _scheduled
from radio.model import Channel, Clip

STAMP = datetime(2026, 11, 1, 1, 10, tzinfo=CHICAGO).timestamp()
WORD = [{"start": 0.0, "end": 0.5, "text": "Unit two"},
        {"start": 0.5, "end": 1.0, "text": "checking in"}]


SAFE = [WORD[0] | {"text": "Unit ready"}, WORD[1] | {"text": "Request assistance"}]


def private(path, data):
    path.write_bytes(data)
    path.chmod(0o600)


def exchange(root):
    paths = []
    for name in ("inbox", "results"):
        path = root / name
        path.mkdir(mode=0o700)
        private(path / ".relay-mode", f"relay-v2 demo {name}\n".encode())
        paths.append(path)
    return paths


class JobTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.inbox, self.results = exchange(self.root)
        self.archive = Archive(self.root, "demo", 32 << 20, 0)
        self.addCleanup(self.archive.close)
        self.removed, self.changed = [], []
        self.ready()
        self.jobs = self.open()
        self.addCleanup(lambda: self.jobs.close())

    def open(self):
        jobs = Jobs(self.root, "demo", self.archive, self.inbox, self.results,
                    self.removed.append, self.changed.append)
        jobs.report_current = lambda day, request_id, scope: request_id == "a"*32 and scope == jobs.scope
        return jobs

    def ready(self, **changes):
        models = {"tiny.en": 123, "qwen": 234}
        data = dict(time=time.time(), mode="demo", models=models,
                    hashes={model: "a"*64 for model in models})
        private(self.results / "ready.json", json.dumps(data | changes).encode())

    def record(self, start=STAMP, tg="121", flags=()):
        channel = Channel(kind="trunked", system="Synthetic", talkgroup=tg, name="Dispatch")
        return self.archive.save(Clip(start, channel, flags, b"\x01\x00" * 8000))

    def staged(self):
        paths = list(self.inbox.glob("*.json"))
        self.assertEqual(len(paths), 1)
        return json.loads(paths[0].read_bytes())

    def begin(self):
        self.jobs.configure({"mode":"demand"})
        key = self.record()
        perform(self.jobs, key, "queue")
        self.jobs.tick()
        return key, self.staged()

    def reply(self, job, **updates):
        result = job | dict(status="ok", data=WORD, elapsed=2.0, rss=10) | updates
        path = self.results / (job["token"] + ".json")
        private(path, json.dumps(result).encode())
        return path

    def clean(self):
        self.assertEqual({p.name for p in self.inbox.iterdir()}, {".relay-mode"})
        self.assertEqual({p.name for p in self.results.iterdir()}, {".relay-mode", "ready.json"})

    def test_fresh_enable_only_selected_future_and_no_excluded(self):
        old = self.record()
        self.assertEqual(self.jobs.status()["settings"]["mode"], "off")
        with self.assertRaises(ValueError):
            perform(self.jobs, old, "queue")
        self.jobs.configure(dict(mode="selected", selections=[dict(kind="trunked", system="Synthetic", talkgroup="121")]))
        skipped = self.record(tg="222")
        excluded = self.record(flags=("encrypted",))
        wanted = self.record(start=STAMP - 10)
        self.jobs.tick()
        self.assertEqual(self.staged()["source"], wanted)
        self.assertEqual(self.jobs.status()["backlog"], 1)
        for key in [excluded, skipped]:
            with self.assertRaises(ValueError):
                perform(self.jobs, key, "queue")
        self.assertEqual(self.jobs.transcript(old)["state"], "skipped")
        self.jobs.configure({"mode": "off"})
        self.clean()

    def test_backfill_boundaries_preview_no_mutation_and_no_duplicates(self):
        keys = [self.record(start=STAMP+i) for i in (-1, 0, 1, 2)]
        self.jobs.configure(dict(mode="demand"))
        preview = self.jobs.backfill(STAMP, STAMP+2, session="test")
        self.assertEqual(preview["count"], 2)
        self.assertGreater(preview["estimate"], 32000)
        self.assertEqual(self.jobs.status()["backlog"], 0)
        self.assertEqual(self.jobs.backfill(STAMP, STAMP+2, True, session="test",
                                            approval=preview["approval"])["queued"], 2)
        self.assertEqual(self.jobs.backfill(STAMP, STAMP+2, session="test")["count"], 0)
        self.assertEqual([self.jobs.transcript(k)["state"] for k in keys],
                         ["skipped","pending","pending","skipped"])

    def test_edits_are_versioned_private_search_is_current_and_removal_sticks(self):
        key, job = self.begin()
        self.assertEqual((self.inbox / (job["token"]+".wav")).read_bytes(),
                         self.archive.path(key).read_bytes())
        self.reply(job)
        self.jobs.tick()
        self.clean()
        first = self.jobs.transcript(key)
        self.assertEqual(first["state"], "usable")
        self.assertEqual(self.jobs.matching("TWO checking", [key]), {key})
        self.jobs.correct(key, 0, "Unit three", self.jobs.transcript(key)["revision"])
        final = self.jobs.correct(key, 0, "<Unit four>", self.jobs.transcript(key)["revision"])
        self.assertEqual(final["original"], WORD)
        self.assertEqual(len(final["edits"]), 2)
        self.assertNotEqual(final["revision"], first["revision"])
        self.assertEqual(self.jobs.matching("two", [key]), set())
        self.assertEqual(self.jobs.matching("<unit FOUR>", [key]), {key})
        self.assertEqual(self.jobs.status()["seconds_per_minute"], 120)
        self.assertEqual(self.jobs.status()["rss"], 10)
        perform(self.jobs, key, "remove")
        self.assertEqual(self.removed, ["2026-11-01"])
        self.jobs.close()
        self.jobs = self.open()
        self.assertTrue(self.jobs.transcript(key)["removed"])
        self.assertEqual(self.jobs.matching("four", [key]), set())
        preview = self.jobs.backfill(STAMP-1, STAMP+1, session="test")
        self.assertEqual(self.jobs.backfill(STAMP-1, STAMP+1, True, session="test",
                                            approval=preview["approval"])["queued"], 0)
        self.assertTrue(self.archive.path(key).exists())
        perform(self.jobs, key, "queue")
        self.assertEqual(self.jobs.status()["backlog"], 1)

    def test_invalid_results_fail_then_manual_retry(self):
        key, job = self.begin()
        self.reply(job, source="e"*32, mode="hardware")
        self.jobs.tick()
        attempt = self.staged()
        self.assertNotEqual(attempt["token"], job["token"])
        self.reply(attempt, data=[dict(start=0,end=2,text="too long")])
        self.jobs.tick()
        self.assertEqual(self.jobs.transcript(key)["state"], "failed")
        self.clean()
        perform(self.jobs, key, "retry")
        with self.assertRaises(Conflict):
            perform(self.jobs, key, "retry")
        self.assertEqual(self.jobs.status()["backlog"], 1)
        self.jobs.tick()
        self.reply(self.staged(), data=[], status="unintelligible")
        self.jobs.tick()
        self.assertEqual(self.jobs.transcript(key)["state"], "unclear")

    def test_recovery_drops_stale_copies_and_reconciles_missed_clips(self):
        self.jobs.configure(dict(mode="all"))
        first = self.record()
        self.jobs.tick()
        stale = self.staged()
        self.jobs.close()
        second = self.record()
        self.reply(stale)
        self.jobs = self.open()
        self.clean()
        self.jobs.tick()
        new = self.staged()
        self.assertNotEqual(new["token"], stale["token"])
        self.assertEqual(self.jobs.status()["backlog"], 2)
        self.reply(new, data=[], status="silent")
        self.jobs.tick()
        self.assertEqual(self.jobs.transcript(first)["state"], "silent")
        self.assertEqual(self.staged()["source"], second)

    def test_worker_timeout_retry_cancel_and_pause(self):
        key, old = self.begin()
        self.jobs.configure(dict(paused=True))
        self.clean()
        self.reply(old)
        self.jobs.tick()
        self.clean()
        self.jobs.configure(dict(paused=False))
        self.jobs.tick()
        active = self.staged()
        self.jobs.deadline = time.monotonic() - 1
        self.jobs.tick()
        self.assertNotEqual(active["token"], self.staged()["token"])
        perform(self.jobs, key, "cancel")
        self.clean()
        self.reply(active)
        self.jobs.tick()
        self.clean()
        self.assertEqual(self.jobs.transcript(key)["state"], "skipped")

    def test_missing_worker_disk_and_queue_limits(self):
        self.ready(time=1)
        self.jobs.configure(dict(mode="demand"))
        one, two = self.record(), self.record()
        with patch("radio.jobs.MAX_QUEUE", 1):
            perform(self.jobs, one, "queue")
            with self.assertRaises(ValueError):
                perform(self.jobs, two,"queue")
        self.jobs.tick()
        self.assertEqual(self.jobs.status()["models"], {})
        self.clean()
        self.ready()
        self.archive.reserve = 1 << 55
        self.jobs.tick()
        self.assertTrue(self.jobs.status()["limited"])
        self.clean()
        self.archive.reserve = 0
        self.jobs.tick()
        self.assertEqual(self.staged()["source"], one)

    def test_no_result_after_wav_deletion_or_change(self):
        key, job = self.begin()
        self.reply(job)
        self.archive.path(key).unlink()
        self.jobs.tick()
        self.assertTrue(self.jobs.transcript(key)["removed"])
        self.assertEqual(self.removed, ["2026-11-01"])
        self.clean()

    def test_summary_exact_scope_and_invalidation(self):
        key, job = self.begin()
        self.reply(job, data=SAFE)
        self.jobs.tick()
        revision = self.jobs.transcript(key)["revision"]
        self.jobs.configure(dict(summary=True))
        def request(day="2026-11-01"):
            return self.jobs.summary(day, "e"*64, ["Unit ready"], request_id="a"*32, scope=self.jobs.scope, refs=[(key,revision)])
        self.assertEqual(request("2026-11-02")["state"], "failed")
        self.assertEqual(request()["state"], "pending")
        self.assertEqual(request()["state"], "pending")
        self.assertEqual(self.jobs.status()["backlog"], 1)
        self.jobs.tick()
        job = self.staged()
        self.assertEqual(job["kind"], "summary")
        self.assertEqual(len(list(self.inbox.glob("*.wav"))), 0)
        self.reply(job, data=[0])
        self.jobs.tick()
        self.assertEqual(request(), dict(state="usable",output=[0]))
        self.jobs.correct(key, 0, "Unit three", self.jobs.transcript(key)["revision"])
        self.assertEqual(request()["state"], "failed")
        perform(self.jobs, key, "remove")
        self.clean()
        self.assertEqual(request()["state"], "failed")

    def test_untrusted_files_permissions_size_and_symlink(self):
        key, job = self.begin()
        target = self.archive.path(key)
        original = target.read_bytes()
        path = self.results / (job["token"] + ".json")
        path.symlink_to(target)
        self.jobs.tick()
        self.assertEqual(target.read_bytes(), original)
        next_job = self.staged()
        self.reply(next_job).chmod(0o644)
        self.jobs.tick()
        self.assertEqual(self.jobs.transcript(key)["state"], "failed")
        perform(self.jobs, key, "retry")
        self.jobs.tick()
        private(self.reply(self.staged()), b" " * 262145)
        self.jobs.tick()
        self.assertEqual(self.jobs.transcript(key)["state"], "pending")

    def test_settings_and_wrapping_window(self):
        for invalid in [dict(mode="selected"), dict(model="../../model"), dict(threads=16),
                        dict(paused=1), dict(idle_start=25), dict(talkgroups="123")]:
            with self.assertRaises(ValueError):
                self.jobs.configure(invalid)
        settings = dict(idle_start=22, idle_end=3)
        self.assertTrue(_scheduled(settings, 0))
        self.assertTrue(_scheduled(settings, 22))
        self.assertFalse(_scheduled(settings, 3))

    def test_summary_correction_is_targeted_and_day_removal_blocks_rescheduling(self):
        self.jobs.configure(dict(mode="all", summary=True))
        day = "2026-11-01"
        keys = [self.record(), self.record()]
        self.jobs.tick()
        for key in keys:
            job = self.staged()
            self.assertEqual(job["source"], key)
            self.reply(job, data=SAFE)
            self.jobs.tick()
        def request(key):
            view = self.jobs.transcript(key)
            return self.jobs.summary(day, "e"*64, [view["segments"][0]["text"]],
                                     request_id="a"*32, scope=self.jobs.scope, refs=[(key, view["revision"])])
        for key in keys:
            request(key)
            self.jobs.tick()
            self.reply(self.staged(), data=[0])
            self.jobs.tick()
        self.jobs.correct(keys[0], 0, "Dispatch", self.jobs.transcript(keys[0])["revision"])
        self.assertEqual(request(keys[0])["state"], "pending")
        self.assertEqual(request(keys[1])["state"], "usable")
        self.jobs.tick()
        self.assertEqual(self.staged()["data"], ["Dispatch"])
        self.jobs.discard_summaries(day)
        self.clean()
        self.jobs.close()
        self.jobs = self.open()
        self.assertTrue(self.jobs.suppressed(day))
        self.assertEqual(request(keys[0])["state"], "failed")
        self.jobs.allow_summaries(day)
        self.assertEqual(request(keys[0])["state"], "pending")
        self.jobs.configure(dict(mode="off"))
        self.assertFalse(self.jobs.settings["summary"])
        self.jobs.tick()
        self.clean()

    def test_changed_weights_or_content_cannot_import_stale_work(self):
        key, job = self.begin()
        self.reply(job)
        self.ready(hashes={"tiny.en": "b"*64, "qwen": "a"*64})
        self.jobs.tick()
        self.assertEqual(self.jobs.transcript(key)["state"], "failed")
        perform(self.jobs, key, "retry")
        self.jobs.tick()
        self.assertEqual(self.staged()["sha256"], "b"*64)
        self.reply(self.staged())
        wav = self.archive.path(key)
        data = wav.read_bytes()
        wav.write_bytes(data[:-2] + b"\x07\x07")
        self.jobs.tick()
        self.assertEqual(self.jobs.transcript(key)["state"], "skipped")
        self.clean()

    def test_wrong_mode_mount_preserves_files_and_fails_closed(self):
        marker = self.inbox / ".relay-mode"
        private(marker, b"relay-v2 hardware inbox\n")
        with self.assertRaises(ValueError):
            self.open()
        self.assertEqual(marker.read_bytes(), b"relay-v2 hardware inbox\n")

    def test_queue_fault_cannot_mutate_the_archive(self):
        key, job = self.begin()
        before = self.archive.get(key)
        self.reply(job, data=[{"start":False, "end":0.25, "text":"invalid"}])
        self.jobs.tick()
        perform(self.jobs, key, "cancel")
        with patch("radio.jobs.Exchange.stage", side_effect=OSError("out of space")):
            perform(self.jobs, key,"queue")
            self.jobs.tick()
            self.jobs.tick()
        self.clean()
        self.assertEqual(self.jobs.transcript(key)["state"], "failed")
        self.assertEqual(self.archive.get(key), before)
        self.assertTrue(self.archive.path(self.record()).exists())

    def test_unsupported_source_does_not_stall_following_calls(self):
        self.jobs.configure(dict(mode="all"))
        private_source = self.record()
        self.archive.path(private_source).chmod(0o400)
        long_source = self.archive.save(Clip(STAMP, Channel(), (), bytes(16000*91)))
        eligible = self.record()
        self.assertEqual(self.jobs.backfill(STAMP-1, STAMP+1, session="test")["count"], 1)
        self.jobs.tick()
        self.assertEqual(self.staged()["source"], eligible)
        for key in (private_source, long_source):
            self.assertEqual(self.jobs.transcript(key)["state"], "skipped")
        self.assertEqual(self.archive.path(private_source).stat().st_mode & 0o777, 0o400)

    def test_capacity_blocks_once_and_resumes_without_attempt_churn(self):
        key, job = self.begin()
        original_budget = self.jobs.budget
        self.jobs._resources()
        self.jobs.budget = self.jobs.used + (3 << 20) - 1
        for _ in range(4):
            self.jobs.tick()
            self.assertTrue(self.jobs.status()["limited"])
            self.assertEqual(self.jobs.status()["running"], 0)
            self.assertEqual(self.jobs._speech(key)["attempts"], 0)
            self.clean()
        self.jobs.budget = original_budget
        self.jobs.tick()
        self.assertNotEqual(self.staged()["token"], job["token"])
        self.assertEqual(self.jobs._speech(key)["attempts"], 1)

    def test_same_size_edit_preserving_mtime_revokes_staged_result(self):
        key, job = self.begin()
        self.reply(job)
        wav = self.archive.path(key)
        previous = wav.stat()
        wav.write_bytes(wav.read_bytes()[:-2] + b"\x00\x07")
        os.utime(wav, ns=(previous.st_atime_ns, previous.st_mtime_ns))
        self.jobs.tick()
        self.assertTrue(self.jobs.transcript(key)["removed"])
        self.clean()

    def test_removal_cleans_active_transfer_even_if_daily_is_unavailable(self):
        key, job = self.begin()
        self.reply(job)
        def unavailable(_):
            raise OSError
        self.jobs.on_remove = unavailable
        self.assertTrue(perform(self.jobs, key, "remove")["removed"])
        self.assertIn("refresh delayed", self.jobs.status()["error"])
        self.clean()
        self.assertTrue(self.jobs.transcript(key)["removed"])
        self.jobs.tick()
        self.assertEqual(self.jobs.matching("unit", [key]), set())

    def test_narrow_scope_cancels_summary_and_blocks_old_references(self):
        day = "2026-11-01"
        key, job = self.begin()
        self.reply(job, data=SAFE)
        self.jobs.tick()
        self.jobs.configure(dict(summary=True))
        refs = [(key, self.jobs.transcript(key)["revision"])]
        def request(text="Unit ready"):
            return self.jobs.summary(day, "e"*64, [text], request_id="a"*32, scope=self.jobs.scope, refs=refs)["state"]
        self.assertEqual(request("invented words"), "failed")
        self.assertEqual(request(), "pending")
        self.jobs.tick()
        staged = self.staged()
        self.assertEqual(staged["kind"], "summary")
        self.jobs.configure(dict(mode="selected", selections=[dict(kind="trunked", system="Synthetic", talkgroup="222")]))
        self.clean()
        self.assertEqual(self.removed, [day])
        self.reply(staged, data=[0])
        self.jobs.tick()
        self.clean()
        self.assertEqual(request(), "failed")
        self.assertEqual(self.jobs.transcripts([key])[key]["state"], "skipped")
        # The owner's existing transcript remains available for review or deletion.
        self.assertEqual(self.jobs.transcript(key)["state"], "usable")
        self.assertEqual(self.jobs.matching("unit", [key]), {key})

    def test_removal_revokes_completed_and_in_flight_batches_together(self):
        day = "2026-11-01"
        key, job = self.begin()
        self.reply(job, data=SAFE)
        self.jobs.tick()
        self.jobs.configure(dict(summary=True))
        refs = [(key, self.jobs.transcript(key)["revision"])]
        def request(text):
            return self.jobs.summary(day, "f"*64, [text], request_id="a"*32, scope=self.jobs.scope, refs=refs)["state"]
        self.assertEqual(request("Unit ready"), "pending")
        self.jobs.tick()
        self.reply(self.staged(), data=[0])
        self.jobs.tick()
        self.assertEqual(request("Unit ready"), "usable")
        self.assertEqual(request("Request assistance"), "pending")
        self.jobs.tick()
        old = self.staged()
        perform(self.jobs, key, "remove")
        self.clean()
        self.reply(old, data=[0])
        self.jobs.tick()
        self.clean()
        self.assertTrue(self.jobs.suppressed(day))
        self.assertEqual(self.jobs.status()["backlog"], 0)
        self.assertFalse(self.jobs.db.execute("SELECT 1 FROM jobs WHERE kind='summary'").fetchone())
        self.jobs.allow_summaries(day)
        self.assertEqual(request("Unit ready"), "failed")
        self.assertEqual(request("Request assistance"), "failed")
        self.assertEqual(self.jobs.transcript(key)["segments"], [])

    def test_restore_allows_unchanged_audio_only_for_the_same_day(self):
        key, job = self.begin()
        self.reply(job)
        self.jobs.tick()
        original = self.archive.get(key)
        wav = self.archive.path(key)
        private(wav, wav.read_bytes())
        self.assertEqual(self.jobs.transcript(key)["state"], "usable")
        moved = original | {"start": original["start"] + 2*86400}
        with patch.object(self.archive, "get", return_value=moved):
            self.assertEqual(self.jobs.transcript(key)["state"], "skipped")

    def test_scan_rollback_does_not_skip_uncommitted_jobs(self):
        self.jobs.configure(dict(mode="all"))
        first, second = self.record(), self.record()
        enqueue = self.jobs._enqueue
        def fail_second(clip):
            if clip["id"] == second:
                raise sqlite3.OperationalError("temporary queue fault")
            return enqueue(clip)
        with patch.object(self.jobs, "_enqueue", fail_second):
            with self.assertRaises(sqlite3.OperationalError):
                self.jobs.tick()
        self.assertEqual(self.jobs.status()["backlog"], 0)
        self.jobs.tick()
        self.assertEqual(self.jobs.status()["backlog"], 2)
        self.assertEqual(self.staged()["source"], first)

    def test_sweep_releases_stale_handoff_before_next_transfer(self):
        self.jobs.configure(dict(mode="all"))
        first, second = self.record(), self.record()
        self.jobs.tick()
        original = self.staged()
        self.assertEqual(original["source"], first)
        self.archive.path(first).unlink()
        self.reply(original)
        self.jobs.next_sweep = 0
        self.jobs.tick()
        self.assertEqual(self.staged()["source"], second)
        self.assertEqual(len(list(self.inbox.glob("*.wav"))), 1)
        self.assertFalse((self.results / (original["token"] + ".json")).exists())
        self.assertTrue(self.jobs.transcript(first)["removed"])

    def test_terminal_failure_releases_quota_even_when_reporting_fails(self):
        key, job = self.begin()
        self.reply(job, status="error", data=[])
        self.jobs.tick()
        self.reply(self.staged(), status="error", data=[])
        def unavailable(_):
            raise OSError
        self.jobs.on_change = unavailable
        with self.assertRaises(OSError):
            self.jobs.tick()
        self.clean()
        self.assertEqual(self.jobs.status()["backlog"], 0)
        self.assertEqual(self.jobs.transcript(key)["state"], "failed")

    def test_orderly_restarts_do_not_use_up_attempts(self):
        key, first = self.begin()
        for _ in range(3):
            self.jobs.close()
            self.clean()
            self.jobs = self.open()
            row = self.jobs._speech(key)
            self.assertEqual((row["state"], row["attempts"], row["token"]), ("pending", 0, ""))
            self.jobs.tick()
        job = self.staged()
        self.assertNotEqual(job["token"], first["token"])
        self.reply(job)
        self.jobs.tick()
        self.assertEqual(self.jobs.transcript(key)["state"], "usable")

    def test_new_device_number_after_remount_keeps_pending_work(self):
        self.jobs.configure({"mode": "demand"})
        key = self.record()
        clip = self.archive.get(key)
        perform(self.jobs, key, "queue")
        current, legacy = self.jobs._signature(clip), self.jobs._signature(clip, legacy=True)
        path = self.archive.path(key)
        info = path.lstat()
        class Remounted:
            def lstat(self, **changes):
                fields = {k: getattr(info, k) for k in dir(info) if k.startswith("st_")}
                return SimpleNamespace(**fields | {"st_dev": info.st_dev + 1} | changes)
        with patch.object(self.archive, "wav_stat", side_effect=lambda key: Remounted().lstat()):
            self.assertEqual(self.jobs._signature(clip), current)
            self.assertNotEqual(self.jobs._signature(clip, legacy=True), legacy)
            self.assertIsNotNone(self.jobs._valid_source(self.jobs._speech(key)))
            # Another file is still another file.
            for field in ("st_ino", "st_ctime_ns", "st_mtime_ns"):
                changed = Remounted().lstat(**{field: getattr(info, field) + 1})
                with patch.object(Remounted, "lstat", return_value=changed):
                    self.assertIsNone(self.jobs._valid_source(self.jobs._speech(key)))
        # Jobs admitted by the previous release stay valid on the same mount.
        with self.jobs.db as db:
            db.execute("UPDATE jobs SET payload=replace(payload,?,?)", (current, legacy))
        self.assertIsNotNone(self.jobs._valid_source(self.jobs._speech(key)))

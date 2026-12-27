"""Recovery boundaries across the archive, derived jobs and daily report databases."""
import errno
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import sqlite3
import unittest
from unittest.mock import patch

from radio import archive
from tests.actions import perform
from radio.daily import Daily, boundaries
from radio.health import Health, private_db
from radio.jobfiles import read as real_read
from radio.jobs import Conflict, Jobs
from radio.model import Channel, Clip
from tests import test_jobs

DAY = "2025-02-20"
STAMP = boundaries(DAY)[0] + 60


class RecoveryTests(unittest.TestCase):
    # Use the same private exchange and real Archive as the worker protocol suite.
    open = test_jobs.JobTests.open
    ready = test_jobs.JobTests.ready
    record = test_jobs.JobTests.record
    staged = test_jobs.JobTests.staged
    reply = test_jobs.JobTests.reply
    clean = test_jobs.JobTests.clean

    def setUp(self):
        test_jobs.JobTests.setUp(self)
        self.health = Health(self.root)
        self.attach()
        self.jobs.configure(dict(mode="demand", summary=True))
        self.key = self.record(STAMP)
        perform(self.jobs, self.key, "queue")

    def attach(self):
        self.daily = Daily(self.root, self.archive, self.health)
        self.jobs.on_remove = self.daily.remove
        self.jobs.on_change = self.daily.changed
        self.daily.enable(self.jobs)

    def restart(self):
        self.jobs.close()
        self.jobs = self.open()
        self.attach()

    def report(self):
        return self.daily.view(DAY)

    def complete(self, selection=(0,)):
        self.jobs.tick()
        self.reply(self.staged())
        self.jobs.tick()
        self.jobs.correct(self.key, 0, "Request assistance", self.jobs.transcript(self.key)["revision"])
        self.daily.generate(DAY)
        self.daily.tick()
        self.jobs.tick()
        self.reply(self.staged(), data=list(selection))
        self.jobs.tick()
        self.finish()
        self.assertEqual(self.report()["summary"]["state"], "complete")

    def finish(self):
        with private_db(self.daily.path) as db:
            db.execute("UPDATE reports SET due=0")
        self.daily.tick()

    def test_temporary_archive_io_preserves_edit_and_selected_report_while_paused(self):
        self.complete()
        self.jobs.configure(dict(paused=True))
        before = self.jobs.transcript(self.key)
        self.jobs.next_sweep = self.jobs.sweep = 0
        with patch.object(archive, "_file", side_effect=OSError(errno.EIO, "private path")):
            self.jobs.tick()
            self.assertIn("unavailable", self.jobs.status()["error"].lower())
            self.assertNotIn("private path", str(self.jobs.status()))
            with self.assertRaises(OSError):
                self.jobs.transcript(self.key)
            with self.assertRaises(OSError):
                self.jobs.matching("assistance", [self.key])
            view = self.report()
            self.assertTrue(view["fault"])
            self.assertEqual((view["count"], view["items"]), (1, []))
        self.assertEqual(self.jobs.transcript(self.key), before)
        self.assertFalse(self.jobs.suppressed(DAY))
        self.assertEqual(self.report()["items"][0]["text"], "Request assistance")

    def test_one_eio_preserves_wav_correction_and_no_new_suppression_after_restart(self):
        self.complete()
        self.jobs.configure({"paused": True})
        wav = self.archive.path(self.key)
        before, words = wav.read_bytes(), self.jobs.transcript(self.key)
        self.jobs.next_sweep = self.jobs.sweep = 0
        failures = []
        original = archive._file
        def intermittent(path, flags, directory):
            if path == wav and not failures:
                failures.append(errno.EIO)
                raise OSError(errno.EIO, "brief interruption")
            return original(path, flags, directory)
        with patch.object(archive, "_file", side_effect=intermittent):
            self.jobs.tick()
        self.assertEqual(failures, [errno.EIO])
        self.restart()
        self.assertEqual(self.archive.path(self.key).read_bytes(), before)
        self.assertEqual(self.jobs.transcript(self.key), words)
        self.assertEqual((words["state"], len(words["edits"])), ("usable", 1))
        self.assertFalse(self.jobs.suppressed(DAY))
        self.assertEqual(self.jobs.status()["backlog"], 0)

    def test_removal_during_storage_warning_survives_recovery(self):
        self.complete()
        seen = self.jobs.transcript(self.key)
        self.jobs.next_sweep = self.jobs.sweep = 0
        with patch.object(self.jobs, "_signature", side_effect=OSError(errno.EIO, "read")):
            self.jobs.tick()
            self.assertTrue(self.jobs.action(self.key, "remove", revision=seen["revision"],
                                             state=seen["state"])["removed"])
        self.restart()
        self.jobs.tick()
        self.assertTrue(self.jobs.suppressed(DAY))
        self.assertTrue(self.jobs.transcript(self.key)["removed"])
        self.assertEqual(self.jobs.backfill(STAMP-1, STAMP+2, session="test")["count"], 0)

    def test_unavailable_dispatch_does_not_starve_the_next_job(self):
        other = self.record(STAMP+2)
        perform(self.jobs, other, "queue")
        original = self.jobs._signature
        def intermittent(clip):
            if clip["id"] == self.key:
                raise OSError(errno.EIO, "read")
            return original(clip)
        with patch.object(self.jobs, "_signature", side_effect=intermittent):
            self.jobs.tick()
            self.clean()
            self.jobs.tick()
            self.assertEqual(self.staged()["source"], other)
            self.assertEqual(self.jobs._speech(self.key)["attempts"], 0)
        self.reply(self.staged())
        self.jobs.tick()
        self.assertEqual(self.staged()["source"], self.key)

    def test_unreachable_directory_is_not_confirmation_of_unlink(self):
        self.complete()
        self.archive.bookmark(self.key, True)
        path = self.archive.path(self.key)
        before = self.jobs.transcript(self.key)
        report = self.report()
        original = path.read_bytes()
        folder, moved = path.parent, path.parent.with_name("temporarily-moved")
        for substitute in (None, b"", original, original[:-2] + b"ab"):
            with self.subTest(replacement="identical" if substitute == original else
                              "changed" if substitute else "empty" if substitute == b"" else "missing"):
                folder.rename(moved)
                try:
                    if substitute is not None:
                        folder.mkdir(mode=0o700)
                    if substitute:
                        test_jobs.private(path, substitute)
                    self.jobs.next_sweep = self.jobs.sweep = 0
                    self.jobs.tick()
                    with self.assertRaises(OSError):
                        self.jobs.transcript(self.key)
                    with self.assertRaises(OSError):
                        self.jobs.matching("assistance", [self.key])
                    with self.assertRaises(KeyError):
                        self.archive.path(self.key)
                    self.assertFalse(self.report()["items"])
                    self.assertFalse(self.jobs.suppressed(DAY))
                    with self.assertRaises(OSError):
                        self.archive.bookmark(self.key, False)
                    with self.assertRaises(OSError):
                        self.record(STAMP+3)
                finally:
                    if substitute:
                        path.unlink()
                    if substitute is not None:
                        folder.rmdir()
                    moved.rename(folder)
                self.assertEqual(self.jobs.transcript(self.key), before)
                self.assertEqual(len(before["edits"]), 1)
                self.assertTrue(self.archive.get(self.key)["bookmarked"])
                self.assertEqual(self.report()["items"], report["items"])
                self.assertEqual(self.report()["summary"], report["summary"])
                self.assertEqual(path.read_bytes(), original)
        self.record(STAMP+3)
        path.unlink()
        self.jobs.next_sweep = self.jobs.sweep = 0
        self.jobs.tick()
        self.assertTrue(self.jobs.transcript(self.key)["removed"])
        self.assertTrue(self.jobs.suppressed(DAY))

    def test_exposed_directory_withholds_text_and_defers_every_revocation(self):
        self.complete()
        before = self.jobs.transcript(self.key)
        path = self.archive.path(self.key)
        original = path.read_bytes()
        for mode in (0o750, 0o770, 0o701):
            for change in ("none", "altered", "unlinked"):
                with self.subTest(mode=oct(mode), change=change):
                    path.parent.chmod(mode)
                    try:
                        if change == "altered":
                            path.write_bytes(original[:-2] + b"ab")
                        elif change == "unlinked":
                            path.unlink()
                        self.jobs.next_sweep = self.jobs.sweep = 0
                        self.jobs.tick()
                        with self.assertRaises(OSError):
                            self.jobs.transcript(self.key)
                        self.assertFalse(self.jobs.suppressed(DAY))
                    finally:
                        test_jobs.private(path, original)
                        path.parent.chmod(0o700)
                    self.assertEqual(self.jobs.transcript(self.key), before)

    def test_directory_swap_during_digest_or_staging_never_reads_the_substitute(self):
        self.complete()
        before = self.jobs.transcript(self.key)
        path = self.archive.path(self.key)
        folder, moved = path.parent, path.parent.with_name("original")
        original = path.read_bytes()
        path.write_bytes(original)  # force digest verification
        def swap(name, *args):
            if name.suffix == ".wav":
                folder.rename(moved)
                folder.mkdir(mode=0o700)
                test_jobs.private(path, original[:-2]+b"ab")
                self.assertEqual(real_read(name, *args), original)
            return real_read(name, *args)
        for operation in ("sweep", "stage"):
            with self.subTest(operation=operation):
                if operation == "stage":
                    other = self.record(STAMP+3)
                    perform(self.jobs, other, "queue")
                    self.jobs.next_sweep = float("inf")
                else:
                    self.jobs.next_sweep = self.jobs.sweep = 0
                try:
                    with patch("radio.jobs.read", side_effect=swap):
                        self.jobs.tick()
                    self.assertTrue(moved.exists())
                    self.clean()
                    self.assertFalse(self.jobs.suppressed(DAY))
                finally:
                    if moved.exists():
                        path.unlink()
                        folder.rmdir()
                        moved.rename(folder)
                self.assertEqual(self.jobs.transcript(self.key), before)
        self.jobs.tick()
        self.assertEqual(self.staged()["source"], other)

    def test_swap_immediately_before_revocation_defers_a_real_change(self):
        self.complete()
        path = self.archive.path(self.key)
        original = path.read_bytes()
        path.write_bytes(original[:-2] + b"ab")
        moved = path.parent.with_name("offline")
        revoke = self.jobs._revoke_source

        def interrupted(row):
            path.parent.rename(moved)
            try:
                revoke(row)
            finally:
                moved.rename(path.parent)

        self.jobs.next_sweep = self.jobs.sweep = 0
        with patch.object(self.jobs, "_revoke_source", side_effect=interrupted) as attempt:
            self.jobs.tick()
            attempt.assert_called_once()
        self.assertFalse(self.jobs.suppressed(DAY))
        self.assertEqual(self.jobs.db.execute("SELECT count(*) FROM edits").fetchone()[0], 1)
        self.jobs.next_sweep = self.jobs.sweep = 0
        self.jobs.tick()
        self.assertTrue(self.jobs.suppressed(DAY))
        self.assertTrue(self.jobs.transcript(self.key)["removed"])
        self.assertFalse(self.report()["items"])
        self.assertEqual(path.read_bytes(), original[:-2] + b"ab")

    def test_legacy_removal_retains_its_version_on_restart_but_not_after_reprocessing(self):
        perform(self.jobs, self.key, "remove")
        with self.jobs.db as db:
            db.execute("UPDATE jobs SET revision='' WHERE state='removed'")
        seen = self.jobs.transcript(self.key)
        self.restart()
        self.assertEqual(self.jobs.transcript(self.key), seen)
        self.jobs.action(self.key, "queue", revision=seen["revision"], state=seen["state"])
        perform(self.jobs, self.key, "remove")
        self.restart()
        with self.assertRaises(Conflict):
            self.jobs.action(self.key, "queue", revision=seen["revision"], state=seen["state"])
        self.assertTrue(self.jobs.transcript(self.key)["removed"])

    def test_stale_remove_after_restart_and_identical_recreation(self):
        self.complete()
        seen = self.jobs.transcript(self.key)
        self.restart()
        self.assertEqual(self.jobs.transcript(self.key), seen)
        perform(self.jobs, self.key, "remove")
        perform(self.jobs, self.key, "queue")
        self.complete()
        current = self.jobs.transcript(self.key)
        self.assertEqual(seen["segments"], current["segments"])
        self.restart()
        with self.assertRaises(Conflict):
            self.jobs.action(self.key, "remove", state=seen["state"], revision=seen["revision"])
        self.assertEqual(self.jobs.transcript(self.key), current)
        self.assertFalse(self.jobs.suppressed(DAY))

    def test_temporary_hash_read_or_permissions_fault_never_purges_text(self):
        self.complete()
        path = self.archive.path(self.key)
        path.chmod(0o400)
        self.jobs.next_sweep = self.jobs.sweep = 0
        self.jobs.tick()
        path.chmod(0o600)
        with patch("radio.jobs.read", side_effect=PermissionError):
            self.jobs.next_sweep = self.jobs.sweep = 0
            self.jobs.tick()
        self.assertEqual(len(self.jobs.transcript(self.key)["edits"]), 1)
        path.write_bytes(path.read_bytes()[:-2] + b"ab")
        self.jobs.next_sweep = self.jobs.sweep = 0
        self.jobs.tick()
        self.assertTrue(self.jobs.transcript(self.key)["removed"])
        self.assertTrue(self.jobs.suppressed(DAY))

    def test_receive_fault_revokes_transfer_without_charging_a_retry(self):
        self.jobs.tick()
        first = self.staged()
        self.reply(first)
        with patch.object(self.jobs, "_signature", side_effect=OSError(errno.EIO, "read")):
            self.jobs.tick()
            self.clean()
        self.assertEqual(self.jobs._speech(self.key)["attempts"], 0)
        self.jobs.tick()
        second = self.staged()
        self.assertNotEqual(first["token"], second["token"])
        self.reply(first)
        self.jobs.tick()
        self.assertEqual(self.jobs.transcript(self.key)["state"], "pending")
        self.reply(second)
        self.jobs.tick()
        self.assertEqual(self.jobs.transcript(self.key)["state"], "usable")

    def test_staging_wav_read_failure_cannot_exhaust_attempts(self):
        def flaky(path, *args):
            if path.suffix == ".wav":
                raise OSError(errno.EIO, "read")
            return real_read(path, *args)
        with patch("radio.jobs.time.monotonic") as clock:
            with patch("radio.jobs.read", side_effect=flaky):
                for clock.return_value in (100, 101, 103):
                    self.jobs.tick()
                    self.clean()
            self.assertEqual(self.jobs._speech(self.key)["attempts"], 0)
            clock.return_value = 106
            self.jobs.tick()
            self.clean()
            clock.return_value = 107
            self.jobs.tick()
        self.assertEqual(self.staged()["source"], self.key)

    def test_report_after_crash_between_edit_commit_and_callback(self):
        # Even an unselected span can change the ranking of every selection.
        self.complete(selection=())
        with patch.object(self.jobs, "_changed", side_effect=OSError):
            with self.assertRaises(OSError):
                self.jobs.correct(self.key, 1, "Dispatch", self.jobs.transcript(self.key)["revision"])
        self.restart()
        self.assertEqual(self.jobs.transcript(self.key)["segments"][1]["text"], "Dispatch")
        self.assertNotEqual(self.report()["summary"]["state"], "complete")
        self.jobs.configure(dict(paused=True))
        self.jobs.tick()
        self.assertEqual(self.report()["summary"]["state"], "pending")
        self.assertTrue(self.report()["stale"])
        self.jobs.configure(dict(paused=False))
        self.finish()
        self.jobs.tick()
        self.reply(self.staged(), data=[1])
        self.jobs.tick()
        self.finish()
        self.assertEqual(self.report()["items"][0]["text"], "Dispatch")
        self.assertEqual(self.report()["summary"]["version"], 2)

    def test_speech_commit_replayed_without_new_recordings(self):
        self.daily.generate(DAY)
        self.daily.tick()
        self.assertEqual(self.report()["summary"]["state"], "complete")
        self.jobs.tick()
        self.reply(self.staged())
        with patch.object(self.jobs, "on_change", side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                self.jobs.tick()
        self.restart()
        self.jobs.tick()
        self.assertEqual(self.report()["summary"]["state"], "pending")
        self.assertFalse(self.jobs.report_pending(DAY))

    def test_remove_after_failed_callback_is_idempotent_and_blocks_recreation(self):
        self.complete()
        def interrupted(day):
            self.daily.remove(day)
            raise OSError
        self.jobs.on_remove = interrupted
        with self.assertRaises(OSError):
            perform(self.jobs, self.key, "remove")
        self.restart()
        self.jobs.tick()
        self.assertFalse(self.jobs.report_pending(DAY))
        self.assertTrue(self.jobs.suppressed(DAY))
        self.assertEqual(self.report()["summary"]["state"], "idle")
        self.daily.generate(DAY)
        self.jobs.tick()
        self.daily.tick()
        self.assertEqual(self.report()["summary"]["state"], "complete")
        self.assertFalse(self.report()["items"])

    def test_unreadable_day_does_not_strand_another_report(self):
        self.complete()
        other = "2025-02-21"
        self.daily.generate(DAY)
        self.daily.generate(other)
        with patch.object(self.jobs, "_signature", side_effect=PermissionError):
            with self.assertRaises(OSError):
                self.daily.tick()
            self.daily.tick()
        self.assertEqual(self.daily.view(other)["summary"]["state"], "complete")
        self.assertEqual(self.report()["summary"]["state"], "pending")
        self.finish()
        self.assertEqual(self.report()["summary"]["state"], "complete")

    def test_retries_never_rewind_during_catch_up(self):
        self.jobs.configure(dict(mode="all"))
        early, later = self.record(STAMP+2), self.record(STAMP+4)
        real_signature = self.jobs._signature
        real_after = self.archive.after

        def flaky(clip):
            if clip["id"] == early:
                raise KeyError from FileNotFoundError()
            return real_signature(clip)

        # A single row per batch simulates a backlog longer than a retry interval.
        with patch.object(self.archive, "after", side_effect=lambda cursor: real_after(cursor, 1)):
            with patch.object(self.jobs, "_signature", side_effect=flaky):
                self.jobs.tick()
                self.assertIsNotNone(self.jobs.rescan_at)
                self.jobs.rescan_at = 0
                self.jobs.tick()
                self.assertEqual(self.staged()["source"], later)
            self.jobs.tick()
            self.assertEqual(self.jobs._speech(early)["state"], "pending")

    def test_restored_unstaged_call_needs_explicit_opt_in_without_suppressing_day(self):
        self.complete()
        queued = self.record(STAMP+2)
        perform(self.jobs, queued, "queue")
        path = self.archive.path(queued)
        test_jobs.private(path, path.read_bytes())
        self.restart()
        self.jobs.tick()
        self.assertFalse(self.jobs.suppressed(DAY))
        self.assertEqual(self.jobs.transcript(queued)["state"], "skipped")
        self.assertEqual(self.jobs.transcript(self.key)["segments"][0]["text"], "Request assistance")
        self.assertEqual(perform(self.jobs, queued, "queue")["state"], "pending")

    def test_disabled_schedule_does_not_survive_interrupted_clear(self):
        self.complete()
        self.daily.schedule(True)
        # Simulate process loss after settings commit, before the API clears Daily.
        self.jobs.configure(dict(summary=False))
        self.restart()
        self.jobs.configure(dict(summary=True))
        self.assertFalse(self.daily.schedule()["enabled"])
        self.assertEqual(self.report()["summary"]["state"], "idle")


def _abrupt_edit(root):
    """Use a real process exit, without a context manager or normal teardown."""
    inbox, results = test_jobs.exchange(root)
    source = archive.Archive(root, "demo", 32 << 20, 0)
    daily = Daily(root, source, Health(root))
    jobs = Jobs(root, "demo", source, inbox, results, daily.remove, daily.changed)
    daily.enable(jobs)
    jobs.configure(dict(mode="demand", summary=True))
    key = source.save(Clip(STAMP, Channel(), (), bytes(16000)))
    perform(jobs, key, "queue")
    # Set up a prior worker completion and an existing report. The changed
    # segment is deliberately absent from the old selection.
    with jobs.db:
        jobs.db.execute("UPDATE jobs SET state='usable', output=? WHERE source=?",
                        (json.dumps(test_jobs.WORD), key))
    daily.generate(DAY)
    with private_db(daily.path) as db:
        db.execute("UPDATE reports SET state='complete', seen=1, version=1")
    jobs.on_change = lambda day: os._exit(73)
    jobs.correct(key, 0, "Dispatch", jobs.transcript(key)["revision"])


class ProcessRecovery(unittest.TestCase):
    def test_process_exit_after_commit_before_daily_refresh(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            child = subprocess.run([sys.executable, "-B", "-c",
                "import sys; from pathlib import Path; from tests.test_reliability import _abrupt_edit; "
                "_abrupt_edit(Path(sys.argv[1]))", temp],
                cwd=Path(__file__).resolve().parents[1], timeout=20, check=False)
            self.assertEqual(child.returncode, 73)
            source = archive.Archive(root, "demo", 32 << 20, 0)
            daily = Daily(root, source, Health(root))
            jobs = Jobs(root, "demo", source, root/"inbox", root/"results",
                                 daily.remove, daily.changed)
            try:
                daily.enable(jobs)
                self.assertTrue(jobs.report_pending(DAY))
                self.assertEqual(daily.view(DAY)["summary"]["state"], "pending")
                jobs.tick()
                self.assertFalse(jobs.report_pending(DAY))
                key = source.after(0)[0]["id"]
                self.assertEqual(jobs.transcript(key)["segments"][0]["text"], "Dispatch")
                with private_db(daily.path) as db:
                    self.assertEqual(db.execute("SELECT state FROM reports").fetchone()[0], "pending")
            finally:
                jobs.close()
                source.close()

"""Authenticated owner actions and queue races on disposable synthetic archives."""
import sqlite3
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from unittest.mock import patch

from tests.actions import perform
from radio.jobs import Conflict, PREVIEW_LIMIT, PREVIEW_SECONDS
from radio.model import Channel, Clip
from tests import test_feature_access as web, test_jobs as j

TG = dict(kind="trunked", system="Synthetic", talkgroup="121")
LOCAL = dict(kind="conventional", system="Local", department="Test", name="Dispatch",
             hz=154000000, modulation="FM")
SELECTED = dict(mode="selected", selections=[TG])
BOUNDS = j.STAMP, j.STAMP+60


class OwnerAPI(unittest.TestCase):
    def setUp(self):
        f = self.f = web.FeatureAccess()
        self.addCleanup(f.doCleanups)
        f.start()
        f.login()
        f.ready()
        f.api("ai/settings", {"mode": "demand"})

    def test_stale_removal_cannot_erase_a_correction_or_invalidate_a_report(self):
        f = self.f
        f.act("queue")
        f.worker_result([web.SPAN])
        tab = f.api(f.path)
        newer = f.api(f.path + "/edit", dict(segment=0, text="Radio check", revision=tab["revision"]))
        f.act("remove", seen=tab, code=409)
        self.assertEqual(f.api(f.path), newer)
        self.assertFalse(f.state.jobs.suppressed(web.DAY))
        self.assertEqual(f.api("browse", {"filters": {"phrase": "Radio check"}})["items"][0]["id"], f.clip)

    def test_removed_failed_job_rejects_retry_even_with_current_revision(self):
        f = self.f
        f.act("queue")
        f.worker_result([])
        f.worker_result([])
        failed = f.api(f.path)
        self.assertEqual(failed["state"], "failed")
        removed = f.act("remove", seen=failed)
        f.act("retry", seen=failed, code=409)
        f.act("retry", seen=removed, code=409)
        f.state.jobs.tick()
        self.assertEqual(f.api(f.path), removed)
        self.assertFalse(list(f.inbox.glob("*.wav")))
        self.assertEqual(f.act("queue", seen=removed)["state"], "pending")
        f.worker_result([web.SPAN])
        self.assertEqual(f.api(f.path)["state"], "usable")

    def test_refused_request_in_an_exposed_folder_changes_nothing(self):
        f = self.f
        folder = f.state.archive.path(f.clip).parent
        def refused(action, before):
            folder.chmod(0o750)
            try:
                f.act(action, seen=before, code=503)
                f.state.jobs.tick()
            finally:
                folder.chmod(0o700)
            self.assertEqual(f.api(f.path), before)
            f.state.jobs.tick()
            self.assertFalse(list(f.inbox.glob("*.wav")))
            self.assertEqual(f.api(f.path), before)
        refused("queue", f.api(f.path))
        f.act("queue")
        refused("queue", f.act("remove"))
        f.act("queue")
        f.worker_result([])
        f.worker_result([])
        failed = f.api(f.path)
        self.assertEqual(failed["state"], "failed")
        refused("retry", failed)
        self.assertEqual(f.act("retry", seen=failed)["state"], "pending")

    def test_calls_recorded_in_an_exposed_folder_are_processed_once_it_is_private(self):
        f = self.f
        f.api("ai/settings", {"mode": "all"})
        jobs, archive = f.state.jobs, f.state.archive
        folder = archive.path(f.clip).parent
        folder.chmod(0o750)
        try:
            key = archive.save(Clip(web.START + 7200, Channel(name="Training", system="Examples",
                                    talkgroup="121", kind="trunked"), (), b"\x03\x02" * 8000))
            jobs.tick()
            self.assertIsNone(jobs._speech(key))
        finally:
            folder.chmod(0o700)
        jobs.rescan_at = 0
        jobs.tick()
        self.assertIsNotNone(jobs._speech(key))

    def test_skipped_removed_and_cancelled_versions_cannot_be_replayed(self):
        f = self.f
        fresh = f.api(f.path)
        self.assertRegex(fresh["revision"], "^[a-f0-9]{64}$")
        for body in ({"action": "queue"}, {"action": "queue", "state": "skipped"},
                     {"action": "queue", "revision": fresh["revision"]}):
            f.api(f.path, body, 422)
        f.act("queue", seen=fresh | {"state": "failed"}, code=409)
        pending = f.act("queue", seen=fresh)
        cancelled = f.act("cancel", seen=pending)
        f.act("queue", seen=fresh, code=409)
        next_job = f.act("queue", seen=cancelled)
        f.act("cancel", seen=pending, code=409)
        self.assertEqual(next_job, f.api(f.path))
        removed = f.act("remove")
        f.act("queue", seen=cancelled, code=409)
        f.act("queue", seen=removed)
        removed_again = f.act("remove")
        f.act("queue", seen=removed, code=409)
        self.assertEqual(len({v["revision"] for v in (fresh, cancelled, removed, removed_again)}), 4)

    def test_concurrent_duplicate_submissions_have_only_one_effect(self):
        f = self.f
        for action in ("queue", "cancel", "queue", "remove"):
            seen = f.api(f.path)
            body = dict(action=action, state=seen["state"], revision=seen["revision"])
            barrier = Barrier(2)
            def submit(_):
                barrier.wait(5)
                return f.client.post("/api/" + f.path, headers=f.headers, json=body).status_code
            with ThreadPoolExecutor(2) as threads:
                self.assertCountEqual(threads.map(submit, range(2)), [200, 409])
        self.assertTrue(f.api(f.path)["removed"])
        self.assertEqual(f.state.jobs.status()["backlog"], 0)

    def test_stale_form_rejected_after_moved_or_identical_recreation(self):
        f = self.f
        for replacement in (dict(start=.75, end=1., text="Road closed"),
                            dict(start=0., end=.25, text="Radio check")):
            f.act("queue")
            f.worker_result([dict(start=0., end=.25, text="Radio check")])
            revision = f.api(f.path)["revision"]
            f.act("remove")
            f.act("queue")
            f.worker_result([replacement])
            current = f.api(f.path)
            self.assertNotEqual(revision, current["revision"])
            edit = {"segment": 0, "text": "Request assistance"}
            f.api(f.path + "/edit", edit, 422)
            f.api(f.path + "/edit", edit | {"revision": revision}, 409)
            self.assertEqual(current, f.api(f.path))
            accepted = f.api(f.path + "/edit", edit | {"revision": current["revision"]})
            self.assertEqual(accepted["original"], [replacement])
            self.assertEqual(accepted["segments"], [replacement | {"text": edit["text"]}])
            self.assertEqual(len(accepted["edits"]), 1)
            f.act("remove")

    def test_two_tabs_with_same_revision_have_only_one_winner(self):
        f = self.f
        f.act("queue")
        f.worker_result([web.SPAN])
        revision = f.api(f.path)["revision"]
        ready = Barrier(2)
        def write(text):
            ready.wait(5)
            return f.client.post("/api/" + f.path + "/edit", headers=f.headers,
                                 json=dict(text=text, segment=0, revision=revision)).status_code
        options = ["Request assistance", "Radio check"]
        with ThreadPoolExecutor(2) as pool:
            codes = list(pool.map(write, options))
        self.assertCountEqual(codes, [200, 409])
        self.assertEqual([e["text"] for e in f.api(f.path)["edits"]], [options[codes.index(200)]])

    def test_exact_chicago_range_session_logout_and_replay(self):
        f = self.f
        dates = dict(first=web.DAY, last="2020-01-11")
        preview = f.api("ai/backfill", dates)
        token = dict(approval=preview["approval"], confirm=True)
        f.api("ai/backfill", web.RANGE | token, 409)
        f.api("logout", {})
        f.login()
        f.api("ai/backfill", dates | token, 409)
        preview = f.api("ai/backfill", web.RANGE)
        late = f.state.archive.save(Clip(web.START+10, Channel(), (), bytes(320)))
        confirm = web.RANGE | dict(confirm=True, approval=preview["approval"])
        self.assertEqual(f.api("ai/backfill", confirm)["queued"], 1)
        self.assertTrue(f.api("ai/backfill", confirm)["replayed"])
        self.assertEqual(f.api("ai")["backlog"], 1)
        self.assertEqual(f.api("transcript/" + late)["state"], "skipped")

    def test_rejects_ambiguous_and_malformed_selections(self):
        f = self.f
        for changes in (dict(talkgroups=["121"]), dict(channels=["Dispatch"]),
                        dict(selections=[dict(kind="trunked", talkgroup="121")]),
                        dict(selections=[dict(TG, system=" ")]), dict(selections=[dict(TG, name="X")]),
                        dict(selections=[dict(LOCAL, hz=True)]), dict(selections=[dict(LOCAL, hz=1.1)]),
                        dict(selections=[dict(LOCAL, modulation="")]), dict(review_required=False)):
            with self.subTest(changes=changes):
                f.api("ai/settings", dict(changes, mode="selected"), 422)
        approved = dict(mode="selected", selections=[TG, LOCAL])
        self.assertEqual(f.api("ai/settings", approved)["settings"]["selections"], [TG, LOCAL])


class OwnerQueue(unittest.TestCase):
    def setUp(self):
        self.f = j.JobTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.jobs = self.f.jobs
        self.jobs.configure(dict(mode="demand"))

    def preview(self):
        return self.jobs.backfill(*BOUNDS, session="test")

    def confirm(self, preview, **extra):
        return self.jobs.backfill(*BOUNDS, True, session="test", approval=preview["approval"], **extra)

    def restart(self):
        self.jobs.close()
        self.jobs = self.f.jobs = self.f.open()

    def test_frequency_hops_and_complete_conventional_identities(self):
        f = self.f
        self.jobs.configure(dict(mode="selected", selections=[TG, LOCAL]))
        trunk = Channel(**TG, name="Dispatch")
        local = Channel(**LOCAL)
        def save(ch, *flags):
            return f.archive.save(Clip(j.STAMP, ch, flags, b"\x01\x00"*8000))
        wanted = [save(replace(trunk, hz=hz)) for hz in (851000000, 852000000)]
        wanted.append(save(local))
        other = [save(replace(trunk, system="Other")), save(replace(trunk, system="")),
                 save(replace(trunk, talkgroup="")), save(replace(local, system="Other")),
                 save(replace(local, department="Other")), save(replace(local, name="Other")),
                 save(replace(local, hz=None)), save(replace(local, hz=154000001)),
                 save(replace(local, modulation="NFM"))]
        other.extend(save(trunk, flag) for flag in ("encrypted", "unauthorized", "excluded",
                     "stale_status", "channel_uncertain", "uncertain_channel", "unconfirmed_tail"))
        self.assertEqual(self.preview()["count"], 3)
        self.jobs.tick()
        self.assertEqual(self.jobs.status()["backlog"], 3)
        for key in other:
            self.assertEqual(self.jobs.transcript(key)["state"], "skipped")
            for action in ("queue", "retry"):
                with self.assertRaises(ValueError):
                    perform(self.jobs, key, action)
        for key in wanted:
            self.assertEqual(f.staged()["source"], key)
            f.reply(f.staged(), data=j.SAFE)
            self.jobs.tick()
        self.assertEqual({k for k,v in self.jobs.transcripts(wanted+other).items()
                          if v["state"] == "usable"}, set(wanted))

    def test_recheck_before_transfer_and_result_import(self):
        self.jobs.configure(SELECTED)
        for during in ("dispatch", "import"):
            key = self.f.record()
            perform(self.jobs, key, "queue")
            if during == "import":
                self.jobs.tick()
                self.f.reply(self.f.staged())
            archive = self.f.archive
            with archive._db:
                archive._db.execute("UPDATE calls SET system=? WHERE id=?", ("Elsewhere", key))
            self.jobs.next_sweep = time.monotonic()+60
            self.jobs.tick()
            self.f.clean()
            self.assertEqual(self.jobs.transcript(key)["segments"], [])
            self.assertEqual(self.jobs.status()["backlog"], 0)

    def test_equal_count_substitution_replaced_source_and_changed_metadata(self):
        f = self.f
        old, replaced, changed = [f.record() for _ in range(3)]
        preview = self.preview()
        perform(self.jobs, old, "remove")
        new = f.record()
        path = f.archive.path(replaced)
        path.write_bytes(path.read_bytes()[:-2]+b"ab")
        with f.archive._db:
            f.archive._db.execute("UPDATE calls SET system=? WHERE id=?", ("Elsewhere", changed))
        self.assertEqual(self.preview()["count"], preview["count"])
        self.assertEqual(self.confirm(preview)["queued"], 0)
        self.assertTrue(self.jobs.transcript(old)["removed"])
        self.assertIsNone(self.jobs._speech(new))
        self.assertEqual(self.confirm(self.preview())["queued"], 3)

    def test_approval_controls_expiration_settings_weights_restart_and_capacity(self):
        f = self.f
        for _ in range(3):
            f.record()
        old = self.preview()
        with patch("radio.jobs.time.monotonic", return_value=time.monotonic()+PREVIEW_SECONDS+1):
            with self.assertRaises(Conflict):
                self.confirm(old)
        for changes in (dict(paused=True), dict(model="base.en"), SELECTED):
            old = self.preview()
            self.jobs.configure(changes)
            with self.assertRaises(Conflict):
                self.confirm(old)
            self.jobs.configure(dict(mode="demand", paused=False, model="tiny.en"))
            with self.assertRaises(Conflict):
                self.confirm(old)
        old = self.preview()
        f.ready(hashes={"tiny.en": "b"*64, "qwen": "a"*64})
        with self.assertRaises(Conflict):
            self.confirm(old)
        old = self.preview()
        self.restart()
        with self.assertRaises(Conflict):
            self.confirm(old)
        old = self.preview()
        for _ in range(PREVIEW_LIMIT):
            self.preview()
        with self.assertRaises(Conflict):
            self.confirm(old)
        self.assertEqual(len(self.jobs.previews), PREVIEW_LIMIT)
        with patch("radio.jobs.PREVIEW_SIZE", 2):
            preview = self.preview()
        self.assertTrue(preview["more"])
        self.assertEqual(preview["count"], 2)
        with patch("radio.jobs.MAX_QUEUE", 1):
            self.assertEqual(self.confirm(preview)["queued"], 1)
        self.assertTrue(self.confirm(preview)["replayed"])
        self.assertEqual(self.jobs.status()["backlog"], 1)
        self.assertEqual(self.preview()["count"], 2)

    def test_revoked_work_only_returns_after_deliberate_confirmation(self):
        f = self.f
        self.jobs.configure(dict(mode="all"))
        revoked, cancelled, removed = [f.record() for _ in range(3)]
        excluded = f.record(flags=("excluded",))
        self.jobs.tick()
        active = f.staged()
        perform(self.jobs, cancelled, "cancel")
        perform(self.jobs, removed, "remove")
        self.jobs.configure(SELECTED)
        f.reply(active)
        self.jobs.tick()
        self.restart()
        self.jobs.tick()
        for key, reason in ((revoked, "revoked"), (cancelled, "cancelled"), (removed, "removed")):
            self.assertEqual(self.jobs.transcript(key)["reason"], reason)
        preview = self.preview()
        self.assertEqual(preview["count"], 1)
        self.assertEqual(self.jobs.status()["backlog"], 0)
        self.assertEqual(self.confirm(preview)["queued"], 1)
        self.assertEqual(self.preview()["count"], 0)
        self.jobs.tick()
        self.assertEqual(f.staged()["source"], revoked)
        self.assertNotEqual(f.staged()["token"], active["token"])
        self.assertFalse(self.jobs.transcript(excluded)["segments"])
        self.assertTrue(self.jobs.suppressed("2026-11-01"))

    def test_missing_model_cannot_approve_unpinned_work(self):
        self.f.record()
        self.f.ready(models={}, hashes={})
        preview = self.preview()
        self.assertEqual(preview["count"], 1)
        with self.assertRaises(Conflict):
            self.confirm(preview)
        self.f.ready()
        with self.assertRaises(Conflict):
            self.confirm(preview)
        self.assertEqual(self.jobs.status()["backlog"], 0)
        self.assertEqual(self.confirm(self.preview())["queued"], 1)

    def test_logout_or_expiry_during_read_rolls_back_just_that_item(self):
        f = self.f
        first, second = f.record(), f.record(j.STAMP+1)
        real = f.archive.get
        expired = False
        def slow(key):
            nonlocal expired
            expired = key == second
            return real(key)
        preview = self.preview()
        with patch.object(f.archive, "get", side_effect=slow):
            result = self.confirm(preview, authorized=lambda: not expired)
        self.assertEqual(result["queued"], 1)
        self.assertEqual(self.jobs._speech(first)["state"], "pending")
        self.assertIsNone(self.jobs._speech(second))
        preview = self.preview()
        with patch("radio.jobs.time.monotonic", return_value=time.monotonic()) as clock:
            def delayed(key):
                clock.return_value += PREVIEW_SECONDS + 1
                return real(key)
            with patch.object(f.archive, "get", side_effect=delayed), self.assertRaises(Conflict):
                self.confirm(preview)
        self.assertIsNone(self.jobs._speech(second))

    def test_same_bytes_do_not_authorize_new_channel_or_start_time(self):
        key, staged = self.f.begin()
        self.f.reply(staged)
        self.jobs.tick()
        self.f.archive.bookmark(key, True)
        saved = self.jobs.transcript(key)
        self.assertEqual(saved["state"], "usable")
        clip = self.f.archive.get(key)
        for change in (dict(start=j.STAMP+60), dict(system="Elsewhere"), dict(flags=["excluded"])):
            with patch.object(self.f.archive, "get", return_value=clip | change):
                self.assertFalse(self.jobs.transcript(key)["segments"])
        self.assertEqual(self.jobs.transcript(key), saved)

    def test_database_fault_during_confirmation_does_not_strand_the_approval(self):
        for _ in range(3):
            self.f.record()
        enqueue = self.jobs._enqueue

        def failing(after):
            calls = iter(range(10))
            def attempt(*args, **kwargs):
                if next(calls) >= after:
                    raise sqlite3.OperationalError("synthetic disk fault")
                return enqueue(*args, **kwargs)
            return patch.object(self.jobs, "_enqueue", side_effect=attempt)

        # Nothing admitted. The same unexpired approval works after recovery.
        preview = self.preview()
        with failing(0), self.assertRaises(sqlite3.OperationalError):
            self.confirm(preview)
        self.assertEqual(self.jobs._count(), 0)
        with failing(1):
            result = self.confirm(preview)
        # Partly admitted. Report it, and return the same receipt on replay.
        self.assertEqual((result["queued"], self.jobs._count()), (1, 1))
        self.assertEqual(self.confirm(preview), result | {"replayed": True})
        self.assertEqual(self.confirm(self.preview())["queued"], 2)

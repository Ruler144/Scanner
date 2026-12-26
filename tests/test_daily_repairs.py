"""Daily request identity, scheduling and source coverage using synthetic local data."""
import json
import shutil
import sqlite3
import unittest
from unittest.mock import patch

from tests.actions import perform
from radio.daily import Daily, _migrate, boundaries
from radio.health import Health, private_db
from tests import test_daily as days
from tests import test_jobs as jobs

DAY, START, END = days.DAY, days.START, days.END
SAFE, BLOCKED = "Request assistance.", "Engine 14 returning to station."
SELECTED = dict(mode="selected", selections=[
    dict(kind="trunked", system="Synthetic", talkgroup="121")])


class RequestTests(unittest.TestCase):
    """Use the real SQLite ledgers, guarded worker exchange and archive."""
    def setUp(self):
        self.f = jobs.JobTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.attach()
        self.f.jobs.configure(dict(mode="demand", summary=True))

    def attach(self):
        f = self.f
        self.daily = Daily(f.root, f.archive, Health(f.root))
        self.daily.enable(f.jobs)
        f.jobs.on_remove, f.jobs.on_change = self.daily.remove, self.daily.changed

    def restart(self):
        self.f.jobs.close()
        self.f.jobs = self.f.open()
        self.attach()

    def transcribe(self, key):
        f = self.f
        perform(f.jobs, key, "queue")
        f.jobs.tick()
        f.reply(f.staged(), data=[dict(start=.25, end=.5, text=SAFE)])
        f.jobs.tick()
        self.assertEqual(f.jobs.transcript(key)["state"], "usable")

    def summary_jobs(self):
        return self.f.jobs.db.execute("SELECT * FROM jobs WHERE kind='summary'").fetchall()

    def finish(self):
        f = self.f
        f.jobs.tick()
        request = f.staged()
        self.assertEqual(request["kind"], "summary")
        f.reply(request, data=[0])
        f.jobs.tick()
        with private_db(self.daily.path) as db:
            db.execute("UPDATE reports SET due=0 WHERE day=?", (DAY,))
        self.daily.tick()
        view = self.daily.view(DAY)
        self.assertEqual(view["summary"]["state"], "complete")
        self.assertEqual([(e["text"], e["offset"]) for e in view["items"]], [(SAFE, .25)])
        self.assertFalse(view["stale"])

    def test_removed_day_recreated_after_old_scan_processes_new_speech(self):
        f, daily = self.f, self.daily
        key = f.record(START + 10)
        daily.generate(DAY)
        old, source = daily._report(DAY), daily._source

        def replace_after_scan(day):
            yield from source(day)
            self.transcribe(key)
            f.jobs.discard_summaries(day)
            daily.generate(day)

        with patch.object(daily, "_source", side_effect=replace_after_scan):
            daily.tick()
        new = daily._report(DAY)
        self.assertEqual(new["generation"], old["generation"])
        self.assertNotEqual(new["request_id"], old["request_id"])
        self.assertEqual((new["state"], new["version"]), ("pending", 0))
        daily._defer(old)
        self.assertEqual(daily._report(DAY)["due"], 0)
        self.restart()
        self.assertEqual(self.daily._report(DAY)["request_id"], new["request_id"])
        self.daily.tick()
        self.assertEqual([r["request_id"] for r in self.summary_jobs()], [new["request_id"]])
        self.finish()

    def test_stale_worker_cannot_abstain_for_a_new_request(self):
        f, daily = self.f, self.daily
        self.transcribe(f.record(START))
        daily.generate(DAY)
        daily.tick()
        f.jobs.tick()
        old = f.staged()
        daily.generate(DAY)
        daily.tick()
        f.reply(old, data=[])
        f.jobs.tick()
        self.assertNotEqual(f.staged()["token"], old["token"])
        self.assertEqual(daily.view(DAY)["summary"]["state"], "pending")
        self.finish()

    def test_replacement_while_rendering_cannot_inherit_removed_selection(self):
        f, daily = self.f, self.daily
        self.transcribe(f.record(START))
        daily.generate(DAY)
        daily.tick()
        self.finish()
        source = daily._source

        def replace(day):
            yield from source(day)
            f.jobs.discard_summaries(day)
            daily.generate(day)

        with patch.object(daily, "_source", side_effect=replace):
            result = daily.view(DAY)
        self.assertEqual(result["items"], [])
        self.assertEqual(result["summary"]["highlights"], 0)
        self.assertEqual(result["summary"]["state"], "pending")
        self.assertEqual(daily._report(DAY)["due"], 0)

    def test_empty_report_loses_consent_across_scope_change_and_restart(self):
        f = self.f
        key = f.record(START)
        self.daily.generate(DAY)
        self.daily.tick()
        old = self.daily._report(DAY)
        self.assertEqual((old["state"], old["batches"]), ("complete", 0))
        f.jobs.configure(SELECTED)
        self.restart()
        self.assertEqual(self.daily.view(DAY)["summary"]["state"], "idle")
        self.transcribe(key)
        self.daily.tick()
        f.jobs.tick()
        self.assertFalse(self.summary_jobs())
        f.clean()
        self.assertEqual(f.jobs.transcript(key)["segments"][0]["text"], SAFE)
        self.daily.generate(DAY)
        self.assertNotEqual(old["scope"], self.daily._report(DAY)["scope"])
        self.daily.tick()
        self.finish()

    def test_scope_rotation_during_scan_disallows_old_submission(self):
        f, daily = self.f, self.daily
        self.transcribe(f.record(START))
        daily.generate(DAY)
        source = daily._source

        def change_scope(day):
            yield from source(day)
            f.jobs.configure(SELECTED)
            daily.generate(day)

        with patch.object(daily, "_source", side_effect=change_scope):
            daily.tick()
        self.assertFalse(self.summary_jobs())
        self.assertEqual(daily._report(DAY)["state"], "pending")
        daily.tick()
        self.finish()

    def test_scope_commit_before_delivery_preserves_suppression_and_newer_request(self):
        f = self.f
        self.transcribe(f.record(START))
        f.jobs.discard_summaries("2025-02-19")
        self.daily.generate(DAY)
        self.daily.tick()
        f.jobs.tick()
        old = f.staged()
        # Crash between the authorization commit and cross-database cleanup.
        with patch.object(f.jobs, "_deliver", side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                f.jobs.configure(SELECTED)
        self.restart()
        self.assertIsNone(self.daily._report(DAY))
        self.assertTrue(f.jobs.suppressed("2025-02-19"))
        self.daily.generate(DAY)
        self.daily.tick()
        f.reply(old, data=[])
        f.jobs.tick()
        self.assertNotEqual(f.staged()["token"], old["token"])
        self.finish()


class PlanningTests(unittest.TestCase):
    """A controlled fast/slow selector and deterministic Chicago clock."""
    def setUp(self):
        self.f = days.DailyTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.daily, self.jobs = self.f.daily, self.f.jobs
        self.daily.enable(self.jobs)

    def restart(self):
        self.f.daily = self.daily = Daily(self.f.root, self.f.archive, self.f.health)
        self.daily.enable(self.jobs)

    def test_scope_revokes_failed_pending_and_unstaged_reports_without_job_callbacks(self):
        self.f.record(START)
        self.f.record(END)
        for day, outcome in ((DAY, "failed"), ("2025-02-21", "pending")):
            self.daily.generate(day)
            with patch.object(self.jobs, "summary", return_value=dict(state=outcome)):
                self.daily.tick()
            self.assertEqual(self.daily._report(day)["state"], outcome)
        self.daily.generate("2025-02-19")
        self.jobs.scope = "b" * 32
        self.restart()
        with patch.object(self.jobs, "summary") as submit:
            for day in (DAY, "2025-02-21", "2025-02-19"):
                self.daily.changed(day)
                self.daily.tick()
                self.assertEqual(self.daily.view(day)["summary"]["state"], "idle")
            submit.assert_not_called()

    def test_reenable_before_clock_skips_disabled_days_once_across_restart(self):
        with patch("radio.daily.time.time", return_value=START - 86400 + 1200):
            self.daily.schedule(True)
            self.daily.tick()
            self.assertEqual(self.daily.schedule()["last"], "2025-02-18")
            self.daily.schedule(False)
        self.f.record(START + 60)
        self.f.record(END + 60)
        with patch("radio.daily.time.time", return_value=END + 86400 + 300):
            self.daily.schedule(True)
            self.restart()
            self.daily.tick()
            self.assertEqual(self.daily.schedule()["last"], "2025-02-18")
            self.assertEqual(self.daily.view(DAY)["summary"]["state"], "idle")
        for minute in (15, 16):
            self.daily.tick(now=END + 86400 + minute*60)
        self.assertEqual(self.daily.schedule()["last"], "2025-02-21")
        self.assertEqual(self.daily.view("2025-02-21")["summary"]["version"], 1)
        self.assertIsNone(self.daily._report(DAY))

    def test_reenable_after_clock_skips_trigger_even_without_prior_success(self):
        with patch("radio.daily.time.time", return_value=START):
            self.daily.schedule(True)
            self.daily.schedule(False)
        with patch("radio.daily.time.time", return_value=END + 1200):
            self.daily.schedule(True)
            self.daily.tick()
        self.assertIsNone(self.daily._report(DAY))
        self.daily.tick(now=END + 86400 + 900)
        self.assertEqual(self.daily.schedule()["last"], "2025-02-21")

    def test_spring_missing_hour_and_restart_in_second_fall_hour(self):
        spring = boundaries("2026-03-08")[0]
        fall = boundaries("2026-11-01")[0]
        with patch("radio.daily.time.time", return_value=spring):
            self.daily.schedule(True, "02:15")
        self.daily.tick(now=spring + 7199)
        self.assertEqual(self.daily.schedule()["last"], "")
        self.daily.tick(now=spring + 7200)  # 03:00 CDT
        self.assertEqual(self.daily.schedule()["last"], "2026-03-07")
        with patch("radio.daily.time.time", return_value=fall):
            self.daily.schedule(True, "01:45")
        self.restart()
        self.daily.tick(now=fall + 7200)  # 01:00 CST, after 01:45 CDT
        self.assertEqual(self.daily.schedule()["last"], "2026-10-31")
        self.daily.tick(now=fall + 10800)
        self.assertEqual(self.daily._report("2026-10-31")["version"], 1)

    def test_scope_change_only_allows_a_future_schedule_trigger(self):
        with patch("radio.daily.time.time", return_value=START):
            self.daily.schedule(True)
        self.jobs.scope = "c" * 32
        self.daily.tick(now=END + 1200)
        self.assertIsNone(self.daily._report(DAY))
        self.daily.tick(now=END + 86400 + 900)
        self.assertEqual(self.daily._report("2025-02-21")["version"], 1)

    def test_steady_arrivals_bound_first_deadline_and_account_for_each_source(self):
        expected = {self.f.record(START)}
        self.daily.generate(DAY)
        with patch("radio.daily.time.time") as clock:
            for i in range(20):
                clock.return_value = START + 60 + 3*i
                expected.add(self.f.record(START + 1 + i))
                self.daily.changed(DAY)
                self.daily.tick()
                if i == 1:
                    self.assertEqual(self.daily._delay(), 1)
            self.assertGreater(self.daily._report(DAY)["sent"], 0)
            clock.return_value += 5
            self.daily.tick()
        result = self.daily.view(DAY)
        summary = result["summary"]
        self.assertEqual((summary["state"], summary["sources"], summary["sent"],
                          summary["ranked"], summary["batches"]), ("complete", 21, 21, 21, 2))
        self.assertEqual(result["full_categories"]["usable"], len(expected))
        # Each source occurs exactly once in the final pass, including cache hits.
        with patch.object(self.jobs, "summary", wraps=self.jobs.summary) as submit:
            self.f.run_day()
        references = [k for c in submit.call_args_list for k, _ in c.kwargs["refs"]]
        self.assertCountEqual(references, expected)

    def test_slow_snapshot_survives_restart_capacity_backlog_and_late_arrivals(self):
        first = self.f.record(START + 10)
        self.f.record(END)
        self.daily.generate(DAY)
        self.daily.generate("2025-02-21")
        with patch("radio.daily.time.time") as clock:
            clock.return_value = END + 15
            with patch.object(self.jobs, "summary", side_effect=ValueError("full")):
                self.daily.tick()
            self.assertEqual(set(json.loads(self.daily._report(DAY)["snapshot"])), {first})
            self.assertEqual(self.daily._delay(), .1)  # Another day is already due.
            self.daily.tick()
            self.assertEqual(self.daily._report("2025-02-21")["state"], "complete")
            self.restart()
            self.f.record(START + 1)
            self.daily.changed(DAY)
            clock.return_value += 2
            with patch.object(self.jobs, "summary", return_value=dict(state="pending")) as submit:
                self.daily.tick()
            self.assertEqual([k for k, _ in submit.call_args.kwargs["refs"]], [first])
            clock.return_value += 5
            self.daily.tick()
            partial = self.daily._report(DAY)
            self.assertEqual((partial["state"], partial["sent"], partial["version"]), ("pending", 1, 1))
            self.assertTrue(self.daily.view(DAY)["stale"])
            clock.return_value += 1
            self.daily.tick()
            final = self.daily._report(DAY)
            self.assertEqual((final["state"], final["sent"], final["version"]), ("complete", 2, 2))

    def test_edit_during_pending_snapshot_invalidates_old_candidate(self):
        key = self.f.record(START)
        with patch.object(self.jobs, "summary", return_value=dict(state="pending")):
            self.f.run_day()
        old = self.daily._report(DAY)
        self.jobs.clips[key] = days.transcript(BLOCKED, "b")
        self.daily.changed(DAY)
        with patch("radio.daily.time.time", return_value=old["due"] + 5):
            self.daily.tick()
            self.assertNotEqual(self.daily._report(DAY)["request_id"], old["request_id"])
            self.daily.tick()
        report = self.daily.view(DAY)
        self.assertFalse(report["items"])
        self.assertEqual(report["summary"]["omitted"], 1)

    def test_edit_after_ranking_cannot_publish_pre_edit_selection(self):
        key = self.f.record(START)
        submit = self.jobs.summary

        def edit_after_choice(*args, **kwargs):
            result = submit(*args, **kwargs)
            self.jobs.clips[key] = days.transcript(BLOCKED, "b")
            self.daily.changed(DAY)
            return result

        with patch.object(self.jobs, "summary", side_effect=edit_after_choice):
            self.f.run_day()
        row = self.daily._report(DAY)
        self.assertEqual((row["state"], row["version"], row["selected"]), ("pending", 0, "[]"))
        with patch("radio.daily.time.time", return_value=row["due"] + 1):
            self.daily.tick()
        self.assertEqual(self.daily._report(DAY)["omitted"], 1)

    def test_late_insert_cannot_jump_a_different_days_waiting_batch(self):
        self.f.record(START)
        self.f.record(END)
        self.f.run_day()
        self.daily.generate("2025-02-21")
        with patch.object(self.jobs, "summary", return_value=dict(state="pending")):
            self.daily.tick()
        older = self.daily._report("2025-02-21")
        self.f.record(START + 1)
        with patch("radio.daily.time.time", return_value=older["due"] + 1):
            self.daily.tick()
            self.assertEqual(self.daily._report("2025-02-21")["state"], "complete")
            self.assertEqual(self.daily._report(DAY)["state"], "pending")
            self.daily.tick()
        self.assertEqual(self.daily._report(DAY)["sent"], 2)

    def test_safe_candidate_in_either_order_preserves_full_day_counts_when_filtered(self):
        blocked = self.f.record(START + 1, text=BLOCKED)
        safe = self.f.record(START + 2, days.LOCAL, text=SAFE, flags=("packet_gap",))
        self.f.record(START + 3, state="pending")
        for winner, withheld in ((safe, blocked), (blocked, safe)):
            self.jobs.clips[winner] = days.transcript(SAFE, "b")
            self.jobs.clips[withheld] = days.transcript(BLOCKED, "c")
            with patch.object(self.jobs, "summary", wraps=self.jobs.summary) as submit:
                view = self.f.run_day()
            self.assertEqual(submit.call_args.args[2], [SAFE])
            self.assertEqual([(e["call"]["id"], e["text"], e["offset"]) for e in view["items"]],
                             [(winner, SAFE, .025)])
            self.assertEqual(view["flagged"], 1)
            self.assertEqual(view["health"]["unknown"], END - START)
            summary = view["summary"]
            self.assertEqual([summary[k] for k in ("sources", "sent", "partial", "ranked",
                                                    "omitted", "abstentions", "highlights")],
                             [2, 2, 0, 1, 1, 0, 1])
            filtered = self.daily.view(DAY, {"system": self.f.archive.get(withheld)["system"]})
            self.assertEqual(filtered["summary"], summary)
            self.assertEqual(filtered["full_categories"], view["categories"])
            self.assertEqual(filtered["categories"]["usable"], 1)
            self.assertEqual((filtered["item_count"], filtered["items"]), (0, []))

    def test_all_blocked_and_long_spans_never_reach_selector(self):
        self.f.record(START, text=BLOCKED)
        self.f.record(START + 1, text="Copy " * 100 + SAFE)
        with patch.object(self.jobs, "summary") as submit:
            result = self.f.run_day()
        submit.assert_not_called()
        self.assertFalse(result["items"])
        self.assertEqual([result["summary"][k] for k in (
            "sources", "sent", "ranked", "omitted", "abstentions", "batches", "highlights")],
            [2, 2, 0, 2, 0, 0, 0])

    def test_one_multibatch_source_partial_then_abstained_then_complete(self):
        key = self.f.record(START)
        self.jobs.clips[key]["segments"] = [
            dict(start=i*.005, end=(i+1)*.005, text=SAFE) for i in range(17)]
        success, abstain = dict(state="usable", output=[0]), dict(state="usable", output=[])
        with patch.object(self.jobs, "summary", side_effect=[success, dict(state="failed")]):
            failed = self.f.run_day()
        self.assertEqual([failed["summary"][k] for k in ("sources", "sent", "partial",
                          "ranked", "batches", "failed", "abstentions", "highlights")],
                         [1, 0, 1, 1, 2, 1, 0, 1])
        with patch.object(self.jobs, "summary", side_effect=[abstain, abstain]):
            abstained = self.f.run_day()
        self.assertEqual([abstained["summary"][k] for k in ("sources", "sent", "partial",
                          "ranked", "batches", "failed", "abstentions", "highlights")],
                         [1, 1, 0, 1, 2, 0, 2, 0])
        good = self.f.run_day()
        self.assertEqual(good["summary"]["sent"], 1)
        self.assertEqual(good["summary"]["highlights"], 2)
        self.assertEqual([e["offset"] for e in good["items"]], [0, .08])

    def test_multiple_valid_indices_are_invalid_together(self):
        self.f.record(START)
        self.f.record(START + 1)
        with patch.object(self.jobs, "summary", return_value=dict(state="usable", output=[0, 1])):
            view = self.f.run_day()
        self.assertEqual((view["summary"]["failed"], view["summary"]["abstentions"]), (1, 0))
        self.assertFalse(view["items"])


class DailyMigrationTests(unittest.TestCase):
    def test_v1_interrupted_migration_stopped_backup_rollback_and_retry(self):
        f = days.DailyTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        path = f.daily.path
        # Reproduce the original daily ledger. No user or live files are read.
        with private_db(path) as db:
            db.executescript("""
                CREATE TABLE schedule (
                  id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER, clock TEXT, last TEXT);
                INSERT INTO schedule VALUES (1,1,'01:30','2025-02-19');
                CREATE TABLE reports (
                  day TEXT PRIMARY KEY, generation INTEGER DEFAULT 1, state TEXT,
                  due REAL DEFAULT 0, retry INTEGER DEFAULT 0, version INTEGER DEFAULT 0,
                  selected TEXT DEFAULT '[]', seen INTEGER DEFAULT 0, sent INTEGER DEFAULT 0,
                  batches INTEGER DEFAULT 0, failed INTEGER DEFAULT 0, completed REAL);
                INSERT INTO reports(day, state, version) VALUES('2025-02-20', 'complete', 3);
                CREATE TABLE progress (
                  id INTEGER PRIMARY KEY CHECK(id=1), through INTEGER, armed TEXT);
                INSERT INTO progress VALUES (1,12,'2025-01-01');
                PRAGMA user_version=1;
            """)
        backup = f.root / "stopped-v1.sqlite3"
        shutil.copy2(path, backup)
        with self.assertRaises(sqlite3.DatabaseError), private_db(path) as db:
            # Interrupt after the column changes, immediately before the index.
            db.set_authorizer(lambda action, *args: sqlite3.SQLITE_DENY
                              if action == sqlite3.SQLITE_CREATE_INDEX else sqlite3.SQLITE_OK)
            _migrate(db, 0, f.jobs.scope)
        self.assertEqual(path.read_bytes(), backup.read_bytes())
        for attempt in range(2):
            if attempt:
                shutil.copy2(backup, path)
            f.daily.enable(f.jobs)
            f.daily.enable(f.jobs)
            with private_db(path) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
                self.assertEqual(tuple(db.execute("SELECT through, armed FROM progress").fetchone()),
                                 (12, "2025-01-01"))
                self.assertEqual(db.execute("SELECT version FROM reports").fetchone()[0], 3)
            self.assertEqual(f.daily.schedule(), dict(enabled=True, clock="01:30", last="2025-02-19"))
            # Legacy references have no provable authorization and remain invisible.
            self.assertIsNone(f.daily._report(DAY))
            f.daily.generate(DAY)
            fresh = f.daily._report(DAY)
            self.assertEqual((fresh["version"], fresh["scope"]), (0, f.jobs.scope))
            self.assertEqual(len(fresh["request_id"]), 32)

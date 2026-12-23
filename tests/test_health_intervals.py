"""Real persisted coverage rows with deterministic UTC and Chicago boundaries."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from radio.daily import boundaries
from radio.health import Health, private_db


class CoverageTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.start = boundaries("2025-02-20")[0]
        self.health = Health(self.root)
        self.health.event("online", self.start)
        for seconds in (0, 20, 40, 60):
            self.health._persist(self.start + seconds)

    def check(self, report, received, offline, unknown, outages=0):
        self.assertEqual(tuple(report[k] for k in ("received", "offline", "unknown", "outages")),
                         (received, offline, unknown, outages))
        for field in ("received", "offline", "unknown"):
            self.assertGreaterEqual(report[field], 0)

    def test_restart_overlap_duplicates_do_not_erase_later_unknown(self):
        second = Health(self.root)
        second.event("online", self.start+30)
        second._persist(self.start+30)
        second._persist(self.start+60)
        report = second.coverage(self.start, self.start+60)
        self.check(report, 60, 0, 0)
        self.assertTrue(report["degraded"])
        self.check(second.coverage(self.start, self.start+90), 60, 0, 30)

    def test_conflicting_evidence_is_unknown_even_when_online_is_longer(self):
        other = Health(self.root)
        for seconds in (30, 60, 80):
            other._persist(self.start + seconds)
        report = other.coverage(self.start, self.start+90)
        self.check(report, 30, 20, 40, 1)
        self.assertTrue(report["degraded"])
        with patch("radio.health.time.time", return_value=self.start+50):
            self.check(other.coverage(self.start, self.start+90), 30, 0, 20)

    def test_live_rollback_preserves_history_and_real_gap_and_drop_counts(self):
        self.health.event("offline", self.start+30)
        self.health._persist(self.start+30)
        self.health.event("gap", self.start+32)
        self.health.event("drop", self.start+33)
        self.health._persist(self.start+60)
        self.health._persist(self.start+120)  # long stall without heartbeats
        self.health._persist(self.start+140)
        report = Health(self.root).coverage(self.start, self.start+140)
        self.check(report, 30, 20, 90, 1)
        self.assertTrue(report["degraded"])
        self.assertEqual((report["gaps"], report["dropped"]), (1, 1))

    def test_real_outages_and_adjacent_offline_intervals(self):
        with private_db(self.health.path) as db:
            db.executemany("INSERT INTO periods VALUES (?,?,?)",
                           [(self.start+a, self.start+b, on) for a, b, on in
                            [(60, 80, 0), (80, 85, 0), (85, 95, 1), (95, 100, 0)]])
        report = self.health.coverage(self.start, self.start+101)
        self.check(report, 70, 30, 1, 2)
        self.assertFalse(report["degraded"])

    def test_cross_midnight_union_over_each_chicago_day_length(self):
        for day, hours in (("2024-03-10", 23), ("2024-05-12", 24), ("2024-11-03", 25)):
            with self.subTest(day=day):
                a, b = boundaries(day)
                with private_db(self.health.path) as db:
                    db.executemany("INSERT INTO periods VALUES (?,?,1)",
                                   [(a-60, a+100), (a+30, b-90), (b-120, b+60)])
                report = self.health.coverage(a, b)
                self.check(report, hours * 3600, 0, 0)
                self.assertTrue(report["degraded"])
                self.check(self.health.coverage(b, b+120), 60, 0, 60)

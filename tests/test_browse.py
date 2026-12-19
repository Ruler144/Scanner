"""Private browsing windows, History membership and the uncapped daily scan."""
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from radio.config import Config
from radio.model import Channel, Clip
from radio.web import create_app

ORIGIN = "http://127.0.0.1:18765"
WRITE = {"Origin": ORIGIN, "X-Console": "1"}
FIRST = int(datetime.fromisoformat("2026-11-01T06:00:00Z").timestamp())
CHANNEL = Channel(system="Test", name="Dispatch", kind="trunked", talkgroup="121", hz=851212500)


class BrowseTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("radio.recorder.seed"))
        self.enterContext(patch("radio.recorder.Demo.run", lambda _, sink, stop: stop.wait()))
        self.enterContext(patch("radio.archive.time", return_value=FIRST + 7200))
        self.app = create_app(Config(root, ORIGIN, trial=True, reserve=0))
        self.client = self.enterContext(TestClient(self.app, base_url=ORIGIN))
        self.archive = self.app.state.archive
        self.login()

    def login(self):
        login = self.client.post("/api/login", json={}, headers=WRITE)
        self.headers = {**WRITE, "X-CSRF-Token": login.json()["csrf"]}

    def save(self, when, channel=CHANNEL, flags=()):
        return self.archive.save(Clip(when, channel, flags, b"\x33\x00" * 160))

    def browse(self, filters, cursor="", check=False, status=200):
        response = self.client.post("/api/browse", headers=self.headers, json={
            "filters": filters, "cursor": cursor, "check": check,
        })
        self.assertEqual(response.status_code, status)
        self.assertIn("no-store", response.headers["cache-control"])
        return response.json()

    def test_stable_pages_ties_and_late_publication(self):
        for arrivals in (0, 1, 49, 50, 51, 117):
            with self.subTest(arrivals=arrivals):
                channel = replace(CHANNEL, system=f"Test {arrivals}")
                filters = {"system": channel.system}
                original = [(FIRST + i // 30 + 0.1234567, self.save(FIRST + i // 30 + 0.1234567, channel))
                            for i in range(100)]
                first = self.browse(filters)
                self.assertEqual(len(first["items"]), 50)
                self.assertTrue(first["more"])
                for i in range(arrivals):
                    self.save(FIRST + 60 + i, channel)
                self.save(FIRST + 90, replace(channel, system="Unrelated"))
                delta = self.browse(filters, first["cursor"], check=True)
                self.assertEqual(delta, {"arrivals": arrivals})
                # Backfilled row with the exact timestamp of the oldest page.
                self.save(original[0][0], channel)
                second = self.browse(filters, first["cursor"])
                self.assertFalse(second["more"])
                self.assertEqual([(r["start"], r["id"]) for r in first["items"] + second["items"]],
                                 sorted(original, reverse=True))
                self.assertEqual(self.browse(filters, second["cursor"], True), {"arrivals": arrivals + 1})

    def test_cursor_bound_to_filters_and_session_and_csrf(self):
        self.save(FIRST)
        cursor = self.browse({})["cursor"]
        self.browse({"system": "Other"}, cursor, status=422)
        self.browse({}, cursor[:-1] + ("0" if cursor[-1] != "0" else "1"), status=422)
        for invalid in ("a", "1" * 129, "../file", 123, None):
            self.browse({}, invalid, status=422)
        self.browse({"unexpected": "value"}, status=422)
        self.browse({"bookmarked": "false"}, status=422)
        self.browse({"start": "2026-11-01T01:30"}, status=422)
        self.browse({"check": 42}, status=422)
        self.browse({}, check=True, status=422)
        self.login()
        self.browse({}, cursor, status=422)
        self.assertEqual(self.client.post("/api/browse", json={"filters": {}}, headers=WRITE).status_code, 403)
        self.client.post("/api/logout", json={}, headers=self.headers)
        self.browse({}, status=401)
        self.login()
        self.app.state.auth.revoke(self.client.cookies["radio-demo"])
        self.browse({}, status=401)

    def test_group_exactness_fall_hours_missing_fields_and_hops(self):
        expected = {}
        for hour in (FIRST, FIRST + 3600):
            for ch in (
                CHANNEL, replace(CHANNEL, talkgroup="222"), replace(CHANNEL, talkgroup="", hz=None),
                replace(CHANNEL, talkgroup=""), replace(CHANNEL, name=""), replace(CHANNEL, system=""),
                Channel(name="Dispatch", kind="conventional", department="North", hz=150000000),
                Channel(name="Dispatch", kind="conventional", department="South", hz=150000000),
                Channel(name="Dispatch", kind="conventional", department="South", hz=None),
                Channel(name="Dispatch", kind="conventional", department="South", hz=None, modulation="FM"),
                Channel(),
            ):
                ids = {self.save(hour + 1800, ch)}
                if ch == CHANNEL:
                    ids.add(self.save(hour + 1801, replace(ch, hz=854500000)))
                expected[(hour, ch.name, ch.system, ch.kind, ch.talkgroup, ch.department,
                          ch.modulation, None if ch.talkgroup else ch.hz)] = ids
        groups = self.client.get("/api/history").json()
        self.assertEqual(len(groups), len(expected))
        self.save(FIRST + 1802)  # late insert must not change a group already displayed
        for g in groups:
            group = {k: v for k, v in g.items() if k not in {"count", "seconds", "truncated"}}
            ids = expected.pop(tuple(g[k] for k in (
                "start", "name", "system", "kind", "talkgroup", "department", "modulation", "hz")))
            self.assertEqual(g["count"], len(ids))
            linked = self.browse({"group": group})
            self.assertEqual({r["id"] for r in linked["items"]}, ids)
        self.assertFalse(expected)
        del group["talkgroup"]
        self.browse({"group": group}, status=422)

    def test_phrase_matching_across_batches_combines_search_terms(self):
        channel = replace(CHANNEL, name="<b>Dispatch</b>")
        for i in range(140):
            self.archive.bookmark(self.save(FIRST + i, channel), True)
        eligible = self.save(FIRST - 1, channel)
        self.archive.bookmark(eligible, True)
        hidden = self.save(FIRST, channel)  # not bookmarked
        phrase = 'unit "east" & 52'
        sizes = []

        def match(query, ids):
            self.assertEqual(query, phrase)
            sizes.append(len(ids))
            return set(ids) & {eligible, hidden}

        self.app.state.matching = match
        filters = dict(phrase=phrase, bookmarked=True, start=str(FIRST - 1), end=str(FIRST + 200),
                       talkgroup="121", name=channel.name)
        result = self.browse(filters)
        self.assertEqual([r["id"] for r in result["items"]], [eligible])
        self.assertGreater(len(sizes), 1)
        self.assertLessEqual(max(sizes), 128)
        self.assertNotIn(phrase, str(result))
        self.browse({**filters, "phrase": "different"}, result["cursor"], status=422)
        self.browse({"phrase": "x" * 121}, status=422)

    def test_uncertainty_filter(self):
        unknown = self.save(FIRST, Channel())
        uncertain = self.save(FIRST + 1, flags=("uncertain_channel",))
        self.save(FIRST + 2)
        self.save(FIRST + 3, flags=("packet_gap",))
        rows = self.browse({"uncertain": True})["items"]
        self.assertEqual([row["id"] for row in rows], [uncertain, unknown])

    def test_batch_scan_and_tail_do_not_mix_late_writes(self):
        self.assertEqual(self.archive.tail(), 0)
        earlier = self.save(FIRST - 1)
        self.save(FIRST + 3600)
        calls = []
        for i in range(513):
            when = FIRST + i // 2
            calls.append((when, self.save(when, replace(CHANNEL, name=f"Channel {i}"))))
        self.assertTrue(self.archive.history()[0]["truncated"])
        self.assertEqual(len(self.archive.history()), 500)
        through = self.archive.tail()
        iterator = self.archive.batches(FIRST, FIRST + 3600)
        rows = next(iterator)
        self.assertLessEqual(len(rows), 128)
        late = self.save(FIRST + 3400)
        for batch in iterator:
            self.assertLessEqual(len(batch), 128)
            rows.extend(batch)
        self.assertEqual([(r["start"], r["id"]) for r in rows], sorted(calls))
        self.assertEqual(sum(map(len, self.archive.batches(FIRST, FIRST + 3600))), 514)
        self.assertEqual(self.archive.get(earlier)["start"], FIRST - 1)
        self.assertEqual([r["id"] for r in self.archive.after(through)], [late])
        self.assertEqual(self.archive.after(through)[0]["rowid"], self.archive.tail())
        with self.assertRaises(KeyError):
            self.archive.get("../file")
        stats = self.archive.stats(1)
        self.assertEqual(stats["remaining"], max(0, min(stats["budget"] - stats["used"],
                                                      stats["free"] - stats["reserve"] - 262144)))

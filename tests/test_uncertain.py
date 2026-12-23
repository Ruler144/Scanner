"""Uncertain recordings must stay unattributed through every public read path."""
from dataclasses import asdict, replace
from unittest import TestCase
from unittest.mock import patch

from radio.model import Channel, Clip
from tests import test_archive as archive, test_feature_access as web


class UncertainIdentityTests(TestCase):
    def test_legacy_labels_remain_on_disk_but_are_excluded_from_identity_filters(self):
        f = archive.ArchiveTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        flags = ("unconfirmed_tail", "uncertain_channel", "channel_uncertain",
                 "stale_status", "incomplete_identity")
        keys = [f.store.save(replace(archive.CALL, flags=(flag,))) for flag in flags]
        for key in keys:
            f.store.bookmark(key, True)
        certain = f.store.save(archive.CALL)
        unit_only = f.store.save(replace(archive.CALL, flags=("unit_uncertain",)))
        f.start()
        self.assertEqual([r["id"] for r in f.store.after(0)], [*keys, certain, unit_only])
        self.assertEqual({r["id"] for r in f.store.search(uncertain=True)}, set(keys))
        self.assertEqual({r["id"] for r in f.store.search(talkgroup="430")}, {certain, unit_only})
        self.assertEqual([r["id"] for r in f.store.search(unit="002")], [certain])
        self.assertEqual(f.store.get(unit_only)["unit"], "")
        for key, flag, row in zip(keys, flags, f.store.after(0)):
            self.assertEqual(row, f.store.get(key) | {"rowid": row["rowid"]})
            self.assertTrue(row["bookmarked"])
            self.assertEqual(row["flags"], [flag])
            self.assertEqual({k: row[k] for k in asdict(Channel())}, asdict(Channel()))
            raw = f.store._db.execute("SELECT talkgroup,unit FROM calls WHERE id=?", (key,))
            self.assertEqual(tuple(raw.fetchone()), ("430", "002"))
            f.assert_playable(key, archive.PCM)

    def test_daily_history_and_browse_share_unknown_group_and_preserve_drill_down(self):
        f = web.FeatureAccess()
        self.addCleanup(f.doCleanups)
        f.start(ai=False)
        f.login()
        labelled = Channel(kind="trunked", name="Training", system="Examples",
                           talkgroup="121", unit="3201", hz=851212500)
        uncertain = f.state.archive.save(Clip(web.START+3601, labelled, ("unconfirmed_tail",), bytes(320)))
        unknown = f.state.archive.save(Clip(web.START+3602, Channel(), (), bytes(320)))

        def ids(filters):
            return {r["id"] for r in f.api("browse", {"filters": filters})["items"]}

        self.assertEqual(ids({"talkgroup": "121"}), {f.clip})
        self.assertFalse(ids({"unit": "3201"}))
        self.assertEqual(ids({"uncertain": True}), {unknown, uncertain})
        day = f.api("daily", {"day": web.DAY})
        with patch("radio.archive.time", return_value=web.START+7200):
            history = f.api("history")
        for rows, scope in ((day["channels"], "channel"), (history, "group")):
            self.assertEqual(len(rows), 2)
            for row in rows:
                expected = {unknown, uncertain} if row["kind"] == "unknown" else {f.clip}
                self.assertEqual(row["count"], len(expected))
                filters = {scope: {k: v for k, v in row.items()
                                   if k not in ("count", "seconds", "samples", "truncated")}}
                self.assertEqual(ids(filters), expected)
                if scope == "channel":
                    scoped = f.api("daily", {"day": web.DAY, **filters})
                    self.assertEqual(scoped["channels"], [row])

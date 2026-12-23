"""Rehearse the reviewed v1 sidecar upgrade on stopped, synthetic data only."""
from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

from radio import daily as daily_module
from radio.archive import Archive
from radio.auth import setup
from radio.daily import Daily
from radio.health import Health
from radio.jobs import Jobs
from radio.model import Channel, Clip
from radio.roots import validate_root
from tests.test_backup import PASS, PCM, STAMP, contents
from tests.test_jobs import WORD, exchange, private
from tools import backup

# Freeze the reviewed shapes independently of the current CREATE statements.
JOBS_V1 = """
CREATE TABLE settings(singleton INTEGER PRIMARY KEY CHECK(singleton=1), mode TEXT,
                      config TEXT, since INTEGER);
CREATE TABLE jobs(id INTEGER PRIMARY KEY, kind TEXT, source TEXT, revision TEXT,
    day TEXT, model TEXT, state TEXT, payload TEXT, output TEXT DEFAULT '[]',
    token TEXT DEFAULT '', sha256 TEXT DEFAULT '', audio_hash TEXT DEFAULT '', attempts INTEGER DEFAULT 0,
    elapsed REAL DEFAULT 0, rss INTEGER DEFAULT 0, seconds REAL DEFAULT 0, UNIQUE(kind,source,revision));
CREATE UNIQUE INDEX one_speech ON jobs(source) WHERE kind='speech';
CREATE INDEX by_state ON jobs(state,id);
CREATE INDEX by_day ON jobs(day,kind);
CREATE TABLE suppressed_days(day TEXT PRIMARY KEY);
CREATE TABLE edits(source TEXT, version INTEGER, segment INTEGER, text TEXT, edited REAL,
                   PRIMARY KEY(source,version));
PRAGMA user_version=1;
"""
DAILY_V1 = """
CREATE TABLE schedule(id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER, clock TEXT, last TEXT);
CREATE TABLE progress(id INTEGER PRIMARY KEY CHECK(id=1), through INTEGER, armed TEXT);
CREATE TABLE reports(day TEXT PRIMARY KEY, generation INTEGER DEFAULT 1, state TEXT,
    due REAL DEFAULT 0, retry INTEGER DEFAULT 0, version INTEGER DEFAULT 0,
    selected TEXT DEFAULT '[]', seen INTEGER DEFAULT 0, sent INTEGER DEFAULT 0,
    batches INTEGER DEFAULT 0, failed INTEGER DEFAULT 0, completed REAL);
INSERT INTO progress VALUES(1,0,'2025-02-18');
INSERT INTO schedule VALUES(1,0,'03:17','2025-02-18');
INSERT INTO reports(day,state) VALUES('2025-02-19','pending');
PRAGMA user_version=1;
"""
DAY = "2025-02-19"
SUPPRESSED = "2025-02-20"
SCOPE = dict(kind="trunked", system="Synthetic", talkgroup="121")


def snapshot(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute("PRAGMA user_version").fetchone()[0], tuple(db.iterdump())


class SchemaUpgrade(TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.base / "stopped"
        self.root.mkdir(mode=0o700)
        validate_root(self.root, "demo", initialize=True)
        setup(self.root, PASS)

    def legacy(self, *, mode="selected", notifications=True):
        data = self.root / "demo"
        with closing(Archive(data, "demo", 16 << 20, 0)) as archive:
            channel = Channel(name="Dispatch", **SCOPE)
            keys = [archive.save(Clip(STAMP + s, channel, (), PCM)) for s in (0, 1, 2, 3, 86400)]
            self.key, self.cancelled, self.pending, self.unseen, self.removed = keys
            archive.bookmark(self.key, True)
            self.wav = archive.path(self.key).read_bytes()
        health = Health(data)
        health.event("gap", STAMP)
        health._persist(STAMP)

        config = dict(mode=mode, channels=["Dispatch"], talkgroups=["121"], model="tiny.en",
                      idle_start=-1, idle_end=-1, paused=False, summary=True)
        for name, sql in (("jobs", JOBS_V1), ("daily", DAILY_V1)):
            path = data / (name + ".sqlite3")
            private(path, b"")
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript(sql)
        with closing(sqlite3.connect(data / "jobs.sqlite3")) as db, db:
            if notifications:
                db.execute("""CREATE TABLE report_changes(day TEXT PRIMARY KEY,
                            removed INTEGER NOT NULL CHECK(removed IN (0,1)))""")
                db.execute("INSERT INTO report_changes VALUES(?,1)", (SUPPRESSED,))
            db.execute("INSERT INTO settings VALUES(1,'demo',?,0)", (json.dumps(config),))
            db.execute("INSERT INTO suppressed_days VALUES(?)", (SUPPRESSED,))
            db.execute("INSERT INTO edits VALUES(?,1,0,'Owner edit',?)", (self.key, STAMP + 9))
            for key, state in [(self.key, "usable"), (self.cancelled, "skipped"),
                               (self.pending, "pending"), (self.removed, "removed")]:
                if mode == "all" and state == "pending":
                    continue  # No admitted speech in this test of the automatic cursor.
                db.execute("""INSERT INTO jobs(kind,source,revision,day,model,state,payload,
                            output,sha256,audio_hash) VALUES('speech',?,?,?,'tiny.en',?,?,?,?,?)""",
                           (key, "a"*64, SUPPRESSED if key == self.removed else DAY, state,
                            "b"*64, json.dumps(WORD) if key == self.key else "[]", "c"*64,
                            hashlib.sha256(self.wav).hexdigest() if key == self.key else ""))
            db.execute("""INSERT INTO jobs(kind,source,day,revision,model,state,payload)
                        VALUES('summary',?,?,'v1','qwen','pending','{}')""", (DAY, DAY))

    @contextmanager
    def session(self, root):
        data = root / "demo"
        with TemporaryDirectory() as tmp, closing(Archive(data, "demo", 16 << 20, 0)) as archive:
            inbox, results = exchange(Path(tmp))
            ready = dict(mode="demo", time=time.time(), models={"tiny.en": 123, "qwen": 456},
                         hashes={"tiny.en": "c"*64, "qwen": "d"*64})
            private(results / "ready.json", json.dumps(ready).encode())
            daily = Daily(data, archive, Health(data))
            with closing(Jobs(data, "demo", archive, inbox, results,
                              on_remove=daily.remove, on_change=daily.changed)) as jobs:
                daily.enable(jobs)
                yield jobs, daily
                self.assertEqual({p.name for p in inbox.iterdir()}, {".relay-mode"})

    def retained(self, jobs, daily):
        jobs.tick()
        daily.tick(STAMP + 100)
        self.assertEqual(jobs.status()["backlog"], 0)
        self.assertFalse(jobs._speech(self.unseen))
        self.assertEqual(jobs.transcript(self.cancelled)["reason"], "legacy")
        self.assertTrue(jobs.transcript(self.removed)["removed"])
        self.assertTrue(jobs.suppressed(SUPPRESSED))
        view = daily.view(DAY)
        self.assertFalse(view["fault"])
        self.assertEqual(view["summary"]["state"], "idle")
        self.assertEqual(view["health"]["gaps"], 1)
        self.assertEqual(daily.schedule()["clock"], "03:17")
        self.assertEqual(jobs.archive.path(self.key).read_bytes(), self.wav)
        self.assertTrue(jobs.archive.get(self.key)["bookmarked"])
        self.assertEqual(jobs.archive.get(self.key)["start"], STAMP)
        saved = jobs.transcript(self.key)
        self.assertEqual(saved["original"], WORD)
        self.assertEqual(saved["segments"][0]["text"], "Owner edit")
        self.assertEqual(saved["edits"], [dict(version=1, segment=0, text="Owner edit", edited=STAMP + 9)])

    def test_stopped_upgrade_review_restart_and_rollback(self):
        self.legacy(notifications=False)
        original = contents(self.root)
        offline, working = self.base / "backup", self.base / "working"
        digest = backup.create(self.root, offline, "demo")
        backup.verify(offline, "demo", digest)
        backup.restore(offline, working, "demo", digest)
        with self.session(working) as (jobs, daily):
            self.assertTrue(jobs.settings["review_required"] and jobs.settings["paused"])
            self.assertEqual(jobs.settings["mode"], "off")
            self.assertFalse(jobs.settings["summary"] or jobs.settings["selections"])
            self.assertEqual(jobs.transcript(self.pending)["reason"], "revoked")
            with self.assertRaises(ValueError):
                jobs.configure({"mode": "selected"})
            self.retained(jobs, daily)
            jobs.configure(dict(mode="selected", selections=[SCOPE], paused=False, summary=True))
            scope = jobs.scope
        with self.session(working) as (jobs, daily):
            self.assertEqual(jobs.scope, scope)
            self.assertFalse(jobs.settings["review_required"])
            self.retained(jobs, daily)
            # Only the revoked job and never-queued recording are offered.
            preview = jobs.backfill(STAMP - 1, STAMP + 90000, session="owner")
            self.assertEqual((preview["count"], preview["queued"]), (2, 0))
        upgraded = self.base / "v2-backup"
        backup.verify(upgraded, "demo", backup.create(working, upgraded, "demo"))
        rollback = self.base / "rollback"
        backup.restore(offline, rollback, "demo", digest)
        self.assertEqual(contents(rollback), original)
        self.assertEqual(contents(self.root), original)
        for name in ("jobs.sqlite3", "daily.sqlite3"):
            self.assertEqual(snapshot(rollback / "demo" / name)[0], 1)
            self.assertEqual(snapshot(working / "demo" / name)[0], 2)

    def test_each_transaction_rolls_back_before_commit_and_restarts(self):
        self.legacy()
        jobs_db = self.root / "demo/jobs.sqlite3"
        daily_db = self.root / "demo/daily.sqlite3"
        original = snapshot(jobs_db), snapshot(daily_db)
        upgrade, migrate = Jobs._upgrade, daily_module._migrate

        def interrupt(db):
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertTrue(db.in_transaction)
            raise sqlite3.OperationalError("interrupted before commit")

        def stop_jobs(jobs, db):
            upgrade(jobs, db)
            interrupt(db)

        def stop_daily(db, *args):
            migrate(db, *args)
            interrupt(db)

        with patch.object(Jobs, "_upgrade", stop_jobs), self.assertRaisesRegex(
                sqlite3.OperationalError, "interrupted"), self.session(self.root):
            self.fail("Jobs upgrade should have rolled back")
        self.assertEqual((snapshot(jobs_db), snapshot(daily_db)), original)
        with patch.object(daily_module, "_migrate", stop_daily), self.assertRaisesRegex(
                sqlite3.OperationalError, "interrupted"), self.session(self.root):
            self.fail("Daily upgrade should have rolled back")
        self.assertEqual(snapshot(jobs_db)[0], 2)
        self.assertEqual(snapshot(daily_db), original[1])
        # A crash between database commits leaves this recoverable mixed pair.
        offline, working = self.base / "mixed", self.base / "working"
        digest = backup.create(self.root, offline, "demo")
        backup.restore(offline, working, "demo", digest)
        with self.session(working) as (jobs, daily):
            scope = jobs.scope
            self.assertTrue(jobs.report_pending(SUPPRESSED))
            self.retained(jobs, daily)
            self.assertFalse(jobs.report_pending(SUPPRESSED))
        with self.session(working) as (jobs, daily):
            self.assertEqual(jobs.scope, scope)
            self.retained(jobs, daily)
        self.assertEqual(snapshot(working / "demo/daily.sqlite3")[0], 2)

    def test_existing_all_starts_at_the_archive_tail(self):
        self.legacy(mode="all")
        with self.session(self.root) as (jobs, daily):
            self.assertEqual(jobs.settings["mode"], "all")
            self.assertEqual(jobs.cursor, jobs.archive.tail())
            self.retained(jobs, daily)
            self.assertFalse(jobs._speech(self.pending))

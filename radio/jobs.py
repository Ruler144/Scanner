"""Trusted side of the optional local worker. Nothing here runs on the capture thread."""
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import contract
from .archive import Archive
from .jobfiles import MAX_JSON, MAX_WAV, Exchange, check_directory, check_file, read

CHICAGO = ZoneInfo("America/Chicago")
MAX_QUEUE = 4096
MAX_ATTEMPTS = 2
TIMEOUT = 240
# A transfer can hold one WAV, its manifest and a result at the same time.
TRANSFER_MARGIN = 2 << 20
DB_MARGIN = 3 << 20
REFRESH_DELAYED = "Daily report refresh delayed. Check storage and permissions."
PREVIEW_SECONDS = 180
PREVIEW_SIZE = 512
PREVIEW_LIMIT = 16
DEFAULT = dict(mode="off", selections=[], review_required=False, model="tiny.en",
               idle_start=-1, idle_end=-1, paused=False, summary=False)
SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), mode TEXT, config TEXT, since INTEGER
);
CREATE TABLE IF NOT EXISTS jobs(
    id INTEGER PRIMARY KEY, kind TEXT, source TEXT, revision TEXT,
    day TEXT, model TEXT, state TEXT, payload TEXT, output TEXT DEFAULT '[]',
    token TEXT DEFAULT '', sha256 TEXT DEFAULT '', audio_hash TEXT DEFAULT '', attempts INTEGER DEFAULT 0,
    elapsed REAL DEFAULT 0, rss INTEGER DEFAULT 0, seconds REAL DEFAULT 0,
    UNIQUE(kind, source, revision)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_speech ON jobs(source) WHERE kind='speech';
CREATE INDEX IF NOT EXISTS by_state ON jobs(state, id);
CREATE INDEX IF NOT EXISTS by_day ON jobs(day,kind);
CREATE TABLE IF NOT EXISTS suppressed_days(day TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS report_changes(
    day TEXT PRIMARY KEY, removed INTEGER NOT NULL CHECK(removed IN (0,1))
);
CREATE TABLE IF NOT EXISTS edits(
    source TEXT, version INTEGER, segment INTEGER, text TEXT, edited REAL,
    PRIMARY KEY(source, version)
);

"""
# A fresh random token for each owner decision. Returning to an earlier choice
# never makes a form from that earlier time current again. Older builds ignore
# this table, so it needs no schema version.
DECISIONS = "CREATE TABLE IF NOT EXISTS decisions(name TEXT PRIMARY KEY, token TEXT NOT NULL)"
HALTED = ("Your stop could not be saved. Processing is halted only until Relay restarts. "
          "Check storage and stop it again.")


def _digest(*items) -> str:
    return hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()


def _binding(clip):
    # Bookmarks are mutable. The recording identity, time and channel evidence
    # must survive even a stopped restore that changes every file timestamp.
    return _digest(*(clip[field] for field in (
        "source", "id", "start", "duration", "kind", "system", "department",
        "site", "name", "talkgroup", "unit", "hz", "modulation", "flags")))


def _day(clip):
    return datetime.fromtimestamp(clip["start"], CHICAGO).date().isoformat()


class Conflict(Exception):
    """A previously displayed transcript or preview is no longer current."""


def _selection(entry):
    if not isinstance(entry, dict):
        raise ValueError("Expected a channel identity")
    trunked = entry.get("kind") == "trunked"
    fields = ({"kind", "system", "talkgroup"} if trunked else
              {"kind", "system", "department", "name", "modulation", "hz"})
    if entry.keys() != fields:
        raise ValueError("Incomplete channel identity")
    for key in fields - {"hz"}:
        v = entry[key]
        if (type(v) is not str or not 0 < len(v) <= 64 or not v.isprintable()
                or v.strip() != v):
            raise ValueError("Invalid channel field")
    if trunked:
        if not re.fullmatch("[0-9]{1,9}", entry["talkgroup"]):
            raise ValueError("Invalid talkgroup ID")
    elif (entry["kind"] != "conventional" or type(entry["hz"]) is not int
          or not 1 <= entry["hz"] <= 2_000_000_000):
        raise ValueError("Invalid conventional channel")
    return dict(entry)


def _settings(changes, current):
    if not isinstance(changes, dict) or changes.keys() - DEFAULT.keys():
        raise ValueError("Unknown AI setting")
    merged = current | changes
    if merged["mode"] not in ("off", "demand", "selected", "all"):
        raise ValueError("Unknown transcription mode")
    if merged["model"] not in ("tiny.en", "base.en"):
        raise ValueError("Unknown speech model")
    for key in ("summary", "paused"):
        if type(merged[key]) is not bool:
            raise ValueError("Boolean required")
    if type(merged["review_required"]) is not bool:
        raise ValueError("Invalid review flag")
    entries = merged["selections"]
    if not isinstance(entries, list) or len(entries) > 32:
        raise ValueError("Use up to 32 exact identities")
    merged["selections"] = [_selection(e) for e in entries]
    if len({tuple(sorted(entry.items())) for entry in merged["selections"]}) != len(entries):
        raise ValueError("Duplicate channel identity")
    if merged["mode"] == "selected" and not entries:
        raise ValueError("Select an exact channel or talkgroup")
    if merged["review_required"] and merged["mode"] != "off":
        raise ValueError("Selection review required")
    a, b = merged["idle_start"], merged["idle_end"]
    if type(a) is not int or type(b) is not int or (
            (a, b) != (-1, -1) and not (0 <= a < 24 and 0 <= b < 24 and a != b)):
        raise ValueError("Use two different Chicago hours, or -1 for both")
    if merged["mode"] == "off":
        merged["summary"] = False
    return merged


def _scheduled(settings, hour):
    start, end = settings["idle_start"], settings["idle_end"]
    return (start == -1 or start <= hour < end or
            (start > end and (hour >= start or hour < end)))


def _permitted(clip, settings, *, automatic=False):
    if {"excluded", "encrypted", "unauthorized"} & set(clip["flags"]):
        return False
    if settings["mode"] == "selected":
        if {"channel_uncertain", "uncertain_channel", "unconfirmed_tail", "stale_status", "incomplete_identity"} & set(clip["flags"]):
            return False
        return any(all(clip.get(key) == value for key, value in identity.items())
                   for identity in settings["selections"])
    return settings["mode"] == "all" or (settings["mode"] == "demand" and not automatic)


class SourceUnavailable(OSError):
    """Verification failed without proof that the recording was removed or replaced."""


class CapacityLimit(ValueError):
    """Keep the automatic scan cursor before a temporarily blocked job."""


class Jobs:
    """Single trusted owner of a mode-specific derived database and file exchange."""

    def __init__(self, root: Path, mode: str, archive: Archive, inbox: Path, results: Path,
                 on_remove=None, on_change=None):
        if mode != archive.source:
            raise ValueError("Wrong archive mode")
        check_directory(root)
        self.root, self.archive, self.mode = root, archive, mode
        self.fs = Exchange(inbox, results, mode)
        self.on_remove, self.on_change = on_remove, on_change
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.thread = None
        self.budget = int(os.getenv("AI_BUDGET_MIB", "512")) << 20
        if not 8 << 20 <= self.budget <= 1 << 40:
            raise ValueError("Invalid AI budget")
        self.used = self.working = self.reports = 0
        self.limited = False
        self.error = ""
        self.models = {}
        self.hashes = {}
        self.deadline = 0
        self.sweep = 0
        self.next_sweep = 0
        self.dispatch_after = 0
        self.source_retries = {}
        self.rescan_at = None
        self.source_fault_until = 0
        self.report_current = None
        self.previews = {}
        self.settings_epoch = 0
        self.halted = ""
        self.path = root / "jobs.sqlite3"
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            check_file(os.fstat(fd), 1 << 40, minimum=0)
        finally:
            os.close(fd)
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        try:
            self._initialize()
        except Exception:
            self.db.close()
            raise

    def _initialize(self):
        self.db.execute("PRAGMA trusted_schema=OFF")
        self.db.execute("PRAGMA secure_delete=ON")
        self.db.execute("PRAGMA synchronous=FULL")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1, 2):
            raise ValueError("Unsupported AI database")
        page = self.page = self.db.execute("PRAGMA page_size").fetchone()[0]
        self.db.execute(f"PRAGMA max_page_count={self.budget // page}")
        with self.db as db:
            if version < 2:
                # executescript commits an existing transaction. Start ours
                # inside the script so every DDL and data change rolls back together.
                db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
                if version == 0:
                    db.execute("INSERT INTO settings VALUES (1,?,?,?)",
                               (self.mode, json.dumps(DEFAULT), self.archive.tail()))
                self._upgrade(db)
            db.execute(DECISIONS)
            row = db.execute("SELECT * FROM settings").fetchone()
            if not row or row["mode"] != self.mode:
                raise ValueError("Wrong AI database mode")
            self.scope = row["scope"]
            if not re.fullmatch("[0-9a-f]{32}", self.scope):
                raise ValueError("Invalid authorization scope")
            self.settings = _settings(json.loads(row["config"]), DEFAULT)
            # Rescan since the owner enabled this scope, including recovered pending WAVs.
            self.cursor = row["since"]
            for pending in db.execute("""SELECT DISTINCT day FROM jobs WHERE kind='speech'
                                        AND state='running' AND attempts>=?""", (MAX_ATTEMPTS,)):
                self._mark_changed(pending["day"])
            db.execute("""UPDATE jobs SET token='', state=CASE WHEN attempts>=?
                        THEN 'failed' ELSE 'pending' END WHERE state='running'""", (MAX_ATTEMPTS,))
        self._resources()

    def _upgrade(self, db):
        db.execute("ALTER TABLE settings ADD COLUMN scope TEXT NOT NULL DEFAULT ''")
        db.execute("ALTER TABLE jobs ADD COLUMN reason TEXT NOT NULL DEFAULT ''")
        db.execute("ALTER TABLE jobs ADD COLUMN scope TEXT NOT NULL DEFAULT ''")
        db.execute("ALTER TABLE jobs ADD COLUMN request_id TEXT NOT NULL DEFAULT ''")
        row = db.execute("SELECT * FROM settings WHERE singleton=1").fetchone()
        if not row or row["mode"] != self.mode:
            raise ValueError("Wrong AI database mode")
        values = json.loads(row["config"])
        values.pop("channels", None)
        values.pop("talkgroups", None)
        db.execute("UPDATE jobs SET reason='legacy' WHERE kind='speech' AND state='skipped'")
        db.execute("UPDATE jobs SET reason='removed' WHERE kind='speech' AND state='removed'")
        if values.get("mode") == "selected":
            # A bare name or number cannot prove the intended system.
            values.update(mode="off", selections=[], paused=True, summary=False, review_required=True)
            db.execute("""UPDATE jobs SET state='skipped',reason='revoked',token=''
                        WHERE kind='speech' AND state IN ('pending','running')""")
        scope = secrets.token_hex(16)
        # Existing, explicitly admitted speech jobs survive. Never start an
        # automatic historical scan on upgrade, or reuse an unscoped report.
        db.execute("UPDATE settings SET config=?,since=?,scope=?",
                   (json.dumps(_settings(values, DEFAULT)), self.archive.tail(), scope))
        db.execute("DELETE FROM jobs WHERE kind='summary'")
        db.execute("PRAGMA user_version=2")

    def start(self):
        self.thread = threading.Thread(target=self._loop, name="derived", daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join()
        with self.lock:
            try:
                # An orderly stop is not a failed attempt. Only a crash or a
                # worker fault may count toward the automatic retry limit.
                with self.db:
                    self._suspend()
            finally:
                # Remove private working copies even if the database failed.
                try:
                    self.fs.cleanup()
                finally:
                    self.db.close()

    def _loop(self):
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception:
                # Never disclose worker input or fail the ingestion service.
                self.error = "AI storage or exchange fault. Check permissions and capacity."
                self.stop.wait(3)
            self.stop.wait(1)

    def _active(self):
        return self.db.execute("SELECT * FROM jobs WHERE state='running'").fetchone()

    def _database_bytes(self):
        # A concurrent scheduler can commit and remove its journal during this scan.
        for path in self.root.glob("daily.sqlite3*"):
            try:
                yield path.stat().st_size
            except FileNotFoundError:
                pass

    def _resources(self):
        active = self._active()
        self.working = self.fs.cleanup(active["token"] if active else "")
        self.reports = sum(self._database_bytes())
        self.used = (self.working + self.reports
                     + sum(p.stat().st_size for p in self.root.glob("jobs.sqlite3*")))
        storage = self.root.stat().st_dev
        # Reserve the entire transfer up front. Counting a staged WAV a second
        # time would cause an endless pause / redispatch loop near a threshold.
        next_transfer = 0 if active else TRANSFER_MARGIN
        def reserve(path):
            return (self.archive.reserve + (32 << 20)
                    if path.stat().st_dev == storage else DB_MARGIN)
        self.limited = (self.used + DB_MARGIN + next_transfer > self.budget
                        or any(shutil.disk_usage(p).free < reserve(p) + next_transfer
                               for p in {self.root, self.fs.inbox, self.fs.results}))
        self.models = {}
        self.hashes = {}
        try:
            ready = contract.parse_ready(read(self.fs.results / "ready.json"), self.mode)
            if -5 <= time.time() - ready["time"] <= 60:
                self.models = ready["models"]
                self.hashes = ready["hashes"]
        except (ValueError, OSError, RecursionError):
            pass

    def _count(self):
        return self.db.execute(
            "SELECT count(*) FROM jobs WHERE state IN ('pending','running')").fetchone()[0]

    def status(self):
        with self.lock:
            row = self.db.execute("""SELECT coalesce(max(rss),0),coalesce(sum(elapsed),0),
              coalesce(sum(CASE WHEN kind='speech' THEN elapsed END),0),
              coalesce(sum(seconds),0),count(*) FILTER (WHERE state='running'),
              count(*) FILTER (WHERE state='failed') FROM jobs""").fetchone()
            backlog = self._count()
            error = self.error
            if self.halted:
                error = HALTED
            elif self.limited:
                error = "AI paused to protect recording capacity"
            elif backlog >= MAX_QUEUE:
                error = "AI queue full. Wait for jobs to finish."
            elif time.monotonic() < self.source_fault_until:
                error = "Recording unavailable for verification. Retrying without deleting edits."
            elif not self.models and not error:
                error = "Worker unavailable. Start it with verified local models."
            elif self.settings["mode"] != "off" and self.settings["model"] not in self.models:
                error = "Selected speech model unavailable. Verify weights or choose another model."
            elif self.settings["summary"] and "qwen" not in self.models:
                error = "Summary model unavailable. Prepare and verify its weights."
            return dict(settings=self.settings, models=self.models, backlog=backlog,
                        running=row[4], failed=row[5], limited=self.limited, error=error,
                        halted=bool(self.halted), budget=self.budget, used=self.used, working=self.working, reports=self.reports,
                        model_bytes=sum(self.models.values()), rss=row[0], elapsed=row[1],
                        seconds_per_minute=60 * row[2] / row[3] if row[3] else 0)

    def _decided(self, name):
        """Record a new owner decision, inside the caller's transaction."""
        self.db.execute("""INSERT INTO decisions VALUES (?,?)
                ON CONFLICT(name) DO UPDATE SET token=excluded.token""",
                        (name, secrets.token_hex(16)))

    def decide(self, name):
        with self.lock, self.db:
            self._decided(name)

    def decision(self, name):
        with self.lock:
            row = self.db.execute("SELECT token FROM decisions WHERE name=?", (name,)).fetchone()
            return row["token"] if row else ""

    def halt(self):
        """Stop dispatch and imports in memory when a stop cannot be stored."""
        self.halted = secrets.token_hex(16)
        try:
            self.fs.cleanup()
        except OSError:
            pass  # retried on every pass while halted

    def configure(self, changes):
        with self.lock:
            try:
                return self._configure(changes)
            except (OSError, sqlite3.Error):
                if any(key in changes and changes[key] == value and self.settings[key] != value
                       for key, value in (("mode", "off"), ("paused", True), ("summary", False))):
                    self.halt()
                raise

    def _configure(self, changes):
        if not isinstance(changes, dict) or "review_required" in changes:
            raise ValueError("Invalid settings")
        if self.settings["review_required"] and changes.get("mode") in ("demand", "selected", "all"):
            changes = changes | {"review_required": False}
        values = _settings(changes, self.settings)
        scope = any(values[k] != self.settings[k] for k in ("mode", "selections"))
        rotate = scope or values["summary"] != self.settings["summary"]
        authorization = secrets.token_hex(16) if rotate else self.scope
        revoked = []
        with self.db as db:
            if scope:
                # Turning off must not depend on the archive. Turning on
                # again always starts from a new boundary.
                cursor = self.cursor if values["mode"] == "off" else self.archive.tail()
                db.execute("UPDATE settings SET since=?", (cursor,))
                # No work selected under an old authorization crosses the new boundary.
                db.execute("""UPDATE jobs SET state='skipped',reason='revoked',token=''
                              WHERE kind='speech' AND state IN ('pending','running')""")
            if rotate:
                # Pending deliveries from an older scope cannot delete a
                # future request. Intentional suppression has its own ledger.
                db.execute("DELETE FROM report_changes")
                db.execute("UPDATE settings SET scope=?", (authorization,))
                revoked = [row["day"] for row in db.execute(
                    "SELECT DISTINCT day FROM jobs WHERE kind='summary'")]
                db.execute("DELETE FROM jobs WHERE kind='summary'")
                for day in revoked:
                    self._mark_changed(day, removed=True)
            if values["paused"]:
                self._suspend()
            db.execute("UPDATE settings SET config=?", (json.dumps(values),))
            if values != self.settings:
                self._decided("settings")
        if values != self.settings:
            self.settings_epoch += 1
            self.previews.clear()
        self.scope = authorization
        self.settings = values
        if changes.keys() & {"mode", "paused"}:
            self.halted = ""
        if scope:
            self.cursor = cursor
            self.rescan_at = None
        for day in revoked:
            self._announce(day)
        try:
            self._resources()
        except OSError:
            # Already saved. The next pass repeats this cleanup.
            self.error = "AI storage or exchange fault. Check permissions and capacity."
        return self.status()

    def _suspend(self):
        self.db.execute("""UPDATE jobs SET state='pending', attempts=attempts-1,
                        token='' WHERE state='running'""")

    def _admit(self):
        pages = self.db.execute("PRAGMA page_count").fetchone()[0]
        if pages * self.page + self.reports + DB_MARGIN + TRANSFER_MARGIN > self.budget:
            self.limited = True
        if self.limited or self._count() >= MAX_QUEUE:
            raise CapacityLimit("AI queue or disk limit reached")

    def _speech(self, key):
        return self.db.execute(
            "SELECT * FROM jobs WHERE source=? AND kind='speech'", (key,)).fetchone()

    def _signature(self, clip, *, legacy=False):
        # Recording tolerates a loosened folder. Admitting its audio for
        # processing does not, and must fail before any job is changed.
        self.archive.ensure_private()
        info = self.archive.wav_stat(clip["id"])
        check_file(info, MAX_WAV)
        # Btrfs, LVM and similar volumes can get a new device number on every
        # mount. That says nothing about the file, so it must not revoke work.
        # Jobs from earlier releases included it. Keep accepting that form.
        device = (info.st_dev,) if legacy else ()
        return _digest(self.mode, clip["id"], clip["start"], clip["duration"],
                       info.st_size, info.st_mtime_ns, info.st_ctime_ns, *device, info.st_ino)

    def _enqueue(self, clip, *, manual=False, retry=False, expected=None):
        key = clip["id"]
        if clip["source"] != self.mode or not _permitted(clip, self.settings):
            raise ValueError("Outside transcription selection")
        old = self._speech(key)
        if retry:
            if not manual or not old or old["state"] != "failed":
                return False
        elif old and (not manual or old["state"] not in ("skipped", "removed")):
            return False
        signature = self._signature(clip)
        if expected is not None and signature != expected:
            return False
        self._admit()
        model = self.settings["model"]
        # Include a new incarnation even if reprocessing produces identical
        # spans, bytes and edit counts. The stored revision survives restarts.
        revision = _digest(signature, model, contract.ENGINE_VERSION, secrets.token_hex(16))
        if old:
            self.db.execute("DELETE FROM jobs WHERE id=?", (old["id"],))
        self.db.execute("""INSERT INTO jobs(kind,source,day,revision,model,state,payload,sha256)
            VALUES ('speech',?,?,?,?,'pending',?,?)""",
            (key, _day(clip), revision, model, signature + ":" + _binding(clip),
             self.hashes.get(model, "")))
        return True

    def _scan(self):
        cursor = self.cursor
        if self.settings["mode"] not in ("all", "selected"):
            return cursor
        batch = self.archive.after(cursor)
        # Finish the forward pass before revisiting any missed sources. Rewinding
        # every minute inside a long catch-up scan could starve later recordings.
        if not batch and self.rescan_at is not None and time.monotonic() >= self.rescan_at:
            cursor = self.db.execute("SELECT since FROM settings").fetchone()[0]
            self.rescan_at = None
            batch = self.archive.after(cursor)
        for clip in batch:
            if _permitted(clip, self.settings, automatic=True):
                try:
                    self._enqueue(clip)
                except CapacityLimit:
                    break
                except (KeyError, OSError):
                    if not self._confirmed_missing(clip["id"]):
                        self._source_fault()
                        if self.rescan_at is None:
                            self.rescan_at = time.monotonic() + 60
                except ValueError:
                    pass  # unsupported WAV
            cursor = clip["rowid"]
        return cursor

    def _backfill_source(self, clip):
        if not _permitted(clip, self.settings):
            return None
        row = self._speech(clip["id"])
        if row and not (row["state"] == "skipped" and row["reason"] == "revoked"):
            return None
        return (self._signature(clip), row["revision"] if row else "", _binding(clip))

    def _approval_context(self, session, start, end):
        model = self.settings["model"]
        return _digest(session, self.mode, start, end, self.scope, self.settings_epoch,
                       model, self.hashes.get(model), contract.ENGINE_VERSION)

    def backfill(self, start, end, confirm=False, *, session, approval=None, authorized=None):
        """Bounded, ephemeral approvals never include WAVs, credentials or transcripts."""
        if (not 0 <= start < end < 10**11 or type(confirm) is not bool or not session
                or confirm != bool(approval)):
            raise ValueError("Invalid backfill request")
        with self.lock:
            if self.settings["mode"] == "off":
                raise ValueError("Transcription is off")
            self._resources()
            context = self._approval_context(session, start, end)
            now = time.monotonic()
            self.previews = {k: v for k, v in self.previews.items() if v["expires"] > now}
            if confirm:
                record = self.previews.get(approval)
                if (not record or record["context"] != context or self.settings["paused"]
                        or self.settings["model"] not in self.hashes
                        or (authorized and not authorized())):
                    raise Conflict
                if record.get("result") is not None:
                    return record["result"] | {"replayed": True}
                if record.get("busy"):
                    raise Conflict
                record["busy"] = True
        if confirm:
            return self._confirm(record, session, start, end, authorized)

        sources = {}
        estimate = 0
        more = False
        for batch in self.archive.batches(start, end):
            for clip in batch:
                with self.lock:
                    if self._approval_context(session, start, end) != context:
                        raise Conflict
                    try:
                        version = self._backfill_source(clip)
                    except (KeyError, ValueError, OSError):
                        continue
                if version is None:
                    continue
                if len(sources) == PREVIEW_SIZE:
                    more = True
                    break
                sources[clip["id"]] = version
                estimate += round(clip["duration"] * 16000) + 44 + MAX_JSON
            if more:
                break
        with self.lock:
            if self._approval_context(session, start, end) != context or (authorized and not authorized()):
                raise Conflict
            token = secrets.token_hex(32)
            if len(self.previews) >= PREVIEW_LIMIT:
                del self.previews[next(iter(self.previews))]
            info = dict(count=len(sources), queued=0, estimate=estimate, more=more)
            self.previews[token] = dict(context=context, sources=sources, info=info,
                                        expires=time.monotonic() + PREVIEW_SECONDS)
            return info | {"approval": token}

    def _confirm(self, record, session, start, end, authorized):
        queued = 0
        def check():
            if (self.settings["paused"] or time.monotonic() >= record["expires"]
                    or self._approval_context(session, start, end) != record["context"]
                    or (authorized and not authorized())):
                raise Conflict

        # Never rescan the date range on confirmation. Release the jobs lock
        # between entries. Expiry or logout during I/O rolls back that entry.
        for key, expected in record["sources"].items():
            try:
                with self.lock, self.db:
                    check()
                    clip = self.archive.get(key)
                    if not start <= clip["start"] < end or self._backfill_source(clip) != expected:
                        continue
                    admitted = self._enqueue(clip, manual=True, expected=expected[0])
                    check()
                queued += int(admitted)
            except Conflict:
                if not queued:
                    raise
                break
            except CapacityLimit:
                break
            except sqlite3.Error:
                # That entry rolled back. Report what was admitted, or release
                # the approval so the owner can retry before it expires.
                if not queued:
                    with self.lock:
                        record["busy"] = False
                    raise
                break
            except (KeyError, OSError, ValueError):
                continue
        with self.lock:
            record["result"] = record["info"] | {"queued": queued}
            return record["result"]

    def _mark_changed(self, day, removed=False):
        """Write in the *same* transaction as the change. Revocations take priority."""
        self.db.execute("""INSERT INTO report_changes VALUES (?,?)
                        ON CONFLICT(day) DO UPDATE SET removed=max(removed,excluded.removed)""",
                        (day, int(removed)))

    def report_pending(self, day):
        with self.lock:
            return bool(self.db.execute(
                "SELECT 1 FROM report_changes WHERE day=?", (day,)).fetchone())

    def _deliver(self, day):
        # The Jobs lock serializes writers. No jobs transaction may be open
        # during a callback. A crash before acknowledgment safely repeats it.
        row = self.db.execute("SELECT removed FROM report_changes WHERE day=?", (day,)).fetchone()
        if not row:
            return
        if row["removed"] and self.on_remove:
            self.on_remove(day)
        if self.on_change:
            self.on_change(day)
        with self.db:
            self.db.execute("DELETE FROM report_changes WHERE day=?", (day,))

    def _changed(self, day):
        # Revoke transfers even if the separate report database is unavailable.
        self._resources()
        self._deliver(day)

    def _announce(self, day):
        """An owner's change is already durable. A delayed refresh is not a refusal.

        The change marker stays in the database until the report accepts it,
        including after a restart. Until then no report is shown as current.
        """
        try:
            self._changed(day)
        except (OSError, sqlite3.Error, ValueError):
            self.error = REFRESH_DELAYED

    def _replay_changes(self):
        rows = self.db.execute("SELECT day FROM report_changes ORDER BY rowid LIMIT 16").fetchall()
        for row in rows:
            try:
                self._deliver(row["day"])
            except (OSError, sqlite3.Error, ValueError):
                # Leave the marker in place and keep the recorder and queue usable.
                self.error = REFRESH_DELAYED
                break

    def _purge_summaries(self, day):
        self.db.execute("DELETE FROM jobs WHERE kind='summary' AND day=?", (day,))

    def suppressed(self, day):
        with self.lock:
            return bool(self.db.execute(
                "SELECT 1 FROM suppressed_days WHERE day=?", (day,)).fetchone())

    def allow_summaries(self, day):
        with self.lock:
            # An old removal must not replay over an explicit new owner request.
            self._deliver(day)
            with self.db:
                self.db.execute("DELETE FROM suppressed_days WHERE day=?", (day,))
                self._decided("day:" + day)

    def _suppress(self, day):
        self.db.execute("INSERT OR IGNORE INTO suppressed_days VALUES (?)", (day,))
        self._decided("day:" + day)
        self._purge_summaries(day)
        self._mark_changed(day, removed=True)

    def discard_summaries(self, day):
        with self.lock:
            with self.db:
                self._suppress(day)
            self._announce(day)

    def _remove(self, key, day):
        self.db.execute("DELETE FROM edits WHERE source=?", (key,))
        self.db.execute("DELETE FROM jobs WHERE kind='speech' AND source=?", (key,))
        # Keep only a suppression marker. Automatic scans and range backfills skip it.
        self.db.execute("""INSERT INTO jobs(kind,source,day,revision,model,state,payload,reason)
                        VALUES ('speech',?,?,?,'','removed','','removed')""",
                        (key, day, secrets.token_hex(32)))
        self._suppress(day)

    def action(self, key: str, action: str, *, revision: str, state: str):
        """Compare the displayed state and incarnation before any mutation."""
        with self.lock:
            row = self._speech(key)
            clip = self.archive.get(key)
            # Use only durable job state for this check. An owner who saw the
            # transcript can still remove it during a temporary WAV outage.
            current = self._stored_view(key, row, compact=True)
            if revision != current["revision"] or state != current["state"]:
                raise Conflict
            day = _day(clip)
            with self.db as db:
                if action in ("queue", "retry"):
                    if not _permitted(clip, self.settings):
                        raise ValueError("Outside transcription selection")
                    if state != ("failed" if action == "retry" else "skipped"):
                        raise Conflict
                    self._resources()
                    if not self._enqueue(clip, manual=True, retry=action == "retry"):
                        raise Conflict
                elif action == "remove":
                    if row and row["state"] == "removed":
                        raise Conflict
                    self._remove(key, day)
                elif action == "cancel":
                    if not row or (state not in ("pending", "failed") and row["reason"] != "revoked"):
                        raise Conflict
                    db.execute("UPDATE jobs SET state='skipped',reason='cancelled',token='' WHERE id=?",
                               (row["id"],))
                else:
                    raise ValueError("Unknown transcription action")
                self._mark_changed(day)
            self._announce(day)
            # Requested, cancelled and removed jobs hold no text to verify.
            return self._stored_view(key, self._speech(key), compact=False)

    def _source_fault(self):
        self.source_fault_until = time.monotonic() + 65

    def _confirmed_missing(self, key):
        try:
            return self.archive.confirmed_missing(key)
        except OSError:
            return False

    def _valid_source(self, row, *, selected=False):
        """Never make a positive or negative decision from a substituted tree."""
        try:
            self.archive.ensure_private()
            clip = self._verify_source(row, selected)
            self.archive.ensure_private()
            return clip
        except (OSError, sqlite3.Error):
            self._source_fault()
            raise SourceUnavailable from None

    def _verify_source(self, row, selected):
        key = row["source"]
        try:
            clip = self.archive.get(key)
        except KeyError:
            return None  # metadata no longer published
        except (OSError, sqlite3.Error):
            raise SourceUnavailable from None
        if (clip["source"] != self.mode or _day(clip) != row["day"]
                or (selected and not _permitted(clip, self.settings))
                or set(clip["flags"]) & {"encrypted", "excluded", "unauthorized"}):
            return None
        try:
            # Legacy jobs have only a filesystem signature. New jobs also
            # pin the archive evidence independently of any byte-level restore.
            signature, separator, evidence = row["payload"].partition(":")
            if separator and evidence != _binding(clip):
                return None
            if self._signature(clip) == signature or self._signature(clip, legacy=True) == signature:
                return clip
            # A stopped restore changes inode and timestamps. Verify actual
            # content before using any derived text. Never trust metadata alone
            # for a transferred job whose signature has changed.
            if row["audio_hash"]:
                wav = read(self.archive.path(key, pinned=True), MAX_WAV)
                if hashlib.sha256(wav).hexdigest() == row["audio_hash"]:
                    return clip
            return None
        except (KeyError, ValueError, OSError):
            # Archive.path deliberately masks I/O errors as KeyError for HTTP.
            # Permissions, short reads and unsafe file types do not prove deletion.
            if self._confirmed_missing(key):
                return None
            self._source_fault()
            raise SourceUnavailable from None

    def _view(self, key, *, compact=False, selected=False):
        row = self._speech(key)
        if (row and row["state"] not in ("skipped", "removed")
                and not self._valid_source(row, selected=selected)):
            # A hidden job must never look actionable as a new request.
            return self._skipped(key, row)
        return self._stored_view(key, row, compact=compact)

    def _skipped(self, key, row):
        reason = row["reason"] if row else ""
        version = _digest(self.mode, key, "skipped", reason, row["state"] if row else "absent",
                          row["revision"] if row else "")
        return dict(state="skipped", segments=[], original=[], edits=[], revision=version, model="",
                    reason=reason, removed=bool(row and row["state"] == "removed"))

    def _stored_view(self, key, row, *, compact):
        """Internal only. Public reads must first verify the archive via _view."""
        if not row or row["state"] in ("skipped", "removed"):
            return self._skipped(key, row)
        edits = [dict(edit) for edit in self.db.execute("""SELECT version,segment,text,edited
                    FROM edits WHERE source=? ORDER BY version""", (key,))]
        segments = json.loads(row["output"])
        for edit in edits:
            segments[edit["segment"]]["text"] = edit["text"]
        state = "pending" if row["state"] == "running" else row["state"]
        view = dict(state=state, model=row["model"], segments=segments,
                    sha256=row["sha256"], removed=False,
                    revision=_digest(row["revision"], row["sha256"], state, segments, len(edits)))
        if not compact:
            view.update(original=json.loads(row["output"]), edits=edits)
        return view

    def transcript(self, key):
        with self.lock:
            self.archive.get(key)
            return self._view(key)

    def transcripts(self, ids):
        """Daily never receives source text outside the current processing scope."""
        with self.lock:
            return {key: self._view(key, compact=True, selected=True) for key in ids}

    def matching(self, phrase, ids):
        if not isinstance(phrase, str) or not 1 <= len(phrase.strip()) <= 256:
            raise ValueError("Use a search phrase up to 256 characters")
        normalized = " ".join(phrase.casefold().split())
        with self.lock:
            return {key for key in ids if normalized in " ".join(
                " ".join(s["text"] for s in self._view(key, compact=True)["segments"]).casefold().split())}

    def correct(self, key: str, index: int, text: str, revision: str):
        if not contract.text(text, 2048):
            raise ValueError("Enter up to 2048 UTF-8 bytes without controls")
        with self.lock:
            current = self.transcript(key)
            if not revision or revision != current["revision"]:
                raise Conflict
            if (type(index) is not int or not 0 <= index < len(current["segments"])
                    or current["state"] != "usable"):
                raise ValueError("No editable segment")
            day = _day(self.archive.get(key))
            self._resources()
            if self.limited or len(current["edits"]) >= 256:
                raise ValueError("Correction capacity reached")
            with self.db as db:
                db.execute("INSERT INTO edits VALUES (?,?,?,?,?)",
                           (key, len(current["edits"])+1, index, text.strip(), time.time()))
                # A batch retains its exact source IDs after success, without the prompt.
                matches = db.execute("""SELECT id,payload FROM jobs
                        WHERE kind='summary' AND day=? AND instr(payload,?)>0""", (day, key))
                ids = [(row["id"],) for row in matches
                       if any(k == key for k, _ in json.loads(row["payload"])["refs"])]
                db.executemany("DELETE FROM jobs WHERE id=?", ids)
                self._mark_changed(day)
            self._announce(day)
            return self._view(key)

    def begin_report(self, day):
        """Retire any outstanding transfers before Daily installs a new request."""
        with self.lock:
            self._deliver(day)
            with self.db:
                self.db.execute("""DELETE FROM jobs WHERE kind='summary' AND day=?
                                AND (state!='usable' OR scope!=?)""", (day, self.scope))
            self._resources()

    def _requested(self, day, request_id, scope):
        return (scope == self.scope and self.settings["summary"] and not self.suppressed(day)
                and self.report_current and self.report_current(day, request_id, scope))

    def _refs_ok(self, day, refs, texts):
        from .daily import safe_excerpt
        if not 1 <= len(refs) <= 16 or len(refs) != len(texts):
            return False
        checked = {}
        for (key, revision), text in zip(refs, texts):
            if key not in checked:
                row = self._speech(key)
                if not row or row["day"] != day or row["state"] != "usable":
                    return False
                checked[key] = (self._view(key, compact=True, selected=True),
                                self.archive.get(key)["duration"])
            view, duration = checked[key]
            if view["state"] != "usable" or view["revision"] != revision:
                return False
            if not safe_excerpt(text) or not any(
                    text == span["text"] and 0 <= span["start"] < span["end"] <= duration
                    for span in view["segments"]):
                return False
        return True

    def summary(self, day, revision, texts, retry=False, refs=(), *, request_id, scope):
        """Each batch references exact transcript revisions from the same Chicago date."""
        if (date.fromisoformat(day).isoformat() != day or not isinstance(texts, list)
                or not 1 <= len(texts) <= 16 or not all(contract.text(t, 256) for t in texts)):
            raise ValueError("Invalid daily batch")
        failed = dict(state="failed", output=[])
        with self.lock, self.db as db:
            if (not self._requested(day, request_id, scope)
                    or not self._refs_ok(day, refs, texts)):
                return failed
            if "qwen" not in self.hashes:
                return dict(state="pending", output=[])
            rev = _digest(day, scope, revision, texts, refs, "qwen", contract.ENGINE_VERSION,
                          self.hashes.get("qwen"))
            row = db.execute("SELECT * FROM jobs WHERE kind='summary' AND source=? AND revision=?",
                             (day, rev)).fetchone()
            if row:
                if row["scope"] != scope:
                    return failed
                if row["state"] == "usable":
                    return dict(state="usable", output=json.loads(row["output"]))
                if row["request_id"] != request_id:
                    return failed
                if row["state"] == "failed":
                    if not retry:
                        return failed
                    self._admit()
                    db.execute("UPDATE jobs SET state='pending',attempts=0 WHERE id=?", (row["id"],))
            else:
                self._admit()
                db.execute("""INSERT INTO jobs(kind,source,day,revision,model,state,payload,sha256,request_id,scope)
                            VALUES ('summary',?,?,?,'qwen','pending',?,?,?,?)""",
                           (day, day, rev, json.dumps(dict(texts=texts, refs=refs)),
                            self.hashes.get("qwen", ""), request_id, scope))
        return dict(state="pending", output=[])

    def _reject(self, row):
        final = row["attempts"] >= MAX_ATTEMPTS
        state = "failed" if final else "pending"
        with self.db as db:
            db.execute("UPDATE jobs SET state=?,token='' WHERE id=?", (state, row["id"]))
            if final and row["kind"] == "speech":
                self._mark_changed(row["day"])
        if final and row["kind"] == "speech":
            self._changed(row["day"])

    def _revoke_source(self, row):
        try:
            self.archive.ensure_private()
        except OSError:
            raise SourceUnavailable from None
        with self.db:
            if not row["audio_hash"] and row["state"] in ("pending", "running", "failed", "skipped"):
                # No bytes have been transferred. A restored unstaged job has
                # no digest to authenticate it. Require a new manual request,
                # without suppressing other verified speech on the same day.
                self.db.execute("UPDATE jobs SET state='skipped',reason='unverified',token='' WHERE id=?", (row["id"],))
                self._mark_changed(row["day"])
            else:
                self._remove(row["source"], row["day"])
        self._changed(row["day"])

    def _source(self, row):
        if row["kind"] == "speech":
            clip = self._valid_source(row, selected=True)
            if clip:
                return clip["duration"]
            self._revoke_source(row)
        else:
            payload = json.loads(row["payload"])
            if (self._requested(row["day"], row["request_id"], row["scope"])
                    and self._refs_ok(row["day"], payload["refs"], payload["texts"])):
                return payload["texts"]
            with self.db:
                self.db.execute("DELETE FROM jobs WHERE id=?", (row["id"],))
        return None

    def _manifest(self, row, data):
        return dict(source=row["source"], mode=self.mode, kind=row["kind"], token=row["token"],
                    model=row["model"], sha256=row["sha256"], data=data,
                    revision=_digest(row["revision"], contract.ENGINE_VERSION, row["sha256"]))

    def _backoff(self, row):
        # A one-off error can recover on the next tick. Persistent failures
        # cost no worker attempts or sleeps. Bound memory even during churn.
        key = row["revision"]
        failures, _ = self.source_retries.pop(key, (0, 0))
        if len(self.source_retries) >= MAX_QUEUE:
            del self.source_retries[next(iter(self.source_retries))]
        delay = min(60, 2**failures) if failures else 0
        self.source_retries[key] = min(failures + 1, 6), time.monotonic() + delay
        self.dispatch_after = row["id"]

    def _dispatch(self):
        if not self.models:
            return
        now = time.monotonic()
        candidates = self.db.execute("""SELECT id, revision FROM jobs WHERE state='pending'
              AND model IN (?,?,?) ORDER BY id<=?,id""",
              tuple(self.models) + ("",) * (3-len(self.models)) + (self.dispatch_after,))
        key = next((k for k, rev in candidates if self.source_retries.get(rev, (0, 0))[1] <= now), None)
        candidates.close()
        if key is None:
            return
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone()
        # Rotate past an unreadable source on the next cycle. Preserve
        # oldest-first order in normal operation, including worker retries.
        self.dispatch_after = 0
        try:
            data = self._source(row)
        except SourceUnavailable:
            self._backoff(row)
            raise
        if data is None:
            return
        digest = self.hashes[row["model"]]
        if row["sha256"] and row["sha256"] != digest:
            with self.db:
                self.db.execute("UPDATE jobs SET state='failed' WHERE id=?", (row["id"],))
                if row["kind"] == "speech":
                    self._mark_changed(row["day"])
            if row["kind"] == "speech":
                self._changed(row["day"])
            return
        token = secrets.token_hex(16)
        with self.db as db:
            db.execute("""UPDATE jobs SET state='running',token=?,sha256=?,attempts=attempts+1
                         WHERE id=?""", (token, digest, row["id"]))
        active = self._active()
        job = self._manifest(active, data)
        try:
            contract.parse_job(json.dumps(job).encode())
            wav = None
            if active["kind"] == "speech":
                try:
                    wav = read(self.archive.path(active["source"], pinned=True), MAX_WAV)
                except (KeyError, OSError, ValueError):
                    raise SourceUnavailable from None
                if len(wav) != round(data * 16000) + 44 or not self._valid_source(active, selected=True):
                    raise ValueError("Audio changed")
                with self.db:
                    self.db.execute("UPDATE jobs SET audio_hash=? WHERE id=?",
                                    (hashlib.sha256(wav).hexdigest(), active["id"]))
            self.fs.stage(job, wav)
            self.deadline = time.monotonic() + TIMEOUT
        except SourceUnavailable:
            raise
        except (ValueError, KeyError, OSError):
            self._reject(active)
            self.fs.cleanup()

    def _receive(self, row):
        raw_path = self.fs.results / (row["token"] + ".json")
        if time.monotonic() >= self.deadline:
            self._reject(row)
            return
        if not os.path.lexists(raw_path):
            return
        data = self._source(row)
        if data is None:
            return
        try:
            if row["sha256"] != self.hashes.get(row["model"]):
                raise ValueError("Worker changed")
            result = contract.parse_result(read(raw_path), self._manifest(row, data))
        except (OSError, ValueError, RecursionError, TypeError):
            self._reject(row)
            return
        if result["status"] == "error":
            self._reject(row)
            return
        self.source_retries.pop(row["revision"], None)
        state = {"ok":"usable", "silent":"silent", "unintelligible":"unclear"}[result["status"]]
        with self.db as db:
            payload = row["payload"]
            if row["kind"] == "summary":
                payload = json.dumps(dict(refs=json.loads(payload)["refs"]))
            db.execute("""UPDATE jobs SET state=?,token='',output=?,rss=?,elapsed=?,seconds=?,
                          payload=? WHERE id=?""",
                       (state, json.dumps(result["data"], ensure_ascii=False), result["rss"],
                        result["elapsed"], data if row["kind"] == "speech" else 0, payload, row["id"]))
            if row["kind"] == "speech":
                self._mark_changed(row["day"])
        if row["kind"] == "speech":
            self._changed(row["day"])

    def _reconcile(self):
        """Bound each sweep so a large archive cannot monopolize the queue."""
        if time.monotonic() < self.next_sweep:
            return
        rows = self.db.execute("""SELECT * FROM jobs WHERE id>? AND kind='speech'
                 AND state!='removed' AND (state!='skipped' OR audio_hash!='') ORDER BY id LIMIT 16""", (self.sweep,)).fetchall()
        for row in rows:
            try:
                valid = self._valid_source(row)
            except SourceUnavailable:
                self._source_fault()
                if row["state"] == "running":
                    raise
                continue
            if not valid:
                self._revoke_source(row)
        self.sweep = rows[-1]["id"] if rows else 0
        if not rows:
            self.next_sweep = time.monotonic() + 60

    def tick(self):
        with self.lock:
            self.error = ""
            self._resources()
            self._replay_changes()
            try:
                self._reconcile()
                self._advance()
            except SourceUnavailable:
                self._source_fault()
                active = self._active()
                if active:
                    self._backoff(active)
                    with self.db:
                        self._suspend()
                self.fs.cleanup()

    def _advance(self):
        active = self._active()
        if self.halted:
            # Storage may still refuse writes. Withdraw the files regardless.
            self.fs.cleanup()
            return
        if self.limited or self.settings["paused"]:
            if active:
                with self.db:
                    self._suspend()
                self.fs.cleanup()
            return
        if active:
            self._receive(active)
            if not self._active():
                self._resources()
                if self.limited:
                    return
        with self.db:
            cursor = self._scan()
        # Advance only after the whole transaction is durable.
        self.cursor = cursor
        if (not self.limited and not self._active()
                and _scheduled(self.settings, datetime.now(CHICAGO).hour)):
            self._dispatch()

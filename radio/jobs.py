"""Trusted side of the optional local worker. Nothing here runs on the capture thread."""
import hashlib
import json
import os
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
DEFAULT = dict(mode="off", channels=[], talkgroups=[], model="tiny.en",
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
CREATE TABLE IF NOT EXISTS edits(
    source TEXT, version INTEGER, segment INTEGER, text TEXT, edited REAL,
    PRIMARY KEY(source, version)
);
PRAGMA user_version=1;
"""


def _digest(*items) -> str:
    return hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()


def _day(clip):
    return datetime.fromtimestamp(clip["start"], CHICAGO).date().isoformat()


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
    for key in ("channels", "talkgroups"):
        values = merged[key]
        if (not isinstance(values, list) or len(values) > 64
                or any(not isinstance(v, str) or not 0 < len(v) <= 64
                       or not v.isprintable() or v != v.strip() for v in values)):
            raise ValueError("Use up to 64 exact labels or IDs")
    if merged["mode"] == "selected" and not (merged["channels"] or merged["talkgroups"]):
        raise ValueError("Select a channel or talkgroup")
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
        return (clip["name"] in settings["channels"]
                or clip["talkgroup"] in settings["talkgroups"])
    return settings["mode"] == "all" or (settings["mode"] == "demand" and not automatic)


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
        if self.db.execute("PRAGMA user_version").fetchone()[0] not in (0, 1):
            raise ValueError("Unsupported AI database")
        self.db.executescript(SCHEMA)
        page = self.page = self.db.execute("PRAGMA page_size").fetchone()[0]
        self.db.execute(f"PRAGMA max_page_count={self.budget // page}")
        with self.db as db:
            db.execute("INSERT OR IGNORE INTO settings VALUES (1,?,?,?)",
                       (self.mode, json.dumps(DEFAULT), self.archive.tail()))
            row = db.execute("SELECT * FROM settings").fetchone()
            if row["mode"] != self.mode:
                raise ValueError("Wrong AI database mode")
            self.settings = _settings(json.loads(row["config"]), DEFAULT)
            # Rescan since the owner enabled this scope, including recovered pending WAVs.
            self.cursor = row["since"]
            db.execute("""UPDATE jobs SET token='', state=CASE WHEN attempts>=?
                        THEN 'failed' ELSE 'pending' END WHERE state='running'""", (MAX_ATTEMPTS,))
        self._resources()

    def start(self):
        self.thread = threading.Thread(target=self._loop, name="derived", daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join()
        with self.lock:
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
            if self.limited:
                error = "AI paused to protect recording capacity"
            elif backlog >= MAX_QUEUE:
                error = "AI queue full. Wait for jobs to finish."
            elif not self.models and not error:
                error = "Worker unavailable. Start it with verified local models."
            elif self.settings["mode"] != "off" and self.settings["model"] not in self.models:
                error = "Selected speech model unavailable. Verify weights or choose another model."
            elif self.settings["summary"] and "qwen" not in self.models:
                error = "Summary model unavailable. Prepare and verify its weights."
            return dict(settings=self.settings, models=self.models, backlog=backlog,
                        running=row[4], failed=row[5], limited=self.limited, error=error,
                        budget=self.budget, used=self.used, working=self.working, reports=self.reports,
                        model_bytes=sum(self.models.values()), rss=row[0], elapsed=row[1],
                        seconds_per_minute=60 * row[2] / row[3] if row[3] else 0)

    def configure(self, changes):
        with self.lock:
            values = _settings(changes, self.settings)
            scope = any(values[k] != self.settings[k] for k in ("mode","channels","talkgroups"))
            revoked = []
            with self.db as db:
                if scope:
                    cursor = self.archive.tail()
                    db.execute("UPDATE settings SET since=?", (cursor,))
                    # No work selected under an old authorization crosses the new boundary.
                    db.execute("""UPDATE jobs SET state='skipped', token=''
                                  WHERE kind='speech' AND state IN ('pending','running')""")
                if scope or not values["summary"]:
                    revoked = [row["day"] for row in db.execute(
                        "SELECT DISTINCT day FROM jobs WHERE kind='summary'")]
                    db.execute("DELETE FROM jobs WHERE kind='summary'")
                if values["paused"]:
                    self._suspend()
                db.execute("UPDATE settings SET config=?", (json.dumps(values),))
            self.settings = values
            if scope:
                self.cursor = cursor
            self._resources()
            if self.on_remove:
                for day in revoked:
                    self.on_remove(day)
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

    def _signature(self, clip):
        info = self.archive.path(clip["id"]).lstat()
        check_file(info, MAX_WAV)
        return _digest(self.mode, clip["id"], clip["start"], clip["duration"],
                       info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_dev, info.st_ino)

    def _enqueue(self, clip, *, manual=False, retry=False):
        key = clip["id"]
        if clip["source"] != self.mode or not _permitted(clip, self.settings):
            raise ValueError("Outside transcription selection")
        old = self._speech(key)
        if old and not (manual and (old["state"] in ("skipped", "removed")
                                    or (retry and old["state"] == "failed"))):
            return False
        signature = self._signature(clip)
        self._admit()
        model = self.settings["model"]
        revision = _digest(signature, model, contract.ENGINE_VERSION)
        if old:
            self.db.execute("DELETE FROM jobs WHERE id=?", (old["id"],))
        self.db.execute("""INSERT INTO jobs(kind,source,day,revision,model,state,payload,sha256)
            VALUES ('speech',?,?,?,?,'pending',?,?)""",
            (key, _day(clip), revision, model, signature, self.hashes.get(model, "")))
        return True

    def _scan(self):
        cursor = self.cursor
        if self.settings["mode"] not in ("all", "selected"):
            return cursor
        for clip in self.archive.after(self.cursor):
            if _permitted(clip, self.settings, automatic=True):
                try:
                    self._enqueue(clip)
                except CapacityLimit:
                    break
                except (KeyError, ValueError, OSError):
                    pass  # an unavailable or unsupported WAV must not starve later calls
            cursor = clip["rowid"]
        return cursor

    def backfill(self, start, end, confirm=False):
        if not 0 <= start < end < 10**11 or type(confirm) is not bool:
            raise ValueError("Invalid backfill range")
        with self.lock:
            if self.settings["mode"] == "off":
                raise ValueError("Transcription is off")
            scope = self.settings
            self._resources()
        count = queued = estimate = 0
        for batch in self.archive.batches(start, end):
            with self.lock, self.db:
                if scope != self.settings:
                    raise ValueError("Settings changed during backfill")
                for clip in batch:
                    if not _permitted(clip, scope) or self._speech(clip["id"]):
                        continue
                    try:
                        self._signature(clip)
                    except (KeyError, ValueError, OSError):
                        continue
                    count += 1
                    estimate += int(clip["duration"] * 16000) + 44 + MAX_JSON
                    if confirm and not self.limited and self._count() < MAX_QUEUE:
                        try:
                            queued += int(self._enqueue(clip))
                        except CapacityLimit:
                            pass  # report the actual partial count
        return dict(count=count, queued=queued, estimate=estimate)

    def _changed(self, day, removed=False):
        # Clear revoked transfers immediately after commit, before invoking
        # optional reporting hooks or permitting another dispatch.
        self._resources()
        if removed and self.on_remove:
            self.on_remove(day)
        if self.on_change:
            self.on_change(day)

    def _purge_summaries(self, day):
        self.db.execute("DELETE FROM jobs WHERE kind='summary' AND day=?", (day,))

    def suppressed(self, day):
        with self.lock:
            return bool(self.db.execute(
                "SELECT 1 FROM suppressed_days WHERE day=?", (day,)).fetchone())

    def allow_summaries(self, day):
        with self.lock, self.db:
            self.db.execute("DELETE FROM suppressed_days WHERE day=?", (day,))

    def _suppress(self, day):
        self.db.execute("INSERT OR IGNORE INTO suppressed_days VALUES (?)", (day,))
        self._purge_summaries(day)

    def discard_summaries(self, day):
        with self.lock:
            with self.db:
                self._suppress(day)
            self._resources()

    def _remove(self, key, day):
        self.db.execute("DELETE FROM edits WHERE source=?", (key,))
        self.db.execute("DELETE FROM jobs WHERE kind='speech' AND source=?", (key,))
        # Keep only a suppression marker. Automatic scans and range backfills skip it.
        self.db.execute("""INSERT INTO jobs(kind,source,day,revision,model,state,payload)
                        VALUES ('speech',?,?,'','','removed','')""", (key, day))
        self._suppress(day)

    def action(self, key: str, action: str):
        with self.lock:
            row = self._speech(key)
            clip = self.archive.get(key)
            day = _day(clip)
            with self.db as db:
                if action in ("queue", "retry"):
                    self._resources()
                    self._enqueue(clip, manual=True, retry=action=="retry")
                elif action == "remove":
                    self._remove(key, day)
                elif action == "cancel":
                    if row and row["state"] in ("pending", "running", "failed"):
                        db.execute("UPDATE jobs SET state='skipped',token='' WHERE id=?", (row["id"],))
                else:
                    raise ValueError("Unknown transcription action")
            self._changed(day, action == "remove")
            return self.transcript(key)

    def _valid_source(self, row, *, selected=False):
        try:
            clip = self.archive.get(row["source"])
            if (clip["source"] != self.mode or _day(clip) != row["day"]
                    or (selected and not _permitted(clip, self.settings))
                    or set(clip["flags"]) & {"encrypted", "excluded", "unauthorized"}):
                return None
            if self._signature(clip) == row["payload"]:
                return clip
            # A stopped restore can change inode and timestamps. Recheck the actual
            # staged content in that case before using any existing transcript.
            if row["audio_hash"]:
                wav = read(self.archive.path(row["source"]), MAX_WAV)
                if hashlib.sha256(wav).hexdigest() == row["audio_hash"]:
                    return clip
        except (KeyError, ValueError, OSError):
            pass
        return None

    def _view(self, key, *, compact=False, selected=False):
        row = self._speech(key)
        missing = dict(state="skipped", segments=[], original=[], edits=[], revision="", model="",
                       removed=bool(row and row["state"] == "removed"))
        if not row or missing["removed"] or not self._valid_source(row, selected=selected):
            return missing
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

    def correct(self, key: str, index: int, text: str):
        if not contract.text(text, 2048):
            raise ValueError("Enter up to 2048 UTF-8 bytes without controls")
        with self.lock:
            current = self.transcript(key)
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
            self._changed(day)
            return self._view(key)

    def _refs_ok(self, day, refs, texts):
        if not 1 <= len(refs) <= 16 or len(refs) != len(texts):
            return False
        checked = {}
        for (key, revision), text in zip(refs, texts):
            if key not in checked:
                row = self._speech(key)
                if not row or row["day"] != day or row["state"] != "usable":
                    return False
                checked[key] = self._view(key, compact=True, selected=True)
            view = checked[key]
            if view["state"] != "usable" or view["revision"] != revision:
                return False
            if not any(text in span["text"] for span in view["segments"]):
                return False
        return True

    def summary(self, day, revision, texts, retry=False, refs=()):
        """Each batch references exact transcript revisions from the same Chicago date."""
        if (date.fromisoformat(day).isoformat() != day or not isinstance(texts, list)
                or not 1 <= len(texts) <= 16 or not all(contract.text(t, 256) for t in texts)):
            raise ValueError("Invalid daily batch")
        failed = dict(state="failed", output=[])
        with self.lock, self.db as db:
            if (not self.settings["summary"] or self.suppressed(day)
                    or not self._refs_ok(day, refs, texts)):
                return failed
            if "qwen" not in self.hashes:
                return dict(state="pending", output=[])
            rev = _digest(day, revision, texts, refs, "qwen", contract.ENGINE_VERSION,
                          self.hashes.get("qwen"))
            row = db.execute("SELECT * FROM jobs WHERE kind='summary' AND source=? AND revision=?",
                             (day, rev)).fetchone()
            if row:
                if row["state"] == "usable":
                    return dict(state="usable", output=json.loads(row["output"]))
                if row["state"] == "failed":
                    if not retry:
                        return failed
                    self._admit()
                    db.execute("UPDATE jobs SET state='pending',attempts=0 WHERE id=?", (row["id"],))
            else:
                self._admit()
                db.execute("""INSERT INTO jobs(kind,source,day,revision,model,state,payload,sha256)
                            VALUES ('summary',?,?,?,'qwen','pending',?,?)""",
                           (day, day, rev, json.dumps(dict(texts=texts, refs=refs)),
                            self.hashes.get("qwen", "")))
        return dict(state="pending", output=[])

    def _reject(self, row):
        final = row["attempts"] >= MAX_ATTEMPTS
        state = "failed" if final else "pending"
        with self.db as db:
            db.execute("UPDATE jobs SET state=?,token='' WHERE id=?", (state, row["id"]))
        if final and row["kind"] == "speech":
            self._changed(row["day"])

    def _source(self, row):
        if row["kind"] == "speech":
            clip = self._valid_source(row)
            if clip:
                return clip["duration"]
            with self.db:
                self._remove(row["source"], row["day"])
            self._changed(row["day"], True)
        else:
            payload = json.loads(row["payload"])
            if self._refs_ok(row["day"], payload["refs"], payload["texts"]):
                return payload["texts"]
            with self.db:
                self.db.execute("DELETE FROM jobs WHERE id=?", (row["id"],))
        return None

    def _manifest(self, row, data):
        return dict(source=row["source"], mode=self.mode, kind=row["kind"], token=row["token"],
                    model=row["model"], sha256=row["sha256"], data=data,
                    revision=_digest(row["revision"], contract.ENGINE_VERSION, row["sha256"]))

    def _dispatch(self):
        if not self.models:
            return
        row = self.db.execute("""SELECT * FROM jobs WHERE state='pending'
              AND model IN (?,?,?) ORDER BY id LIMIT 1""",
              tuple(self.models) + ("",) * (3-len(self.models))).fetchone()
        if not row:
            return
        data = self._source(row)
        if data is None:
            return
        digest = self.hashes[row["model"]]
        if row["sha256"] and row["sha256"] != digest:
            with self.db:
                self.db.execute("UPDATE jobs SET state='failed' WHERE id=?", (row["id"],))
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
                wav = read(self.archive.path(active["source"]), MAX_WAV)
                if len(wav) != round(data * 16000) + 44 or not self._valid_source(active):
                    raise ValueError("Audio changed")
                with self.db:
                    self.db.execute("UPDATE jobs SET audio_hash=? WHERE id=?",
                                    (hashlib.sha256(wav).hexdigest(), active["id"]))
            self.fs.stage(job, wav)
            self.deadline = time.monotonic() + TIMEOUT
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
            self._changed(row["day"])

    def _reconcile(self):
        """Bound each sweep so a large archive cannot monopolize the queue."""
        if time.monotonic() < self.next_sweep:
            return
        rows = self.db.execute("""SELECT * FROM jobs WHERE id>? AND kind='speech'
                 AND state!='removed' ORDER BY id LIMIT 16""", (self.sweep,)).fetchall()
        for row in rows:
            if not self._valid_source(row):
                with self.db:
                    self._remove(row["source"], row["day"])
                self._changed(row["day"], True)
        self.sweep = rows[-1]["id"] if rows else 0
        if not rows:
            self.next_sweep = time.monotonic() + 60

    def tick(self):
        with self.lock:
            self._resources()
            self._reconcile()
            active = self._active()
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
            self.error = ""

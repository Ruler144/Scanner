"""Day membership, factual statistics and an optional extractive evidence ledger.

No text supplied by the model ever enters the ledger. Store only references and
read the current, validated source spans again when displaying a selection.
"""
import hashlib
import json
import re
import sqlite3
import threading
import time
from collections import Counter
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .health import private_db

CENTRAL = ZoneInfo("America/Chicago")
CATEGORIES = ("usable", "silent", "unclear", "pending", "failed", "skipped")
# Allow short, whole radio phrases only. No free-form names, numbers, locations
# or links. Over-omission is preferable to an unsafe or ungrounded paraphrase.
WORDS = frozenset("""
a the at on in for is are and of to from we have be can will please copy copied
affirmative negative acknowledged received understood roger repeat again stand by
standby check radio status clear available unavailable service out back returning
dispatch unit units crew crews engine truck patrol rescue fire responding respond
request requests requested requesting assistance assist additional backup support
traffic road blocked closed open hazard reported report water smoke alarm signal
en route arriving arrived scene staging call complete delayed message testing test
loud good ready go ahead proceed hold return station channel command operations
""".split())
CHANNEL_FIELDS = ("kind", "system", "name", "talkgroup", "hz", "department", "modulation")


def chicago(now=None):
    return datetime.fromtimestamp(time.time() if now is None else now, CENTRAL)


def boundaries(day: str):
    day = date.fromisoformat(day)
    if not 1970 <= day.year <= 2200:
        raise ValueError("Date out of range")
    midnight = datetime.combine(day, datetime.min.time(), CENTRAL)
    return midnight.timestamp(), (midnight + timedelta(days=1)).timestamp()


def _bucket(call):
    if call["talkgroup"]:
        return ("trunked", call["system"], call["talkgroup"])
    return tuple(call[k] for k in CHANNEL_FIELDS)


def safe_excerpt(text):
    if not re.fullmatch(r"[A-Za-z ,.!?-]{2,144}", text):
        return False
    words = re.findall("[a-z]+", text.lower())
    return 1 <= len(words) <= 20 and set(words) <= WORDS


def pieces(text):
    """Split on code point boundaries, including long unbroken input."""
    part, size = "", 0
    for char in text:
        n = len(char.encode())
        if size + n > 256:
            if part.strip():
                yield part
            part, size = "", 0
        part += char
        size += n
    if part.strip():
        yield part


def _eligible(call):
    return not {"encrypted", "excluded", "unauthorized"}.intersection(call["flags"])


class Daily:
    """Persistent opt-in runs. Only the scheduler thread submits inference work."""

    def __init__(self, root, archive, health):
        self.path = root / "daily.sqlite3"
        self.archive = archive
        self.health = health
        self.jobs = None
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.thread = None
        self.fault = False
        self.render_lock = threading.Semaphore(2)

    def enable(self, jobs):
        tail = self.archive.tail()
        with private_db(self.path) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS schedule (
                  id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER, clock TEXT, last TEXT);
                INSERT OR IGNORE INTO schedule VALUES (1,0,'00:15','');
                CREATE TABLE IF NOT EXISTS reports (
                  day TEXT PRIMARY KEY, generation INTEGER DEFAULT 1, state TEXT,
                  due REAL DEFAULT 0, retry INTEGER DEFAULT 0, version INTEGER DEFAULT 0,
                  selected TEXT DEFAULT '[]', seen INTEGER DEFAULT 0, sent INTEGER DEFAULT 0,
                  batches INTEGER DEFAULT 0, failed INTEGER DEFAULT 0, completed REAL);
                CREATE TABLE IF NOT EXISTS progress (
                  id INTEGER PRIMARY KEY CHECK(id=1), through INTEGER, armed TEXT);
                PRAGMA user_version=1;
            """)
            db.execute("INSERT OR IGNORE INTO progress VALUES(1, ?, '')", (tail,))
        self.jobs = jobs

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True, name="daily")
        self.thread.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        if self.thread and self.thread.is_alive():
            self.thread.join()

    def changed(self, day):
        # Called by the jobs database only after a durable change. Never wait
        # for Jobs while holding this database's transaction.
        with private_db(self.path) as db:
            db.execute("""UPDATE reports SET state='pending',generation=generation+1,
                          due=? WHERE day=?""", (time.time()+1, day))
        self.wake.set()

    def remove(self, day):
        with private_db(self.path) as db:
            db.execute("DELETE FROM reports WHERE day=?", (day,))

    def clear(self):
        with private_db(self.path) as db:
            db.execute("DELETE FROM reports")
            db.execute("UPDATE schedule SET enabled=0")

    def schedule(self, enabled=None, clock="00:15"):
        with private_db(self.path) as db:
            if enabled is not None:
                if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock):
                    raise ValueError("Invalid Chicago clock")
                if enabled:
                    db.execute("""UPDATE progress SET armed=?
                                  WHERE (SELECT enabled FROM schedule)=0""",
                               (chicago().date().isoformat(),))
                db.execute("UPDATE schedule SET enabled=?,clock=?", (enabled, clock))
                self.wake.set()
            row = db.execute("SELECT * FROM schedule").fetchone()
            return dict(enabled=bool(row["enabled"]), clock=row["clock"], last=row["last"])

    @staticmethod
    def _request(db, day, retry):
        db.execute("""INSERT INTO reports(day,state,retry) VALUES(?,'pending',?)
                    ON CONFLICT(day) DO UPDATE SET state='pending', generation=generation+1,
                    due=0, retry=excluded.retry""", (day, retry))

    def generate(self, day):
        boundaries(day)
        if day > chicago().date().isoformat():
            raise ValueError("Cannot generate for future date")
        self.jobs.allow_summaries(day)
        with private_db(self.path) as db:
            self._request(db, day, True)
        self.wake.set()

    def _run(self):
        while not self.stop.is_set():
            self.wake.clear()
            try:
                self.tick()
                self.fault = False
            except Exception:
                # No exception details, transcripts or prompts in runtime logs.
                self.fault = True
            self.wake.wait(5)

    def _reconcile(self):
        # An older start time can be finalized on a later day or after restart.
        # Catch up incrementally without calling Jobs or Archive inside a write.
        with private_db(self.path) as db:
            progress = db.execute("SELECT * FROM progress").fetchone()
        arrivals = self.archive.after(progress["through"], 500)
        if arrivals:
            days = {chicago(c["start"]).date().isoformat() for c in arrivals}
            with private_db(self.path) as db:
                db.executemany("""UPDATE reports SET state='pending',generation=generation+1,
                                due=0 WHERE day=? AND state='complete'""", [(day,) for day in days])
                db.execute("UPDATE progress SET through=?", (arrivals[-1]["rowid"],))
        return progress["armed"]

    def tick(self, now=None):
        status = self.jobs.status()
        settings = status["settings"]
        if not settings["summary"] or settings["mode"] == "off" or status["limited"]:
            return
        local = chicago(now)
        armed = self._reconcile()
        schedule = self.schedule()
        due_today = local.strftime("%H:%M") >= schedule["clock"]
        target = (local.date() - timedelta(days=1 if due_today else 2)).isoformat()
        # Do not backfill an earlier day before the first scheduled run.
        previously_due = armed and armed < local.date().isoformat()
        if (schedule["enabled"] and (due_today or schedule["last"] or previously_due)
                and target > schedule["last"]):
            suppressed = self.jobs.suppressed(target)
            with private_db(self.path) as db:
                changed = db.execute("""UPDATE schedule SET last=?
                    WHERE enabled=1 AND clock=? AND last<?""", (target, schedule["clock"], target))
                if changed.rowcount and not suppressed:
                    self._request(db, target, False)
        with private_db(self.path) as db:
            row = db.execute("""SELECT * FROM reports WHERE state='pending' AND due<=?
                              ORDER BY due,day LIMIT 1""", (time.time(),)).fetchone()
        if not row or settings["paused"] or "qwen" not in status["models"]:
            return
        if self.jobs.suppressed(row["day"]):
            self.remove(row["day"])
            return
        self._build(row)

    def _source(self, day):
        for batch in self.archive.batches(*boundaries(day)):
            transcripts = self.jobs.transcripts([call["id"] for call in batch]) if self.jobs else {}
            for call in batch:
                tr = transcripts.get(call["id"], {}) if _eligible(call) else {}
                yield call, tr

    def _build(self, row):
        day = row["day"]
        seen = batches = failed = 0
        selected, sent, batch = [], set(), []
        pending = False

        def submit():
            nonlocal batches, failed, pending
            if not batch:
                return
            digest = hashlib.sha256(json.dumps([self.archive.source, day, batch],
                                                separators=(",", ":")).encode()).hexdigest()
            batches += 1
            try:
                result = self.jobs.summary(day, digest, [b[3] for b in batch],
                                           retry=bool(row["retry"]),
                                           refs=[(b[0], b[1]) for b in batch])
            except ValueError:
                # Admission can be temporarily limited by disk or queue size.
                pending = True
                batch.clear()
                return
            if result["state"] == "failed":
                failed += 1
            elif result["state"] == "usable":
                indices = result["output"]
                if (not isinstance(indices, list)
                        or any(type(i) is not int or not 0 <= i < len(batch) for i in indices)
                        or len(indices) != len(set(indices))):
                    failed += 1
                else:
                    sent.update(b[0] for b in batch)
                    for i in sorted(indices):
                        key, rev, index, _, allowed = batch[i]
                        if allowed:
                            selected.append((key, rev, index))
            else:
                pending = True
            batch.clear()

        hour = None
        for call, tr in self._source(day):
            if self.stop.is_set():
                return
            seen += 1
            if tr.get("state") != "usable":
                continue
            # Hour boundaries keep a late call in one hour from invalidating
            # every subsequent hour. Payload hashes reuse identical results.
            if call["start"] // 3600 != hour:
                submit()
                hour = call["start"] // 3600
            for index, span in enumerate(tr["segments"]):
                text = span["text"]
                for part in pieces(text):
                    batch.append((call["id"], tr["revision"], index, part, safe_excerpt(text)))
                    if len(batch) == 16:
                        submit()
        submit()
        state = "pending" if pending else "failed" if failed else "complete"
        # A correction, removal or replacement request races safely with a run.
        # Retain the prior successful selection during refresh and failed retries.
        complete = state == "complete"
        publish = complete or (state == "failed" and not row["version"])
        if self.jobs.status()["limited"]:
            return
        with private_db(self.path) as db:
            db.execute("""UPDATE reports SET state=?,due=?,retry=0,seen=?,sent=?,batches=?,failed=?,
                      selected=CASE WHEN ? THEN ? ELSE selected END,
                      completed=CASE WHEN ? THEN ? ELSE completed END,version=version+?
                      WHERE day=? AND generation=?""",
                       (state, time.time()+10, seen, len(sent), batches, failed,
                        publish, json.dumps(selected), complete, time.time(), int(complete),
                        day, row["generation"]))

    def _report(self, day):
        if self.jobs and self.jobs.status()["settings"]["summary"] and not self.jobs.suppressed(day):
            with private_db(self.path) as db:
                row = db.execute("SELECT * FROM reports WHERE day=?", (day,)).fetchone()
                if row:
                    return dict(row)
        return None

    def view(self, day, filters=None, offset=0):
        # Bound work across tabs. This path never touches the capture thread.
        if not self.render_lock.acquire(blocking=False):
            raise BlockingIOError
        try:
            return self._view(day, filters or {}, offset)
        except (sqlite3.Error, OSError, ValueError, KeyError, TypeError):
            if not self.jobs:
                raise
            # A broken sidecar must never suppress or partially count the archive.
            fallback = Daily(self.path.parent, self.archive, self.health)
            result = fallback.view(day, filters, offset)
            result["fault"] = True
            return result
        finally:
            self.render_lock.release()

    def _view(self, day, filters, offset):
        start, end = boundaries(day)
        row = self._report(day)
        selected = set(tuple(ref) for ref in json.loads(row["selected"])) if row else set()
        categories = dict.fromkeys(CATEGORIES, 0)
        hours = Counter()
        groups = {}
        count = total = samples = bookmarks = crossing = flagged = n_items = 0
        items = []
        stale = False
        for call, tr in self._source(day):
            total += 1
            if any(call[k] != v for k, v in filters.items()):
                continue
            count += 1
            state = tr.get("state", "skipped")
            if state == "unintelligible":
                state = "unclear"
            categories[state if state in categories else "pending"] += 1
            samples += round(call["duration"] * 8000)
            bookmarks += call["bookmarked"]
            crossing += call["start"] + call["duration"] > end
            flagged += "packet_gap" in call["flags"]
            hours[int(call["start"] // 3600) * 3600] += 1
            group = groups.setdefault(_bucket(call), {
                **{key: call[key] for key in CHANNEL_FIELDS}, "count": 0, "samples": 0})
            group["count"] += 1
            group["samples"] += round(call["duration"] * 8000)
            if not selected or state != "usable":
                continue
            for i, span in enumerate(tr["segments"]):
                ref = (call["id"], tr["revision"], i)
                if ref not in selected:
                    continue
                selected.remove(ref)
                if not (0 <= span["start"] < span["end"] <= call["duration"]
                        and safe_excerpt(span["text"])):
                    continue
                if offset <= n_items < offset + 50:
                    items.append(dict(call=call, text=span["text"],
                                      offset=span["start"], end=span["end"]))
                n_items += 1
        if row:
            stale = bool((selected and not filters) or row["version"] and
                         (total != row["seen"] or row["state"] != "complete"))
            latest = self._report(day)
            if not latest or latest["generation"] != row["generation"]:
                items, n_items, stale = [], 0, True
            if total != row["seen"] and row["state"] == "complete":
                self.changed(day)
        summary = {k: row[k] for k in ("state","sent","batches","failed","completed","version")} if row else {
            "state": "idle", "sent": 0, "failed": 0, "batches": 0, "version": 0}
        return dict(day=day, start=start, end=end, today=day == chicago().date().isoformat(),
                    count=count, total=total, seconds=samples/8000, bookmarked=bookmarks,
                    crossing=crossing, flagged=flagged, categories=categories,
                    hours=sorted(hours.items()), channels=sorted(groups.values(), key=lambda g: -g["count"]),
                    health=self.health.coverage(start, end), summary=summary, stale=stale,
                    items=items, item_count=n_items, fault=self.fault)

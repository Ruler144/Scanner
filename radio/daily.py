"""Day membership, factual statistics and an optional extractive evidence ledger.

No text supplied by the model ever enters the ledger. Store only references and
read the current, validated source spans again when displaying a selection.
"""
import hashlib
import json
import re
import secrets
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


def half(*seen):
    """One 128-bit half of a displayed revision."""
    return hashlib.sha256(json.dumps(seen, sort_keys=True).encode()).hexdigest()[:32]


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


def _eligible(call):
    return not {"encrypted", "excluded", "unauthorized"}.intersection(call["flags"])


def _safe_span(call, span):
    return (0 <= span["start"] < span["end"] <= call["duration"]
            and safe_excerpt(span["text"]))


def _due(local, clock):
    # A first occurrence in the repeated hour is already due during the second
    # hour, even if its wall clock appears earlier. A skipped time is due at 03:00.
    if local.strftime("%H:%M") >= clock:
        return True
    hour, minute = map(int, clock.split(":"))
    first = local.replace(hour=hour, minute=minute, second=0, microsecond=0, fold=0)
    return local.fold and local.timestamp() >= first.timestamp()


def _next_trigger(local, clock):
    return (local.date() + timedelta(days=int(_due(local, clock)))).isoformat()


def _migrate(db, tail, scope):
    """One atomic transition, including fresh installations and the v1 cursor."""
    db.execute("BEGIN IMMEDIATE")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == 0:
        db.execute("""CREATE TABLE IF NOT EXISTS schedule (
            id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER, clock TEXT, last TEXT)""")
        db.execute("INSERT OR IGNORE INTO schedule VALUES (1,0,'00:15','')")
        db.execute("""CREATE TABLE IF NOT EXISTS reports (
            day TEXT PRIMARY KEY, generation INTEGER DEFAULT 1, state TEXT,
            due REAL DEFAULT 0, retry INTEGER DEFAULT 0, version INTEGER DEFAULT 0,
            selected TEXT DEFAULT '[]', seen INTEGER DEFAULT 0, sent INTEGER DEFAULT 0,
            batches INTEGER DEFAULT 0, failed INTEGER DEFAULT 0, completed REAL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS progress (
            id INTEGER PRIMARY KEY CHECK(id=1), through INTEGER, armed TEXT)""")
    if version < 2:
        # A v1 process could stop after creating the schema but before
        # inserting the singleton progress row.
        db.execute("INSERT OR IGNORE INTO progress VALUES(1, ?, '')", (tail,))
        # No old request can prove its authorization revision. Preserve those
        # rows with a non-matching scope until they are explicitly replaced.
        for column in ("request_id", "scope", "snapshot"):
            db.execute(f"ALTER TABLE reports ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        for column in ("sources", "partial", "ranked", "omitted", "abstentions"):
            db.execute(f"ALTER TABLE reports ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0")
        db.execute("ALTER TABLE progress ADD COLUMN scope TEXT NOT NULL DEFAULT ''")
        db.execute("UPDATE progress SET scope=?", (scope,))
        db.execute("CREATE INDEX pending_reports ON reports(scope,state,due,day)")
        db.execute("PRAGMA user_version=2")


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
        with jobs.lock:
            with private_db(self.path) as db:
                _migrate(db, tail, jobs.scope)
                if not jobs.settings["summary"]:
                    # Complete interrupted disablement before allowing re-enable.
                    db.execute("DELETE FROM reports")
                    db.execute("UPDATE schedule SET enabled=0")
            self.jobs = jobs
            jobs.report_current = self.current

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True, name="daily")
        self.thread.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        if self.thread and self.thread.is_alive():
            self.thread.join()

    def current(self, day, request_id, scope):
        """Check the durable identity before submission, dispatch and import."""
        with self.jobs.lock:
            if (not request_id or self.jobs.scope != scope or not self.jobs.settings["summary"]
                    or self.jobs.suppressed(day)):
                return False
            with private_db(self.path) as db:
                return bool(db.execute("""SELECT 1 FROM reports WHERE day=? AND request_id=?
                        AND scope=? AND state='pending'""", (day, request_id, scope)).fetchone())

    def changed(self, day, *, request_id=None):
        # Coalesce changes by the first deadline. The generation records arrivals
        # during a pass without continuously pushing its deadline into the future.
        with self.jobs.lock, private_db(self.path) as db:
            due = time.time() + 1
            db.execute("""UPDATE reports SET state='pending', generation=generation+1,
                          due=CASE WHEN state='pending' THEN min(due,?) ELSE ? END
                          WHERE day=? AND scope=? AND (? IS NULL OR request_id=?)""",
                       (due, due, day, self.jobs.scope, request_id, request_id))
        self.wake.set()

    def remove(self, day):
        with self.jobs.lock, private_db(self.path) as db:
            db.execute("DELETE FROM reports WHERE day=?", (day,))

    def clear(self):
        with self.jobs.lock, private_db(self.path) as db:
            db.execute("DELETE FROM reports")
            db.execute("UPDATE schedule SET enabled=0")

    def schedule(self, enabled=None, clock="00:15"):
        with self.jobs.lock, private_db(self.path) as db:
            if enabled is not None:
                if enabled and not self.jobs.settings["summary"]:
                    raise ValueError("Enable summaries first")
                if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock):
                    raise ValueError("Invalid Chicago clock")
                old = db.execute("SELECT * FROM schedule").fetchone()
                progress = db.execute("SELECT * FROM progress").fetchone()
                if (bool(old["enabled"]), old["clock"]) != (enabled, clock):
                    # Recorded first. If this save fails, open forms are merely old.
                    self.jobs.decide("schedule")
                if enabled and (not old["enabled"] or old["clock"] != clock
                                or progress["scope"] != self.jobs.scope):
                    local = chicago()
                    # First enable may run today's trigger. Re-enabling and
                    # changing the hour only arm future local triggers.
                    armed = (_next_trigger(local, clock) if progress["armed"] or old["last"]
                             else local.date().isoformat())
                    db.execute("UPDATE progress SET armed=?,scope=?", (armed, self.jobs.scope))
                db.execute("UPDATE schedule SET enabled=?,clock=?", (enabled, clock))
                self.wake.set()
            row = db.execute("SELECT * FROM schedule").fetchone()
            return dict(enabled=bool(row["enabled"]), clock=row["clock"], last=row["last"])

    def _request(self, db, day, retry):
        # Serialize with authorization changes under jobs.lock. A random token
        # survives process restarts and cannot recycle when a date is removed.
        scope = self.jobs.scope
        db.execute("DELETE FROM reports WHERE day=? AND scope!=?", (day, scope))
        db.execute("""INSERT INTO reports(day,state,retry,request_id,scope)
                      VALUES(?,'pending',?,?,?)
                      ON CONFLICT(day) DO UPDATE SET state='pending',generation=generation+1,
                      due=0,retry=excluded.retry,request_id=excluded.request_id,snapshot=''""",
                   (day, retry, secrets.token_hex(16), scope))

    def generate(self, day):
        boundaries(day)
        if day > chicago().date().isoformat():
            raise ValueError("Cannot generate for future date")
        with self.jobs.lock:
            if not self.jobs.settings["summary"] or self.jobs.settings["mode"] == "off":
                raise ValueError("Enable summaries first")
            self.jobs.begin_report(day)
            with private_db(self.path) as db:
                self._request(db, day, True)
            # Lift an earlier removal last. If the request could not be saved,
            # or Relay stops in between, the day stays blocked and the unused
            # request is discarded on the next pass.
            self.jobs.allow_summaries(day)
        self.wake.set()

    def _run(self):
        while not self.stop.is_set():
            self.wake.clear()
            delay = 5
            try:
                self.tick()
                delay = self._delay()
                self.fault = False
            except Exception:
                # No exception details, transcripts or prompts in runtime logs.
                self.fault = True
            self.wake.wait(delay)

    def _delay(self):
        # Always recheck schedule and late arrivals within five seconds.
        with self.jobs.lock:
            status = self.jobs.status()
            if (not status["settings"]["summary"] or status["settings"]["paused"]
                    or status["limited"] or "qwen" not in status["models"]):
                return 5
            with private_db(self.path) as db:
                due = db.execute("""SELECT min(due) FROM reports
                                    WHERE state='pending' AND scope=?""",
                                 (self.jobs.scope,)).fetchone()[0]
        return 5 if due is None else max(.1, min(5, due-time.time()))

    def _reconcile(self):
        # Catch up in small batches without holding a transaction or the jobs
        # lock across the archive read.
        with private_db(self.path) as db:
            through = db.execute("SELECT through FROM progress").fetchone()[0]
        arrivals = self.archive.after(through, 500)
        if arrivals:
            days = {chicago(c["start"]).date().isoformat() for c in arrivals}
            with self.jobs.lock, private_db(self.path) as db:
                due = time.time()
                db.executemany("""UPDATE reports SET state='pending',generation=generation+1,
                                due=? WHERE day=? AND scope=? AND state='complete'""",
                               [(due, day, self.jobs.scope) for day in days])
                db.execute("UPDATE progress SET through=max(through,?)", (arrivals[-1]["rowid"],))

    def _schedule_due(self, local):
        # Caller owns jobs.lock. A scope change never catches up an old owner's
        # request. Keep the schedule enabled for the next legitimate trigger.
        with private_db(self.path) as db:
            schedule = db.execute("SELECT * FROM schedule").fetchone()
            progress = db.execute("SELECT * FROM progress").fetchone()
            if not schedule["enabled"]:
                return
            if progress["scope"] != self.jobs.scope:
                db.execute("UPDATE progress SET scope=?,armed=?",
                           (self.jobs.scope, _next_trigger(local, schedule["clock"])))
                return
        trigger = local.date() - timedelta(days=0 if _due(local, schedule["clock"]) else 1)
        day = (trigger - timedelta(days=1)).isoformat()
        if trigger.isoformat() < progress["armed"] or day <= schedule["last"]:
            return
        suppressed = self.jobs.suppressed(day)
        if not suppressed:
            self.jobs.begin_report(day)
        with private_db(self.path) as db:
            db.execute("UPDATE schedule SET last=?", (day,))
            if not suppressed:
                self._request(db, day, False)

    def tick(self, now=None):
        status = self.jobs.status()
        if not status["settings"]["summary"] or status["limited"]:
            return
        self._reconcile()
        with self.jobs.lock:
            status = self.jobs.status()
            settings = status["settings"]
            if not settings["summary"] or settings["mode"] == "off" or status["limited"]:
                return
            self._schedule_due(chicago(now))
            if settings["paused"] or "qwen" not in status["models"]:
                return
            with private_db(self.path) as db:
                row = db.execute("""SELECT * FROM reports WHERE state='pending' AND scope=? AND due<=?
                                    ORDER BY due,day LIMIT 1""", (self.jobs.scope, time.time())).fetchone()
            if not row:
                return
            if self.jobs.suppressed(row["day"]):
                self.remove(row["day"])
                return
            if self.jobs.report_pending(row["day"]):
                self._defer(row)
                return
        try:
            self._build(row)
        except OSError:
            self._defer(row)
            raise

    def _defer(self, row):
        with private_db(self.path) as db:
            db.execute("""UPDATE reports SET due=? WHERE day=? AND request_id=? AND scope=?
                       AND generation=? AND state='pending'""",
                       (time.time()+60, row["day"], row["request_id"], row["scope"], row["generation"]))

    def _source(self, day):
        for batch in self.archive.batches(*boundaries(day)):
            transcripts = self.jobs.transcripts([call["id"] for call in batch]) if self.jobs else {}
            for call in batch:
                tr = transcripts.get(call["id"], {}) if _eligible(call) else {}
                yield call, tr

    @staticmethod
    def _choices(indices, size):
        if (not isinstance(indices, list) or len(indices) > 1
                or any(type(i) is not int or not 0 <= i < size for i in indices)):
            raise ValueError("Invalid selection")
        return indices

    def _build(self, row):
        day, request_id, scope = row["day"], row["request_id"], row["scope"]
        # Freeze just the eligible IDs and revisions across asynchronous model
        # polls. No copied speech is stored in the report. The archive iteration
        # itself is bounded by the insertion cursor from the start of each scan.
        frozen = json.loads(row["snapshot"]) if row["snapshot"] else None
        sources, selected, batch = {}, [], []
        ranked, incomplete, processed = set(), set(), set()
        seen = batches = failed = omitted = abstentions = 0
        pending = followup = False

        def submit():
            nonlocal batches, failed, pending, abstentions
            if not batch:
                return
            digest = hashlib.sha256(json.dumps([self.archive.source, day, batch],
                                                separators=(",", ":")).encode()).hexdigest()
            batches += 1
            try:
                result = self.jobs.summary(day, digest, [b[3] for b in batch],
                                           retry=bool(row["retry"]),
                                           refs=[(b[0], b[1]) for b in batch],
                                           request_id=request_id, scope=scope)
            except ValueError:
                # Queue or storage capacity can temporarily prevent admission.
                result = dict(state="pending")
            if result["state"] == "usable":
                try:
                    choices = self._choices(result["output"], len(batch))
                except ValueError:
                    result = dict(state="failed")
                else:
                    ranked.update(b[0] for b in batch)
                    processed.update(b[0] for b in batch)
                    abstentions += int(not choices)
                    selected.extend(batch[i][:3] for i in choices)
            if result["state"] != "usable":
                incomplete.update(b[0] for b in batch)
                if result["state"] == "failed":
                    failed += 1
                else:
                    pending = True
            batch.clear()

        hour = None
        for call, tr in self._source(day):
            if self.stop.is_set():
                return
            seen += 1
            key = call["id"]
            if tr.get("state") != "usable":
                continue
            if frozen is not None and key not in frozen:
                followup = True
                continue
            if frozen is not None and tr["revision"] != frozen[key]:
                # An edit, unlike a new arrival, invalidates this snapshot.
                break
            sources[key] = tr["revision"]
            if call["start"] // 3600 != hour:
                submit()
                hour = call["start"] // 3600
            for index, span in enumerate(tr["segments"]):
                if not _safe_span(call, span):
                    omitted += 1
                    processed.add(key)
                    continue
                batch.append((key, tr["revision"], index, span["text"]))
                if len(batch) == 16:
                    submit()
        if frozen is not None and sources != frozen:
            # A changed or lost source must not be ranked against old text.
            with self.jobs.lock:
                if self.current(day, request_id, scope):
                    self.jobs.begin_report(day)
                    with private_db(self.path) as db:
                        self._request(db, day, False)
            self.wake.set()
            return

        submit()
        state = "pending" if pending else "failed" if failed else "complete"
        complete = state == "complete"
        publish = complete or (state == "failed" and not row["version"])
        references = json.dumps(selected)
        snapshot = json.dumps(sources, separators=(",", ":")) if pending else ""
        sent = len(sources) - len(incomplete)
        partial = len(processed.intersection(incomplete))
        # Changes during a scan request one subsequent pass. An explicit new
        # request, removal or scope change disallows publishing any prior work.
        with self.jobs.lock:
            if (not self.current(day, request_id, scope) or self.jobs.status()["limited"]
                    or self.jobs.report_pending(day)):
                return
            with private_db(self.path) as db:
                latest = db.execute("SELECT generation FROM reports WHERE day=?", (day,)).fetchone()
                if not latest:
                    return
                changed = latest["generation"] != row["generation"]
                dirty = followup or changed
                if dirty and not pending:
                    state = "pending"
                if changed:
                    # A correction may have committed between the last ranking
                    # and this write. Retain progress, but do not publish a new
                    # version until an uninterrupted validation pass succeeds.
                    publish = complete = False
                now = time.time()
                # A changed generation requests an immediate follow-up. During
                # an existing model pass, keep the membership fixed until done.
                due = now + (1 if dirty else 5)
                db.execute("""UPDATE reports SET state=?,due=?,retry=0,seen=?,sent=?,batches=?,failed=?,
                          sources=?,partial=?,ranked=?,omitted=?,abstentions=?,snapshot=?,
                          selected=CASE WHEN ? THEN ? ELSE selected END,
                          completed=CASE WHEN ? THEN ? ELSE completed END,version=version+?
                          WHERE day=? AND request_id=? AND scope=? AND state='pending'""",
                           (state, due, seen, sent, batches, failed, len(sources), partial, len(ranked),
                            omitted, abstentions, snapshot, publish, references, complete, now, int(complete),
                            day, request_id, scope))

    def _report(self, day):
        if not self.jobs:
            return None
        with self.jobs.lock:
            if not self.jobs.status()["settings"]["summary"] or self.jobs.suppressed(day):
                return None
            with private_db(self.path) as db:
                row = db.execute("SELECT * FROM reports WHERE day=? AND scope=?",
                                 (day, self.jobs.scope)).fetchone()
            if row:
                result = dict(row)
                if self.jobs.report_pending(day):
                    result.update(state="pending", selected="[]", generation=None)
                return result
        return None

    def revision(self, day, row=None):
        """Identify the report an owner saw: the last decision, then what was shown."""
        with self.jobs.lock:
            row = row or self._report(day)
            seen = [row["request_id"], row["version"]] if row else []
            return self.decision(day) + half(day, self.jobs.scope, *seen)

    def decision(self, day):
        """The part of the revision that needs only the Jobs database."""
        with self.jobs.lock:
            return half(day, self.jobs.scope, self.jobs.decision("day:" + day))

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
        scope = self.jobs.scope if self.jobs else None
        row = self._report(day)
        selected = set(tuple(ref) for ref in json.loads(row["selected"])) if row else set()
        categories = dict.fromkeys(CATEGORIES, 0)
        full_categories = dict.fromkeys(CATEGORIES, 0)
        hours = Counter()
        groups = {}
        count = total = samples = bookmarks = crossing = flagged = n_items = highlights = 0
        items = []
        stale = False
        for call, tr in self._source(day):
            total += 1
            state = tr.get("state", "skipped")
            if state == "unintelligible":
                state = "unclear"
            if state not in categories:
                state = "pending"
            full_categories[state] += 1
            visible = all(call[k] == v for k, v in filters.items())
            if selected and state == "usable":
                for i, span in enumerate(tr["segments"]):
                    ref = (call["id"], tr["revision"], i)
                    if ref not in selected or not _safe_span(call, span):
                        continue
                    selected.remove(ref)
                    highlights += 1
                    if visible:
                        if offset <= n_items < offset + 50:
                            items.append(dict(call=call, text=span["text"],
                                              offset=span["start"], end=span["end"]))
                        n_items += 1
            if not visible:
                continue
            count += 1
            categories[state] += 1
            samples += round(call["duration"] * 8000)
            bookmarks += call["bookmarked"]
            crossing += call["start"] + call["duration"] > end
            flagged += "packet_gap" in call["flags"]
            hours[int(call["start"] // 3600) * 3600] += 1
            group = groups.setdefault(_bucket(call), {
                **{key: call[key] for key in CHANNEL_FIELDS}, "count": 0, "samples": 0})
            group["count"] += 1
            group["samples"] += round(call["duration"] * 8000)
        if self.jobs and scope != self.jobs.scope:
            # Never combine transcript counts from two authorization scopes.
            raise ValueError("Scope changed during report")
        if row:
            stale = bool(selected or row["version"] and
                         (total != row["seen"] or row["state"] != "complete"))
            latest = self._report(day)
            if not latest or any(latest[k] != row[k] for k in (
                    "request_id", "scope", "generation", "version", "state")):
                items, n_items, highlights, stale = [], 0, 0, True
                row = latest
            elif total != row["seen"] and row["state"] == "complete":
                self.changed(day, request_id=row["request_id"])
        summary = {k: row[k] if row else 0 for k in (
            "sent", "batches", "failed", "completed", "version", "sources", "partial", "ranked",
            "omitted", "abstentions")}
        summary.update(state=row["state"] if row else "idle", highlights=highlights,
                       revision=self.revision(day, row) if self.jobs else "")
        return dict(day=day, start=start, end=end, today=day == chicago().date().isoformat(),
                    count=count, total=total, seconds=samples/8000, bookmarked=bookmarks,
                    crossing=crossing, flagged=flagged, categories=categories, full_categories=full_categories,
                    hours=sorted(hours.items()), channels=sorted(groups.values(), key=lambda g: -g["count"]),
                    health=self.health.coverage(start, end), summary=summary, stale=stale,
                    items=items, item_count=n_items, fault=self.fault)

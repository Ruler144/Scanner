"""Best-effort receiver coverage. No audio, identity or model text enters this file."""
import os
import queue
import sqlite3
import stat
import threading
import time
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def private_db(path: Path, pages=8192):
    """The mode directory is exclusive to Relay. Refuse links and broad permissions."""
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        meta = os.fstat(fd)
        if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid() or
                stat.S_IMODE(meta.st_mode) != 0o600 or meta.st_nlink != 1):
            raise PermissionError("Unsafe auxiliary database")
    finally:
        os.close(fd)
    db = sqlite3.connect(path, timeout=2)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA secure_delete=ON")
        db.execute(f"PRAGMA max_page_count={int(pages)}")
        versions = (0, 1, 2) if path.name == "daily.sqlite3" else (0, 1)
        if db.execute("PRAGMA user_version").fetchone()[0] not in versions:
            raise ValueError("Unsupported auxiliary database")
        with db:
            yield db
    finally:
        db.close()


class Health:
    def __init__(self, root):
        self.path = root / "health.sqlite3"
        self.events = queue.Queue(4096)
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="coverage")
        self.degraded = False
        self._period = None
        self._online = False
        self._last = time.time()

    def event(self, kind, when):
        try:
            self.events.put_nowait((kind, when))
        except queue.Full:
            self.degraded = True

    def _persist(self, now):
        if self._period is not None and (self.events.empty() and 0 <= now - self._last < 15
                                         and not self.stop.is_set()):
            return
        with private_db(self.path) as db:
            if self._period is None:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS periods (
                        start REAL, end REAL, online INTEGER);
                    CREATE TABLE IF NOT EXISTS counts (
                        minute INTEGER PRIMARY KEY, gaps INTEGER, drops INTEGER);
                    PRAGMA user_version=1;
                """)
            if self._period is not None and now < self._last:
                self.degraded = True
                # Preserve earlier evidence. A new period may overlap it,
                # including after a restart. Reconcile at read time.
            # A crash or long scheduling gap leaves an unknown interval.
            if self._period is None or now - self._last > 35 or now < self._last:
                self._last = now
                self._period = db.execute("INSERT INTO periods VALUES(?,?,?)",
                                          (now, now, self._online)).lastrowid
            for _ in range(self.events.maxsize):
                try:
                    kind, when = self.events.get_nowait()
                except queue.Empty:
                    break
                if kind in ("gap", "drop"):
                    db.execute("""INSERT INTO counts VALUES(?,?,?)
                        ON CONFLICT(minute) DO UPDATE SET gaps=gaps+excluded.gaps,
                        drops=drops+excluded.drops""",
                               (int(when // 60) * 60, int(kind == "gap"), int(kind == "drop")))
                elif self._online != (kind == "online"):
                    self._online = not self._online
                    when = max(self._last, min(when, now))
                    db.execute("UPDATE periods SET end=? WHERE rowid=?", (when, self._period))
                    self._period = db.execute("INSERT INTO periods VALUES(?,?,?)",
                                              (when, when, self._online)).lastrowid
                    self._last = when
            db.execute("UPDATE periods SET end=? WHERE rowid=?", (now, self._period))
            self._last = now

    def _run(self):
        while True:
            final = self.stop.is_set()
            try:
                self._persist(time.time())
            except (ValueError, OSError, sqlite3.Error):
                self._period = None
                self.degraded = True
            if final:
                return
            self.stop.wait(1)

    def coverage(self, start, end):
        end = max(start, min(time.time(), end))
        received = offline = gaps = drops = outages = 0
        degraded = self.degraded
        try:
            with private_db(self.path) as db:
                # Sweep clipped endpoints, coalescing ties. Each elapsed span
                # contributes exactly once. Conflicting observations are unknown.
                previous = start
                on = off = 0
                was_offline = False
                for moment, online, disconnected in db.execute("""
                    WITH clipped AS (
                        SELECT max(start, ?) AS a, min(end, ?) AS b, online
                        FROM periods WHERE start<? AND end>? AND end>start
                    ), changes AS (
                        SELECT a AS t, online AS yes, 1-online AS no FROM clipped
                        UNION ALL
                        SELECT b, -online, online-1 FROM clipped
                    )
                    SELECT t, sum(yes), sum(no) FROM changes GROUP BY t ORDER BY t
                """, (start, end, end, start)):
                    length = moment - previous
                    if length > 0:
                        if on + off > 1:
                            degraded = True
                        if on and not off:
                            received += length
                        elif off and not on:
                            offline += length
                            outages += int(not was_offline)
                        was_offline = bool(off and not on)
                    previous = moment
                    on += online
                    off += disconnected
                gaps, drops = db.execute("""SELECT coalesce(sum(gaps),0),coalesce(sum(drops),0)
                          FROM counts WHERE minute>=? AND minute<?""", (start, end)).fetchone()
        except (ValueError, OSError, sqlite3.Error):
            self.degraded = True
        return dict(received=received, offline=offline, outages=outages,
                    unknown=max(0, end-start-received-offline), gaps=gaps,
                    dropped=drops, degraded=degraded or self.degraded)

    def close(self):
        self.stop.set()
        self.thread.join()

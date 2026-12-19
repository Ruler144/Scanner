"""A single local archive. Only finalized rows can be searched or served."""
import fcntl
import json
import math
import os
import re
import secrets
import shutil
import sqlite3
import stat
import struct
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from threading import RLock
from time import time

from .model import Clip


class StorageLimit(OSError):
    """Skip this clip, keep listening and try admission on the next clip."""


# This writer emits only canonical PCM WAV, with no tags or optional chunks.
# Fixed offsets let restart recovery repair an unpublished, short final write.
_HEADER = struct.Struct("<4sI4s4sIHHIIHH4sI")
_RATE = 8000
_MARGIN = 256 * 1024  # working space for SQLite pages and rollback journal


def _header(size: int) -> bytes:
    return _HEADER.pack(
        b"RIFF", size - 8, b"WAVE", b"fmt ", 16, 1, 1,
        _RATE, _RATE * 2, 2, 16, b"data", size - _HEADER.size,
    )


def _private(info: os.stat_result) -> None:
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077 or info.st_nlink != 1):
        raise PermissionError("Archive requires private regular files")


def _private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077):
        raise PermissionError("Archive requires a dedicated private directory")


@contextmanager
def _file(path: Path, flags: int):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        _private(os.fstat(fd))
        yield fd
    finally:
        os.close(fd)


def _write(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if not written:
            raise OSError("Incomplete archive write")
        view = view[written:]


# Both the group listing and drill-down use these exact expressions. IS ?
# comparison in the latter distinguishes NULL and empty text from no filter.
_GROUP = {
    "start": "CAST(start/3600 AS INTEGER)*3600",
    "name": "name",
    "system": "system",
    "kind": "kind",
    "talkgroup": "talkgroup",
    "hz": "CASE WHEN talkgroup='' THEN hz END",
    "department": "CASE WHEN kind='conventional' THEN department ELSE '' END",
    "modulation": "CASE WHEN kind='conventional' THEN modulation ELSE '' END",
}
_HOUR = _GROUP["start"]
_GROUP_ORDER = _HOUR + " DESC, " + ", ".join(list(_GROUP.values())[1:])
_GROUP_COLUMNS = ", ".join(f"{expr} AS {key}" for key, expr in _GROUP.items())
_COLUMNS = """id,source,start,kind,name,system,department,site,talkgroup,
              unit,hz,modulation,flags,bookmarked,(size-44)/16000.0 AS duration"""

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS archive (
    version INTEGER PRIMARY KEY CHECK (version=1), source TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS calls (
    id TEXT PRIMARY KEY, source TEXT NOT NULL, start REAL NOT NULL,
    kind TEXT NOT NULL, name TEXT NOT NULL, system TEXT NOT NULL,
    department TEXT NOT NULL, site TEXT NOT NULL, talkgroup TEXT NOT NULL,
    unit TEXT NOT NULL, hz INTEGER, modulation TEXT NOT NULL,
    flags TEXT NOT NULL, size INTEGER NOT NULL,
    bookmarked INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','ready','damaged'))
);
-- Include pending rows so index page growth is charged at admission.
CREATE INDEX IF NOT EXISTS recent ON calls(start DESC, id DESC);
CREATE INDEX IF NOT EXISTS retention ON calls(start,size) WHERE bookmarked=0;
-- Additive, transactional migration. Never drop the original hourly index.
CREATE INDEX IF NOT EXISTS hourly_v2 ON calls({_GROUP_ORDER});
"""


class Archive:
    """One process per directory. The recorder and authenticated API share this instance."""

    def __init__(self, root: Path, source: str, budget: int, reserve: int):
        if source not in {"demo", "hardware"} or budget < 0 or reserve < 0:
            raise ValueError("Invalid archive settings")
        self.source, self.budget, self.reserve = source, budget, reserve
        self._lock = RLock()
        self._needed = _HEADER.size + 2
        _private_dir(Path(root))
        self._dir = Path(root) / "archive"
        _private_dir(self._dir)
        self._directory = os.open(self._dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(self._directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
            index = self._dir / "index.sqlite3"
            with _file(index, os.O_RDWR | os.O_CREAT):
                pass  # ensure mode 0600 independently of the caller's umask
            self._db = sqlite3.connect(index, check_same_thread=False)
            try:
                self._initialize()
            except BaseException:
                self._db.close()
                raise
        except BaseException:
            os.close(self._directory)
            raise

    def _initialize(self) -> None:
        db = self._db
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA temp_store=MEMORY")
        db.executescript(_SCHEMA)
        with db:
            db.execute("INSERT OR IGNORE INTO archive VALUES (1, ?)", (self.source,))
            if tuple(db.execute("SELECT version, source FROM archive").fetchone()) != (1, self.source):
                raise ValueError("Archive version or source mismatch")
        self._page = db.execute("PRAGMA page_size").fetchone()[0]
        for row in db.execute("SELECT id,size,flags FROM calls WHERE state='pending'").fetchall():
            self._recover(row)
        self._bytes, self._count, self._damaged = db.execute("""
            SELECT coalesce(sum(size),0), count(*) FILTER (WHERE state='ready'),
                   count(*) FILTER (WHERE state='damaged') FROM calls
        """).fetchone()

    def _wav(self, id: str) -> Path:
        if not isinstance(id, str) or not re.fullmatch("[0-9a-f]{32}", id):
            raise KeyError("Invalid recording ID")
        return self._dir / f"{id}.wav"

    def _recover(self, row: sqlite3.Row) -> None:
        """Finish the publish step, salvaging whole samples from partial payloads."""
        size, state = 0, "damaged"
        flags = json.loads(row["flags"]) + ["interrupted"]
        try:
            with _file(self._wav(row["id"]), os.O_RDWR) as fd:
                size = os.fstat(fd).st_size
                aligned = size - size % 2
                if _HEADER.size < aligned <= size <= row["size"]:
                    header = os.read(fd, _HEADER.size)
                    if header in (_header(row["size"]), _header(aligned)):
                        if size < row["size"]:
                            flags.append("truncated")
                            os.lseek(fd, 0, os.SEEK_SET)
                            _write(fd, _header(aligned))
                            os.ftruncate(fd, aligned)
                            size = aligned
                        os.fsync(fd)
                        state = "ready"
        except FileNotFoundError:
            pass  # interrupted between the metadata commit and exclusive creation
        os.fsync(self._directory)
        with self._db as db:
            db.execute("UPDATE calls SET size=?, state=?, flags=? WHERE id=?",
                       (size, state, json.dumps(flags), row["id"]))

    def _usage(self) -> tuple[int, int]:
        pages = self._db.execute("PRAGMA page_count").fetchone()[0]
        return self._bytes + pages * self._page, shutil.disk_usage(self._dir).free

    def _limited(self, used: int, free: int) -> bool:
        return used + self._needed > self.budget or free < self.reserve + self._needed + _MARGIN

    def _check(self) -> None:
        if self._limited(*self._usage()):
            raise StorageLimit("Storage budget or disk reserve reached")

    def save(self, clip: Clip) -> str:
        if not clip.pcm or len(clip.pcm) % 2 or not math.isfinite(clip.start):
            raise ValueError("Expected whole PCM samples and a UTC epoch")
        size = len(clip.pcm) + _HEADER.size
        header = _header(size)
        id = secrets.token_hex(16)
        params = dict(asdict(clip.channel), id=id, source=self.source,
                      start=clip.start, size=size, flags=json.dumps(clip.flags))
        with self._lock:
            self._needed = size
            self._check()
            path = self._wav(id)
            if os.path.lexists(path):
                raise FileExistsError("Recording ID collision")
            # Commit metadata first. Any file left by a crash has an owning row.
            with self._db as db:
                db.execute("""
                    INSERT INTO calls(id,source,start,kind,name,system,department,
                                      site,talkgroup,unit,hz,modulation,flags,size)
                    VALUES (:id,:source,:start,:kind,:name,:system,:department,
                            :site,:talkgroup,:unit,:hz,:modulation,:flags,:size)
                """, params)
                self._check()  # include any new SQLite pages before committing
            self._bytes += size  # reserve the full size even if writing fails
            with _file(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY) as fd:
                _write(fd, header)
                _write(fd, clip.pcm)
                os.fsync(fd)
            os.fsync(self._directory)
            with self._db as db:
                db.execute("UPDATE calls SET state='ready' WHERE id=?", (id,))
            self._count += 1
            self._needed = _HEADER.size + 2
            return id

    def _rows(self, sql: str, values: tuple = ()) -> list[dict]:
        with self._lock:
            rows = self._db.execute(sql, values).fetchall()
        return [dict(row, flags=json.loads(row["flags"]), bookmarked=bool(row["bookmarked"]))
                for row in rows]

    def get(self, id: str) -> dict:
        self._wav(id)
        rows = self._rows(f"SELECT {_COLUMNS} FROM calls WHERE state='ready' AND id=?", (id,))
        if not rows:
            raise KeyError("Recording unavailable")
        return rows[0]

    def tail(self) -> int:
        # The archive is append-only, single-writer and locked through publication.
        with self._lock:
            return self._db.execute(
                "SELECT coalesce(max(rowid),0) FROM calls WHERE state='ready'"
            ).fetchone()[0]

    def after(self, rowid: int, limit: int = 100) -> list[dict]:
        """Finalized calls in insertion order. Also reconcile recovered writes on startup."""
        return self._rows(f"""
            SELECT rowid, {_COLUMNS} FROM calls WHERE state='ready' AND rowid>?
            ORDER BY rowid LIMIT ?
        """, (rowid, min(500, max(1, limit))))

    def search(self, *, start: float | None = None, end: float | None = None,
               source: str = "", system: str = "", talkgroup: str = "",
               hz: int | None = None, unit: str = "", bookmarked: bool = False,
               name: str = "", kind: str = "", limit: int = 50, offset: int = 0,
               group: dict | None = None, channel: dict | None = None, uncertain: bool = False,
               through: int | None = None, since: int | None = None,
               anchor: tuple[float, str] | None = None, oldest: bool = False) -> list[dict]:
        # Only these constant expressions can be interpolated into SQL.
        terms = ["state='ready'"]
        values = []
        for expr, value in (
            ("start>=?", start), ("start<?", end), ("source=?", source),
            ("system=?", system), ("talkgroup=?", talkgroup), ("hz=?", hz),
            ("unit=?", unit), ("name=?", name), ("kind=?", kind),
            ("bookmarked=?", 1 if bookmarked else None),
            ("rowid<=?", through), ("rowid>?", since),
        ):
            if value is not None and value != "":
                terms.append(expr)
                values.append(value)
        if channel is not None:
            fields = ("system", "talkgroup") if channel["talkgroup"] else tuple(_GROUP)[1:]
            for key in fields:
                terms.append(f"{key} IS ?")
                values.append(channel[key])
        if group is not None:
            for key, expr in _GROUP.items():
                terms.append(f"({expr}) IS ?")
                values.append(group[key])
        if uncertain:
            terms.append("""(kind='unknown' OR EXISTS (
                SELECT 1 FROM json_each(flags)
                WHERE value IN ('incomplete_identity','stale_status','uncertain_channel',
                                'channel_uncertain')
            ))""")
        if anchor is not None:
            terms.append("(start,id)>(?,?)" if oldest else "(start,id)<(?,?)")
            values.extend(anchor)
        order = "start,id" if oldest else "start DESC,id DESC"
        return self._rows(f"""
            SELECT {_COLUMNS} FROM calls WHERE {' AND '.join(terms)}
            ORDER BY {order} LIMIT ? OFFSET ?
        """, (*values, min(500, max(limit, 0)), max(offset, 0)))

    def batches(self, start: float | None = None, end: float | None = None) -> Iterator[list[dict]]:
        """Scan all finalized IDs at iteration start. No lock survives a yield."""
        through = self.tail()
        anchor = None
        while True:
            rows = self.search(start=start, end=end, through=through, anchor=anchor,
                               oldest=True, limit=128)
            if not rows:
                return
            anchor = (rows[-1]["start"], rows[-1]["id"])
            yield rows

    def bookmark(self, id: str, value: bool) -> None:
        self._wav(id)
        with self._lock, self._db as db:
            updated = db.execute("UPDATE calls SET bookmarked=? WHERE id=? AND state='ready'",
                                 (int(bool(value)), id))
            if not updated.rowcount:
                raise KeyError("Recording unavailable")

    def path(self, id: str) -> Path:
        path = self._wav(id)
        with self._lock:
            row = self._db.execute("SELECT size FROM calls WHERE id=? AND state='ready'",
                                   (id,)).fetchone()
            if row:
                try:
                    with _file(path, os.O_RDONLY) as fd:
                        if (os.fstat(fd).st_size == row["size"]
                                and os.read(fd, _HEADER.size) == _header(row["size"])):
                            return path
                except OSError as error:
                    raise KeyError("Recording unavailable") from error
        raise KeyError("Recording unavailable")

    def history(self) -> list[dict]:
        end = (int(time()) // 3600 + 1) * 3600
        with self._lock:
            through = self.tail()
            rows = self._db.execute(f"""
                SELECT {_GROUP_COLUMNS}, count(*) AS count, sum(size-44)/16000.0 AS seconds
                FROM calls WHERE state='ready' AND {_HOUR}>=? AND {_HOUR}<?
                GROUP BY 1,2,3,4,5,6,7,8 ORDER BY 1 DESC,2,3,4,5,6,7,8 LIMIT 501
            """, (end - 48 * 3600, end)).fetchall()
        return [dict(row, through=through, truncated=len(rows) > 500) for row in rows[:500]]

    def stats(self, days: int) -> dict:
        if days < 0:
            raise ValueError("Invalid preview window")
        with self._lock:
            used, free = self._usage()
            count, size = self._db.execute("""
                SELECT count(*), coalesce(sum(size),0) FROM calls
                WHERE state='ready' AND bookmarked=0 AND start<?
            """, (time() - days * 86400,)).fetchone()
            return dict(used=used, budget=self.budget, free=free, reserve=self.reserve,
                        remaining=max(0, min(self.budget - used, free - self.reserve - _MARGIN)),
                        count=self._count, eligible_count=count, eligible_bytes=size,
                        limited=self._limited(used, free), damaged=self._damaged)

    def close(self) -> None:
        with self._lock:
            if self._directory >= 0:
                self._db.close()
                os.close(self._directory)
                self._directory = -1

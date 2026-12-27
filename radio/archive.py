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
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from threading import RLock
from time import time

from .model import Clip
from .pcm import WAV_HEADER as _HEADER, wav_header as _header


class StorageLimit(OSError):
    """Skip this clip, keep listening and try admission on the next clip."""


_MARGIN = 256 * 1024  # working space for SQLite pages and rollback journal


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
def _file(path: Path, flags: int, directory: int):
    fd = os.open(path.name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory)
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

# Some older records have both a channel label and an uncertainty flag.
# Project them as Channel() *before* filtering, pagination and grouping. This
# keeps History, Daily, direct lookup and the queue consistent without editing
# the archived evidence. Keep time, rowid and ID bare for indexed lookups.
_UNCERTAIN = """((kind='unknown' AND (talkgroup!='' OR unit!='')) OR
    (flags!='[]' AND EXISTS (
        SELECT 1 FROM json_each(flags)
        WHERE value IN ('incomplete_identity','stale_status','uncertain_channel',
                        'channel_uncertain','unconfirmed_tail')
    )))"""
_LABELS = ", ".join(f"CASE WHEN {_UNCERTAIN} THEN '' ELSE {key} END AS {key}"
                    for key in ("name", "system", "department", "site", "talkgroup", "modulation"))
_VISIBLE = f"""(
    SELECT rowid,id,source,start,flags,bookmarked,size,state,{_LABELS},
           CASE WHEN {_UNCERTAIN} THEN 'unknown' ELSE kind END AS kind,
           CASE WHEN {_UNCERTAIN} THEN NULL ELSE hz END AS hz,
           CASE WHEN {_UNCERTAIN} OR EXISTS (SELECT 1 FROM json_each(flags) WHERE value='unit_uncertain')
                THEN '' ELSE unit END AS unit
    FROM calls
)"""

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
            self.ensure_private()
            with _file(index, os.O_RDWR | os.O_CREAT, self._directory):
                pass  # ensure mode 0600 independently of the caller's umask
            self.ensure_private()
            self._db = sqlite3.connect(index, check_same_thread=False)
            try:
                self.ensure_private()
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

    def _current(self) -> os.stat_result:
        info = self._dir.lstat()
        if not os.path.samestat(info, os.fstat(self._directory)):
            raise OSError("Archive directory unavailable")
        return info

    def ensure_current(self) -> None:
        """A path on a different mount cannot supply evidence about this index."""
        self._current()

    def exposed(self) -> bool:
        """Report the same directory with looser access than startup requires."""
        try:
            info = self._current()
        except OSError:
            return False  # reported as unavailable storage instead
        return info.st_uid != os.geteuid() or bool(info.st_mode & 0o077)

    def ensure_private(self) -> None:
        """Permanent decisions also need a tree that no other account can alter.

        Recording and playback only need the same directory. A permission
        change while running must not cost the owner every later call.
        """
        info = self._current()
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise PermissionError("Archive directory is not private")

    def _wav(self, id: str) -> Path:
        if not isinstance(id, str) or not re.fullmatch("[0-9a-f]{32}", id):
            raise KeyError("Invalid recording ID")
        return self._dir / f"{id}.wav"

    def _recover(self, row: sqlite3.Row) -> None:
        """Finish the publish step, salvaging whole samples from partial payloads."""
        size, state = 0, "damaged"
        flags = json.loads(row["flags"]) + ["interrupted"]
        self.ensure_private()
        try:
            with _file(self._wav(row["id"]), os.O_RDWR, self._directory) as fd:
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
        self.ensure_private()
        with self._db as db:
            db.execute("UPDATE calls SET size=?, state=?, flags=? WHERE id=?",
                       (size, state, json.dumps(flags), row["id"]))

    def _usage(self) -> tuple[int, int]:
        pages = self._db.execute("PRAGMA page_count").fetchone()[0]
        return self._bytes + pages * self._page, shutil.disk_usage(self._directory).free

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
            self.ensure_current()
            self._needed = size
            self._check()
            path = self._wav(id)
            if os.path.lexists(path):
                raise FileExistsError("Recording ID collision")
            self.ensure_current()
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
            with _file(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, self._directory) as fd:
                _write(fd, header)
                _write(fd, clip.pcm)
                os.fsync(fd)
            os.fsync(self._directory)
            self.ensure_current()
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
        rows = self._rows(f"SELECT {_COLUMNS} FROM {_VISIBLE} WHERE state='ready' AND id=?", (id,))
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
            SELECT rowid, {_COLUMNS} FROM {_VISIBLE} WHERE state='ready' AND rowid>?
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
            terms.append("kind='unknown'")
        if anchor is not None:
            terms.append("(start,id)>(?,?)" if oldest else "(start,id)<(?,?)")
            values.extend(anchor)
        order = "start,id" if oldest else "start DESC,id DESC"
        return self._rows(f"""
            SELECT {_COLUMNS} FROM {_VISIBLE} WHERE {' AND '.join(terms)}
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
            self.ensure_current()
            updated = db.execute("UPDATE calls SET bookmarked=? WHERE id=? AND state='ready'",
                                 (int(bool(value)), id))
            if not updated.rowcount:
                raise KeyError("Recording unavailable")

    def confirmed_missing(self, id: str) -> bool:
        """Distinguish an unlinked WAV from loss or replacement of its parent mount."""
        name = self._wav(id).name
        with self._lock:
            try:
                self.ensure_private()
                try:
                    os.stat(name, dir_fd=self._directory, follow_symlinks=False)
                except FileNotFoundError:
                    self.ensure_private()
                    return True
            except OSError:
                return False
            return False

    def wav_stat(self, id: str) -> os.stat_result:
        """Validate the header and take metadata from the very same open file."""
        path = self._wav(id)
        with self._lock:
            self.ensure_current()
            row = self._db.execute("SELECT size FROM calls WHERE id=? AND state='ready'",
                                   (id,)).fetchone()
            if row:
                with _file(path, os.O_RDONLY, self._directory) as fd:
                    info = os.fstat(fd)
                    if (info.st_size == row["size"]
                            and os.read(fd, _HEADER.size) == _header(row["size"])):
                        self.ensure_current()
                        return info
        raise KeyError("Recording unavailable")

    def path(self, id: str, *, pinned=False) -> Path:
        try:
            self.wav_stat(id)
        except OSError as error:
            raise KeyError("Recording unavailable") from error
        path = self._wav(id)
        if pinned:
            # FileResponse and the worker reader open the name later. On the
            # supported Linux host keep it relative to the locked directory
            # even if a different tree appears between validation and open.
            return Path("/proc/self/fd") / str(self._directory) / path.name
        return path

    def history(self) -> list[dict]:
        end = (int(time()) // 3600 + 1) * 3600
        # Group in hourly_v2 order first. Applying every CASE expression
        # before GROUP BY would force an in-memory sort of every call across
        # 48 hours. Only 501 original groups and 48 masked groups can reach
        # the final merge, including any original blank groups for those hours.
        bounds = f"state='ready' AND {_HOUR}>=:first AND {_HOUR}<:last"
        with self._lock:
            through = self.tail()
            rows = self._db.execute(f"""
                WITH original AS (
                    SELECT {_GROUP_COLUMNS}, count(*) AS clips, sum(size-44) AS bytes
                    FROM calls WHERE {bounds} AND NOT {_UNCERTAIN}
                    GROUP BY 1,2,3,4,5,6,7,8 ORDER BY 1 DESC,2,3,4,5,6,7,8 LIMIT 501
                ), combined AS (
                    SELECT * FROM original
                    UNION ALL
                    SELECT {_HOUR}, '', '', 'unknown', '', NULL, '', '', count(*), sum(size-44)
                    FROM calls WHERE {bounds} AND {_UNCERTAIN} GROUP BY 1
                )
                SELECT {', '.join(_GROUP)}, sum(clips) AS count, sum(bytes)/16000.0 AS seconds
                FROM combined
                GROUP BY 1,2,3,4,5,6,7,8 ORDER BY 1 DESC,2,3,4,5,6,7,8 LIMIT 501
            """, dict(first=end - 48 * 3600, last=end)).fetchall()
        return [dict(row, through=through, truncated=len(rows) > 500) for row in rows[:500]]

    def stats(self, days: int) -> dict:
        if days < 0:
            raise ValueError("Invalid preview window")
        with self._lock:
            self.ensure_current()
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

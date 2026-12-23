"""Create, verify or restore a stopped Relay v2 data directory on local Linux storage."""
import argparse
from contextlib import closing, contextmanager
from datetime import date
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from radio.archive import _COLUMNS, _header

MANIFEST = ".relay-backup.sha256"
INCOMPLETE = ".relay-incomplete"
AUXILIARY = {"health.sqlite3", "daily.sqlite3", "jobs.sqlite3"}
WAV = re.compile(r"[0-9a-f]{32}\.wav")
# Only accept the parameters and encoded lengths emitted by Relay v2 setup.
OWNER = re.compile(rb"\$argon2id\$v=19\$m=65536,t=3,p=2\$[A-Za-z0-9+/]{22}\$[A-Za-z0-9+/]{43}")


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _private(info, directory=False):
    valid = (stat.S_ISDIR(info.st_mode) if directory else
             stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    _require(valid and info.st_uid == os.geteuid()
             and stat.S_IMODE(info.st_mode) == (0o700 if directory else 0o600),
             "Use private service-owned directories (0700) and single-link files (0600)")


def _directory(path):
    _require(path.is_absolute() and path != Path("/") and path.resolve(strict=True) == path,
             "Use absolute local directories without links or traversal")
    _private(path.lstat(), directory=True)


@contextmanager
def _open(path, *, create=False):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL if create else os.O_RDONLY
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "wb" if create else "rb") as stream:
        _private(os.fstat(fd))
        yield stream
        if create:
            stream.flush()
            os.fsync(fd)


@contextmanager
def _stopped(root, mode):
    _require(mode in {"demo", "hardware"}, "Choose a single Relay mode")
    _directory(root)
    _directory(root / mode)
    archive = root / mode / "archive"
    _directory(archive)
    fd = os.open(archive, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Archive in use. Stop Relay and the worker before copying.") from None
        yield
    finally:
        os.close(fd)


def _destination(source, mode, destination):
    parent = destination.parent
    _directory(parent)
    _require(destination.name not in {"", ".."} and not os.path.lexists(destination),
             "Choose a new destination")
    # Check file identity too. A private subdirectory may be bind-mounted elsewhere.
    roots = (source, source / mode, source / mode / "archive")
    for ancestor in destination.parents:
        _require(not any(ancestor.samefile(p) for p in roots)
                 and not os.path.lexists(ancestor / ".relay-mode"),
                 "Destination overlaps a Relay directory")


def _inventory(root, mode, backup, pending=False):
    """All pathnames come from this fixed layout, never from the manifest or SQL."""
    expected = {".relay-mode", "owner.hash", mode}
    if backup:
        expected.add(MANIFEST)
    if pending:
        expected.add(INCOMPLETE)
    _require(set(os.listdir(root)) == expected, "Wrong root, incomplete copy or unexpected file")
    data = root / mode
    archive = data / "archive"
    extras = set(os.listdir(data)) - {"archive"}
    _require(extras <= AUXILIARY and ("daily.sqlite3" in extras) == ("jobs.sqlite3" in extras),
             "Unexpected mode files, journal or incomplete AI databases")
    files = [Path(".relay-mode"), Path("owner.hash")]
    files.extend(Path(mode) / name for name in extras)
    names = set(os.listdir(archive))
    _require("index.sqlite3" in names and all(WAV.fullmatch(n) for n in names - {"index.sqlite3"}),
             "Missing index, journal or unexpected archive file")
    files.extend(Path(mode) / "archive" / name for name in names)
    snapshot = {}
    for name in sorted(files):
        info = (root / name).lstat()
        _private(info)
        snapshot[name] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return snapshot


def _hashes(root, files):
    hashes = {}
    for name in files:
        with _open(root / name) as stream:
            hashes[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return hashes


def _manifest(mode, hashes):
    return (f"relay-backup-v1 {mode}\n" + "".join(
        f"{digest}  {name}\n" for name, digest in hashes.items())).encode("ascii")


@contextmanager
def _database(path, *versions):
    # No journal recovery, temporary files or schema-provided application functions.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        _require(version in versions
                 and db.execute("PRAGMA integrity_check").fetchmany(2) == [("ok",)]
                 and not db.execute("SELECT 1 FROM sqlite_schema WHERE type IN ('view','trigger')").fetchone(),
                 "Unsupported or damaged database")
        yield db, version


def _upgrade_columns(db, version, table, *names):
    # A partially applied ALTER TABLE prevents a v1 database from upgrading.
    # A v2 marker requires all the new fields. Tables are fixed by the caller.
    columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
    _require(all((name in columns) == (version == 2) for name in names),
             "Inconsistent auxiliary database version or columns")


def _report_changes(db, version):
    # Older v2 copies predate this table. When present it must support both
    # day-keyed replacement and replay in rowid order.
    columns = db.execute("PRAGMA table_info(report_changes)").fetchall()
    if not columns:
        _require(version == 1, "Missing report notifications")
        return
    _require([row[1] for row in columns if row[5]] == ["day"], "Invalid report notification key")
    for _, day, removed in db.execute("SELECT rowid,day,removed FROM report_changes"):
        try:
            valid = isinstance(day, str) and date.fromisoformat(day).isoformat() == day
        except ValueError:
            valid = False
        _require(valid and type(removed) is int and removed in (0, 1),
                 "Invalid pending report notification")


def _validate(root, mode, hashes):
    with _open(root / ".relay-mode") as stream:
        _require(stream.read(128) == f"relay-v2 {mode} data\n".encode(), "Wrong mode or root version")
    with _open(root / "owner.hash") as stream:
        _require(OWNER.fullmatch(stream.read(513)), "Invalid or unsupported owner credential")
    data = root / mode
    archive = Path(mode) / "archive"
    recordings = {name for name in hashes if name.suffix == ".wav"}
    with _database(root / archive / "index.sqlite3", 0) as (db, _):
        _require(db.execute("SELECT version,source FROM archive").fetchmany(2) == [(1, mode)],
                 "Wrong archive version or mode")
        db.execute(f"SELECT {_COLUMNS} FROM calls LIMIT 0")
        for key, source, state, size, bookmark, start, raw in db.execute(
                "SELECT id,source,state,size,bookmarked,start,flags FROM calls"):
            _require(isinstance(raw, str) and isinstance(start, (int, float)) and math.isfinite(start),
                     "Invalid recording metadata")
            flags = json.loads(raw)
            _require(isinstance(flags, list) and all(isinstance(flag, str) for flag in flags)
                     and isinstance(key, str) and re.fullmatch("[0-9a-f]{32}", key)
                     and source == mode and state in ("ready", "damaged") and bookmark in (0, 1)
                     and isinstance(size, int) and 0 <= size <= 0xffffffff,
                     "Invalid or unfinished recording in index")
            name = archive / (key + ".wav")
            if state == "damaged":
                # Startup recovery records an unusable interrupted write with
                # its exact remaining size, or zero if no file was created.
                # Relay never serves it. Preserve it unchanged so that one
                # power loss cannot block every later backup.
                if name in recordings:
                    recordings.remove(name)
                    _require((root / name).lstat().st_size == size, "Damaged recording size mismatch")
                else:
                    _require(size == 0, "Missing damaged recording")
                continue
            _require(size > 44 and size % 2 == 0, "Invalid or unfinished recording in index")
            _require(name in recordings, "Missing or duplicate recording")
            recordings.remove(name)
            with _open(root / name) as stream:
                _require(os.fstat(stream.fileno()).st_size == size and stream.read(44) == _header(size),
                         "Recording size or WAV format mismatch")
        _require(not recordings, "Unindexed recording")
    if (data / "health.sqlite3").exists():
        with _database(data / "health.sqlite3", 1) as (db, _):
            db.execute("SELECT start,end,online FROM periods LIMIT 0")
            db.execute("SELECT minute,gaps,drops FROM counts LIMIT 0")
    if (data / "jobs.sqlite3").exists():
        # The two databases migrate in independent transactions. A stopped
        # backup between those commits can legitimately contain both versions.
        with _database(data / "jobs.sqlite3", 1, 2) as (db, version):
            _require(db.execute("SELECT singleton,mode FROM settings").fetchmany(2) == [(1, mode)],
                     "Wrong queue mode or missing settings")
            db.execute("SELECT config,since FROM settings LIMIT 0")
            db.execute("""SELECT id,revision,day,model,payload,output,token,sha256,attempts,
                          elapsed,rss,seconds FROM jobs LIMIT 0""")
            db.execute("SELECT day FROM suppressed_days LIMIT 0")
            db.execute("SELECT source,version,segment,text,edited FROM edits LIMIT 0")
            _upgrade_columns(db, version, "settings", "scope")
            _upgrade_columns(db, version, "jobs", "reason", "scope", "request_id")
            if version == 2:
                scope = db.execute("SELECT scope FROM settings").fetchone()[0]
                _require(isinstance(scope, str) and re.fullmatch("[0-9a-f]{32}", scope),
                         "Invalid queue scope")
            _report_changes(db, version)
            for key, state, digest in db.execute(
                    "SELECT source,state,audio_hash FROM jobs WHERE kind='speech' AND state!='removed'"):
                _require(isinstance(key, str) and re.fullmatch("[0-9a-f]{32}", key),
                         "Invalid recording reference")
                actual = hashes.get(archive / (key + ".wav"))
                _require(actual and (digest == actual or
                                     (not digest and state in {"pending", "failed", "skipped", "running"})),
                         "Queue and source audio disagree")
        with _database(data / "daily.sqlite3", 1, 2) as (db, version):
            db.execute("""SELECT day,generation,state,due,retry,version,selected,seen,sent,
                          batches,failed,completed FROM reports LIMIT 0""")
            db.execute("SELECT enabled,clock,last FROM schedule LIMIT 0")
            db.execute("SELECT through,armed FROM progress LIMIT 0")
            _upgrade_columns(db, version, "reports", "request_id", "scope", "snapshot",
                             "sources", "partial", "ranked", "omitted", "abstentions")
            _upgrade_columns(db, version, "progress", "scope")
            for table in ("schedule", "progress"):
                _require(db.execute(f"SELECT id FROM {table}").fetchmany(2) == [(1,)],
                         "Missing report settings")


def _check(root, mode, *, expected=None, pending=False):
    backup = expected is not None
    files = _inventory(root, mode, backup, pending)
    if backup:
        _private((root / MANIFEST).lstat())
        with _open(root / MANIFEST) as stream:
            _require(hashlib.file_digest(stream, "sha256").hexdigest() == expected,
                     "Backup manifest does not match the trusted SHA-256")
    hashes = _hashes(root, files)
    manifest = _manifest(mode, hashes)
    if backup:
        _require(hashlib.sha256(manifest).hexdigest() == expected, "Backup contents have changed")
    _validate(root, mode, hashes)
    _require(files == _inventory(root, mode, backup, pending), "Data changed during verification")
    return files, manifest


def _sync(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _copy(source, destination, mode, *, expected=None):
    with _stopped(source, mode):
        _destination(source, mode, destination)
        files, manifest = _check(source, mode, expected=expected)
        creating = expected is None
        digest = hashlib.sha256(manifest).hexdigest()
        # Exclusive mkdir and a durable extra marker keep interrupted copies unservable.
        destination.mkdir(mode=0o700)
        marker = destination / INCOMPLETE
        with _open(marker, create=True):
            pass
        _sync(destination)
        _sync(destination.parent)
        data = destination / mode
        data.mkdir(mode=0o700)
        (data / "archive").mkdir(mode=0o700)
        for name in files:
            with _open(source / name) as src, _open(destination / name, create=True) as dst:
                shutil.copyfileobj(src, dst, length=1 << 20)
        if creating:
            with _open(destination / MANIFEST, create=True) as stream:
                stream.write(manifest)
        _require(files == _inventory(source, mode, not creating), "Source changed while copying")
        with _stopped(destination, mode):
            _, copied = _check(destination, mode, expected=digest if creating else None, pending=True)
            _require(copied == manifest, "Copied data does not match the source")
            for directory in (data / "archive", data, destination):
                _sync(directory)
            marker.unlink()
            _sync(destination)
        return digest


def create(source, destination, mode):
    return _copy(source, destination, mode)


def _trusted(sha256):
    _require(isinstance(sha256, str) and re.fullmatch("[0-9a-f]{64}", sha256),
             "Supply the SHA-256 recorded when the backup was created")


def verify(source, mode, sha256):
    _trusted(sha256)
    with _stopped(source, mode):
        _check(source, mode, expected=sha256)


def restore(source, destination, mode, sha256):
    _trusted(sha256)
    _copy(source, destination, mode, expected=sha256)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("create", "verify", "restore"):
        command = commands.add_parser(name)
        command.add_argument("mode", choices=["demo", "hardware"])
        command.add_argument("source", type=Path)
        if name != "verify":
            command.add_argument("destination", type=Path)
            command.add_argument("--stopped", action="store_true", required=True,
                                 help="I stopped both Relay and the worker")
        if name != "create":
            command.add_argument("--sha256", required=True, help="trusted digest from create")
    args = parser.parse_args()
    try:
        if args.command == "create":
            print(create(args.source, args.destination, args.mode))
        elif args.command == "verify":
            verify(args.source, args.mode, args.sha256)
            print("Backup verified.")
        else:
            restore(args.source, args.destination, args.mode, args.sha256)
            print("Verified new data root. Check credentials and settings before starting Relay.")
    except (json.JSONDecodeError, UnicodeError):
        parser.exit(1, "Backup refused. Check recording metadata.\n")
    except ValueError as error:
        parser.exit(1, f"Backup refused. {error}\n")
    except (OSError, sqlite3.Error, RuntimeError):
        parser.exit(1, "Backup failed. Check paths, permissions, disk space and database health. "
                       "Keep any incomplete copy isolated. Retry with a fresh destination.\n")


if __name__ == "__main__":
    os.umask(0o077)
    main()

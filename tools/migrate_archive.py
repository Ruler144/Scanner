"""Copy one stopped Relay v1 archive into a newly initialized private v2 root."""
import argparse
import fcntl
import hashlib
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from radio.roots import validate_root
from tools.deploy import distinct


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            result.update(block)
    return result.digest()


def copy_archive(legacy: Path, destination: Path, mode: str):
    validate_root(destination, mode)
    distinct([str(legacy), str(destination)])
    if not (destination / "owner.hash").is_file() or (destination / mode).exists():
        raise ValueError("Use a newly initialized root with a separate owner")
    source = legacy / mode / "archive"
    if source.resolve(strict=True) != source:
        raise ValueError("Cannot migrate through symlinks")
    fd = os.open(source, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # A failed or interrupted copy must remain unservable. Retry to a fresh root.
        marker = destination / ".migration-v2"
        marker.touch(mode=0o600, exist_ok=False)
        target = destination / mode / "archive"
        target.parent.mkdir(mode=0o700)
        target.mkdir(mode=0o700)
        for item in source.iterdir():
            info = item.lstat()
            if (not re.fullmatch(r"index\.sqlite3|[0-9a-f]{32}\.wav", item.name)
                    or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.geteuid()):
                raise ValueError("Unexpected file or pending journal. Check the stopped source.")
            out = target / item.name
            with item.open("rb") as src, out.open("xb") as dst:
                shutil.copyfileobj(src, dst)
                dst.flush()
                os.fsync(dst.fileno())
            shutil.copystat(item, out)
            if digest(item) != digest(out):
                raise ValueError("Archive verification failed")
        uri = (target / "index.sqlite3").as_uri() + "?mode=ro"
        db = sqlite3.connect(uri, uri=True)
        try:
            db.execute("PRAGMA trusted_schema=OFF")
            if (db.execute("PRAGMA quick_check").fetchall() != [("ok",)]
                    or db.execute("SELECT version, source FROM archive").fetchall() != [(1, mode)]):
                raise ValueError("Invalid v1 index or mismatched source")
            for key, size in db.execute("SELECT id, size FROM calls WHERE state='ready'"):
                if (not re.fullmatch("[0-9a-f]{32}", key)
                        or (target / f"{key}.wav").stat().st_size != size):
                    raise ValueError("Missing or damaged recording")
        finally:
            db.close()
        for folder in (target, target.parent, destination):
            handle = os.open(folder, os.O_DIRECTORY)
            try:
                os.fsync(handle)
            finally:
                os.close(handle)
        marker.unlink()
    finally:
        os.close(fd)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stopped-and-backed-up", action="store_true", required=True)
    parser.add_argument("mode", choices=["demo", "hardware"])
    parser.add_argument("legacy", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    copy_archive(args.legacy, args.destination, args.mode)
    print("Verified v2 copy. Original archive and credentials unchanged.")

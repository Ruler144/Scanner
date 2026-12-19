"""Local handoff to the isolated worker. Treat its entire write mount as hostile."""
import json
import os
import re
import stat
from pathlib import Path

MAX_JSON = 256 * 1024
MAX_WAV = 44 + 90 * 16000
FILE = re.compile(r"([a-f0-9]{32})\.(?:json|wav)|\.([a-f0-9]{32})\.tmp")


def check_directory(path: Path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077 or path.resolve() != path.absolute()):
        raise ValueError("Use a dedicated private job directory")


def check_file(info: os.stat_result, limit: int, minimum=1):
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600
            or not minimum <= info.st_size <= limit):
        raise ValueError("Invalid job file")


def read(path: Path, limit=MAX_JSON) -> bytes:
    # Validate the open file, even if its name changes while reading.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        before = os.fstat(fd)
        check_file(before, limit)
        data = f.read(limit + 1)
        after = os.fstat(fd)
        if (len(data) != before.st_size or after.st_ctime_ns != before.st_ctime_ns):
            raise ValueError("Job changed during read")
        return data


def publish(path: Path, data: bytes):
    temp = path.with_name("." + path.stem + ".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


class Exchange:
    def __init__(self, inbox: Path, results: Path, mode: str):
        self.inbox, self.results = inbox, results
        for path, role in ((inbox, "inbox"), (results, "results")):
            check_directory(path)
            if read(path / ".relay-mode", 64) != f"relay-v2 {mode} {role}\n".encode():
                raise ValueError("Wrong AI exchange directory")
        if inbox.samefile(results):
            raise ValueError("Separate input and output directories required")

    def stage(self, job: dict, wav: bytes | None):
        if wav is not None:
            publish(self.inbox / (job["token"] + ".wav"), wav)
        # Publishing the manifest last commits the job.
        publish(self.inbox / (job["token"] + ".json"), json.dumps(job).encode())

    def cleanup(self, keep="") -> int:
        """Remove only app/worker job names. Leave the mode marker and heartbeat."""
        size = 0
        for directory in (self.inbox, self.results):
            with os.scandir(directory) as entries:
                for n, item in enumerate(entries):
                    if n >= 64:
                        raise ValueError("Too many files in the exchange")
                    match = FILE.fullmatch(item.name)
                    if match and keep not in match.groups():
                        Path(item.path).unlink(missing_ok=True)
                    else:
                        try:
                            size += item.stat(follow_symlinks=False).st_size
                        except FileNotFoundError:
                            pass  # worker atomically published its heartbeat or result
        return size

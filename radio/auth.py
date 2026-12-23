"""Single local owner. Session and attempt state belong to one server process."""
import os
import secrets
import stat
import threading
import time
from collections import deque
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError

SESSION_SECONDS = 8 * 3600
HASHER = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)


def private_root(root: Path):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise RuntimeError("Use a dedicated private data directory (service owner, mode 0700)")


def setup(root: Path, password: str):
    private_root(root)
    if not 15 <= len(password.strip()) or len(password.encode()) > 512:
        raise ValueError("Choose at least 15 characters, at most 512 UTF-8 bytes")
    encoded = HASHER.hash(password).encode("ascii")
    fd = os.open(root / "owner.hash", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(encoded)
        f.flush()
        os.fsync(fd)


class Auth:
    def __init__(self, root: Path, trial: bool):
        private_root(root)
        self.password = None
        if trial:
            # The loopback demo must never reopen a protected root, backup or
            # partially restored copy without authentication. Older trial roots
            # have exactly one top-level entry and no mode marker.
            if any(p.name != "demo" or not stat.S_ISDIR(p.lstat().st_mode) for p in root.iterdir()):
                raise RuntimeError("Use a separate empty directory or an existing local trial")
        else:
            try:
                path = root / "owner.hash"
                info = path.lstat()
                if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077
                        or info.st_uid != os.geteuid() or info.st_size > 512):
                    raise RuntimeError("Unsafe owner file")
                self.password = path.read_text(encoding="ascii")
                if not self.password.startswith("$argon2id$"):
                    raise RuntimeError("Invalid owner file")
            except OSError:
                raise RuntimeError("Owner setup required") from None
        self.sessions: dict[str, tuple[float, str]] = {}
        self.attempts = deque()
        self.lock = threading.Lock()
        self.verifier = threading.Lock()

    def check(self, token: str) -> str | None:
        with self.lock:
            current = self.sessions.get(token)
            if current and current[0] > time.monotonic():
                return current[1]
            self.sessions.pop(token, None)
        return None

    def revoke(self, token: str):
        with self.lock:
            self.sessions.pop(token, None)

    def login(self, password: str) -> tuple[str, str]:
        # Do not trust IP headers. Bound memory and CPU even on concurrent attempts.
        if not self.verifier.acquire(blocking=False):
            raise BlockingIOError
        try:
            now = time.monotonic()
            while self.attempts and self.attempts[0] <= now - 60:
                self.attempts.popleft()
            if self.password is not None:
                if len(self.attempts) >= 5:
                    raise BlockingIOError
                self.attempts.append(now)
                try:
                    HASHER.verify(self.password, password.encode())
                except (VerificationError, ValueError, UnicodeError):
                    raise PermissionError from None
                self.attempts.clear()
            token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            with self.lock:
                while len(self.sessions) >= 16:
                    self.sessions.pop(next(iter(self.sessions)))
                self.sessions[token] = (now + SESSION_SECONDS, csrf)
            return token, csrf
        finally:
            self.verifier.release()

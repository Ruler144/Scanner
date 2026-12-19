"""Mode-bound private directories. Only setup can claim a new archive root."""
import os
import stat
from pathlib import Path


def _private(info, *, directory):
    valid = stat.S_ISDIR(info.st_mode) if directory else (
        stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 128
    )
    if (not valid or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != (0o700 if directory else 0o600)):
        raise ValueError("Unsafe Relay root or mode marker permissions")


def _mark(root: Path, mode: str, kind: str, initialize: bool):
    if mode not in {"demo", "hardware"} or root.resolve(strict=True) != root:
        raise ValueError("Invalid mode or noncanonical Relay root")
    _private(root.lstat(), directory=True)
    marker = root / ".relay-mode"
    expected = f"relay-v2 {mode} {kind}\n".encode()
    if initialize and not os.path.lexists(marker):
        if any(root.iterdir()):
            raise ValueError("Use a new empty root. Migrate a stopped legacy archive separately.")
        with os.fdopen(os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(expected)
            f.flush()
            os.fsync(f.fileno())
    if not os.path.lexists(marker):
        raise ValueError("Uninitialized Relay root. Run owner setup or the migration first.")
    with os.fdopen(os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        _private(os.fstat(f.fileno()), directory=False)
        if f.read(129) != expected:
            raise ValueError("Relay directory role, version or mode mismatch")


def validate_root(root: Path, mode: str, *, initialize=False):
    _mark(root, mode, "data", initialize)
    names = {".relay-mode", "owner.hash", mode}
    if any(p.name not in names or p.is_symlink() for p in root.iterdir()):
        raise ValueError("Mixed or unexpected data in Relay root")
    if (root / mode).exists():
        _private((root / mode).lstat(), directory=True)
    owner = root / "owner.hash"
    if owner.exists():
        info = owner.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Invalid owner file")


def validate_queue(mode: str, *, initialize=False):
    for role in ("inbox", "results"):
        _mark(Path("/") / role, mode, role, initialize)


if __name__ == "__main__":
    # One-shot preflight in the app container before starting either process.
    selected = os.environ["RADIO_MODE"]
    validate_root(Path("/data"), selected)
    if not Path("/data/owner.hash").is_file():
        raise ValueError("Run setup for this mode first")
    if os.environ.get("RADIO_AI") == "1":
        validate_queue(selected, initialize=True)

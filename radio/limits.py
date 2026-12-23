"""Check the kernel's limits for this process, independently of Docker metadata."""
import argparse
import os
from pathlib import Path
import re

_SELF = Path("/proc/self")
_ROOT = Path("/sys/fs/cgroup")
_MEMORY = {"radio": 384 << 20, "worker": 2 << 30}


class LimitError(RuntimeError):
    """A required limit is missing, unreadable, or differs from the reviewed one."""


def _private_root() -> bool:
    # Never mistake the host's namespace root or a parent cgroup for our own.
    if _SELF.joinpath("cgroup").read_bytes() != b"0::/\n":
        return False
    found = False
    with (_SELF / "mountinfo").open("rb") as mounts:
        for line in mounts:
            fields = line.split()
            if len(fields) < 10 or fields[4].startswith(b"/sys/fs/cgroup/"):
                return False
            if fields[4] == b"/sys/fs/cgroup":
                if found or fields[3] != b"/" or fields[-4:-2] != [b"-", b"cgroup2"]:
                    return False
                found = True
    return found


def require_limits(role: str) -> None:
    """Require the exact Compose profile. A smaller limit can starve recording."""
    if role not in _MEMORY:
        raise ValueError("Unknown service")
    control = "private namespace"
    try:
        if not _private_root():
            raise LimitError
        control = "cpu.max"
        cpu = re.fullmatch(rb"([1-9][0-9]{3,6}) \1\n", (_ROOT / control).read_bytes())
        if not cpu or int(cpu[1]) > 1_000_000:
            raise LimitError
        expected = {"memory.max": _MEMORY[role], "pids.max": 80}
        if role == "worker":
            expected["memory.swap.max"] = 0
        for control, value in expected.items():
            if (_ROOT / control).read_bytes() != f"{value}\n".encode():
                raise LimitError
        control = "cgroup.procs"
        with (_ROOT / control).open("rb") as processes:
            if f"{os.getpid()}\n".encode() not in processes.read(4096).splitlines(keepends=True):
                raise LimitError
    except (LimitError, OSError):
        raise LimitError(f"Cannot verify {role} cgroup v2 {control}. "
                         "Check the private cgroup and the Compose limits.") from None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=_MEMORY)
    role = parser.parse_args().role
    try:
        require_limits(role)
    except LimitError as exc:
        raise SystemExit(str(exc)) from None
    print(f"Verified {role} cgroup v2 limits.")

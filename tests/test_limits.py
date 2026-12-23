"""Synthetic kernel files and entry-point guards. No service is started."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from radio import __main__ as recorder
from radio import limits
from radio.config import Config
from worker import run as worker


class CgroupTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        proc = root / "self"
        proc.mkdir()
        self.enterContext(patch.object(limits, "_SELF", proc))
        self.enterContext(patch.object(limits, "_ROOT", root))
        self.membership = proc / "cgroup"
        self.membership.write_bytes(b"0::/\n")
        self.mounts = proc / "mountinfo"
        self.mounts.write_bytes(
            b"1 2 3:4 / /proc rw - proc proc rw\n"
            b"4 5 6:7 / /sys/fs/cgroup ro,nosuid shared:9 - cgroup2 cgroup rw\n")
        self.processes = root / "cgroup.procs"
        self.processes.write_bytes(f"1\n{os.getpid()}\n".encode())
        self.cpu = root / "cpu.max"
        self.cpu.write_bytes(b"100000 100000\n")
        self.tasks = root / "pids.max"
        self.tasks.write_bytes(b"80\n")
        self.memory = root / "memory.max"
        self.memory.write_bytes(b"402653184\n")
        self.swap = root / "memory.swap.max"

    def reject(self, path, values, role="radio"):
        original = path.read_bytes()
        for value in values:
            with self.subTest(control=path.name, value=value):
                path.write_bytes(value)
                with self.assertRaises(limits.LimitError):
                    limits.require_limits(role)
        path.unlink()
        with self.assertRaises(limits.LimitError):
            limits.require_limits(role)
        path.write_bytes(original)

    def test_roles_require_their_own_limits_and_only_worker_needs_swap_disabled(self):
        limits.require_limits("radio")
        self.cpu.write_bytes(b"50000 50000\n")
        self.swap.write_bytes(b"max\n")
        limits.require_limits("radio")
        self.swap.write_bytes(b"0\n")
        with self.assertRaisesRegex(limits.LimitError, "memory.max"):
            limits.require_limits("worker")
        self.memory.write_bytes(b"2147483648\n")
        limits.require_limits("worker")
        with self.assertRaisesRegex(limits.LimitError, "memory.max"):
            limits.require_limits("radio")
        self.reject(self.swap, [b"max\n", b"1\n", b"-1\n", b"", b"0\n0\n"], "worker")
        with self.assertRaises(ValueError):
            limits.require_limits("unrecognized")

    def test_missing_unlimited_malformed_or_mismatched_controls(self):
        self.reject(self.memory, [b"max\n", b"34359738368\n", b"4096\n", b"-1\n", b"\xff"])
        self.reject(self.tasks, [b"max\n", b"81\n", b"79\n", b"80 80\n", b""])
        self.reject(self.cpu, [b"max 100000\n", b"100000\n", b"400000 100000\n",
                               b"50000 100000\n", b"0 0\n", b"1 1\n", b"1000001 1000001\n",
                               b"-1 -1\n", b"100000 100000 extra\n", b"100000 100000\n\n"])

    def test_reject_host_paths_v1_other_groups_and_shadowed_controls(self):
        self.reject(self.membership, [b"0::/docker/id\n", b"1:cpu:/\n", b"1:name:/\n0::/\n"])
        self.reject(self.processes, [b"", f"{os.getpid()}0\n".encode()])
        mounts = self.mounts.read_bytes()
        self.reject(self.mounts, [b"", mounts + mounts, mounts.replace(b"cgroup2", b"cgroup"),
                                  mounts.replace(b"/ /sys", b"/ancestor /sys"),
                                  mounts + b"9 8 7:6 / /sys/fs/cgroup/cpu.max ro - tmpfs tmpfs rw\n"])


class StartupTests(unittest.TestCase):
    def test_recorder_blocks_before_opening_archive_or_creating_service(self):
        for mode, ai in (("hardware", False), ("hardware", True), ("demo", True)):
            config = Config(Path("/data"), "https://relay.invalid", mode=mode, ai=ai,
                            ip="10.0.0.5" if mode == "hardware" else "")
            with (self.subTest(mode=mode, ai=ai), patch("sys.argv", ["radio", "serve"]),
                  patch.dict(os.environ), patch("os.umask"),
                  patch.object(recorder, "environment", return_value=config),
                  patch.object(recorder, "require_limits", side_effect=limits.LimitError) as guard,
                  patch("radio.roots.validate_root") as opened, patch("radio.web.create_app") as service,
                  self.assertRaises(limits.LimitError)):
                recorder.main()
            guard.assert_called_once_with("radio")
            opened.assert_not_called()
            service.assert_not_called()

    def test_worker_blocks_before_access_to_job_files_or_models(self):
        with (patch.object(worker, "require_limits", side_effect=limits.LimitError("blocked")) as guard,
              patch.object(worker, "Worker") as created, self.assertRaisesRegex(SystemExit, "blocked")):
            worker.main()
        guard.assert_called_once_with("worker")
        created.assert_not_called()

    def test_recorder_only_container_does_not_require_cgroups(self):
        with (patch("sys.argv", ["radio", "serve"]), patch("os.umask"),
              patch.dict(os.environ, {"RADIO_CONTAINER": "1", "RADIO_ORIGIN": "https://relay.invalid"},
                         clear=True),
              patch.object(recorder, "require_limits") as guard,
              patch("radio.roots.validate_root", side_effect=ValueError("stop before binding")) as opened,
              self.assertRaisesRegex(ValueError, "stop before binding")):
            recorder.main()
        guard.assert_not_called()
        opened.assert_called_once_with(Path("/data"), "demo")

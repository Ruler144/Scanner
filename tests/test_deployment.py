"""Offline deployment guards. Docker execution is a separate opt-in exercise."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from radio.archive import Archive
from radio.model import Channel, Clip
from radio.roots import _mark, validate_root
from tools import deploy
from tools.deploy import BASE, PROJECT, distinct, settings
from tools.migrate_archive import copy_archive


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory())).resolve()
        for mode in BASE:
            self.configure(mode)
        self.demo = self.directory / "demo"
        self.hardware = self.directory / "hardware"

    def configure(self, mode, ai=False):
        path = self.directory / (".env." + mode + (".ai" if ai else ""))
        example = (PROJECT / (path.name + ".example")).read_text()
        for role in (("inbox", "results", "models") if ai else ("data",)):
            name = mode if role == "data" else mode + "-" + role
            directory = self.directory / name
            directory.mkdir(mode=0o700)
            old = "relay-demo" if mode == "demo" else "relay-production"
            if role != "data":
                old += "-" + role
            example = example.replace("/volume1/private/" + old, str(directory))
        path.write_text(example)

    def test_mode_marker_refuses_uninitialized_legacy_or_wrong_mode(self):
        with self.assertRaises(ValueError):
            validate_root(self.demo, "demo")
        (self.demo / "owner.hash").touch(mode=0o600)
        with self.assertRaises(ValueError):
            validate_root(self.demo, "demo", initialize=True)
        validate_root(self.hardware, "hardware", initialize=True)
        with self.assertRaises(ValueError):
            validate_root(self.hardware, "demo", initialize=True)
        (self.hardware / "demo").mkdir(mode=0o700)
        with self.assertRaises(ValueError):
            validate_root(self.hardware, "hardware")

    def test_queue_roles_are_distinct(self):
        _mark(self.demo, "demo", "inbox", True)
        for mode, role in (("hardware", "inbox"), ("demo", "results"), ("demo", "data")):
            with self.assertRaises(ValueError):
                _mark(self.demo, mode, role, True)
        (self.demo / ".relay-mode").chmod(0o644)
        with self.assertRaises(ValueError):
            _mark(self.demo, "demo", "inbox", True)

    def test_reject_overlapping_symlink_and_unsafe_directories(self):
        child = self.demo / "nested"
        child.mkdir(mode=0o700)
        alias = self.directory / "alias"
        alias.symlink_to(self.demo)
        for pair in [(self.demo, child), (child, self.demo), (alias, self.hardware),
                     (self.demo, self.demo), (self.hardware, alias / "nested")]:
            with self.assertRaises(ValueError):
                distinct(list(map(str, pair)))
        self.hardware.chmod(0o755)
        with self.assertRaises(ValueError):
            settings(self.directory, "demo", False)

    def test_ai_is_independent_and_mode_specific(self):
        for mode in BASE:
            values = settings(self.directory, mode, False)
            self.assertNotIn("AI_MODELS_DIR", values)
            self.assertEqual(values[mode.upper() + "_DATA_DIR"], str(self.directory / mode))
            self.configure(mode, ai=True)
            self.assertEqual(settings(self.directory, mode, True)["AI_MODE"], mode)
        (self.directory / "demo-models" / "owner.hash").touch()
        with self.assertRaises(ValueError):
            settings(self.directory, "demo", True)
        path = self.directory / ".env.hardware.ai"
        path.write_text(path.read_text().replace("hardware-inbox", "demo-inbox"))
        with self.assertRaises(ValueError):
            settings(self.directory, "hardware", True)

    def test_config_files_are_literals(self):
        path = self.directory / ".env.demo"
        original = path.read_text()
        for invalid in ("COMPOSE_FILE=unsafe", "DEMO_DATA_DIR=other", "RADIO_ORIGIN=$HOST"):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                path.write_text(original + invalid + "\n")
                settings(self.directory, "demo", False)

    def test_preflight_rejects_wildcard_publication_before_docker_up(self):
        valid = dict(NAS_LAN_IP="10.0.0.4", SCANNER_IP="10.0.0.5")
        deploy.validate_publication("hardware", valid)
        for changed in (dict(NAS_LAN_IP="0.0.0.0"), dict(NAS_LAN_IP="::"),
                        dict(NAS_LAN_IP="10.0.0.5"), dict(SCANNER_IP="127.0.0.1"),
                        dict(RTP_PORT="41002"), dict(RADIO_PORT="18766")):
            with self.subTest(changed), self.assertRaises(ValueError):
                deploy.validate_publication("hardware", valid | changed)
        with (patch.object(deploy, "settings", return_value=valid | dict(
                    NAS_LAN_IP="0.0.0.0", RADIO_FIREWALL_CONFIRMED="yes",
                    RADIO_CLEAR_ONLY_CONFIRMED="yes")),
              patch.object(deploy, "require_cgroups"),
              patch.object(subprocess, "run") as run,
              patch("sys.argv", ["deploy.py", "hardware", "up"]),
              self.assertRaises(ValueError)):
            deploy.main()
        run.assert_not_called()

    def test_missing_cgroup_driver_blocks_ai_and_hardware_start_only(self):
        for mode in BASE:
            self.configure(mode, ai=True)
        # Exercise only launcher decisions. No real engine or receiver here.
        simulated = self.directory / ".env.hardware"
        simulated.write_text(simulated.read_text().replace("_CONFIRMED=no", "_CONFIRMED=yes")
                             .replace("NAS_LAN_IP=", "NAS_LAN_IP=10.0.0.4")
                             .replace("SCANNER_IP=", "SCANNER_IP=10.0.0.5"))
        with (patch.object(deploy, "PROJECT", self.directory),
              patch.object(subprocess, "check_output", return_value="none\n") as info,
              patch.object(subprocess, "run") as run):
            for args in (["demo", "--ai", "up"], ["hardware", "up"], ["hardware", "--ai", "up"]):
                with patch("sys.argv", ["deploy.py", *args]), self.assertRaisesRegex(ValueError, "cgroup"):
                    deploy.main()
            run.assert_not_called()
            self.assertEqual(info.call_count, 3)
            with patch("sys.argv", ["deploy.py", "demo", "--ai", "down"]):
                deploy.main()
            with patch("sys.argv", ["deploy.py", "demo", "up"]):
                deploy.main()
            self.assertEqual(run.call_count, 3)
            self.assertEqual(info.call_count, 3)
            info.return_value = "systemd\n"
            with patch("sys.argv", ["deploy.py", "demo", "--ai", "up"]):
                deploy.main()
            self.assertEqual(run.call_count, 8)
            commands = [call.args[0] for call in run.call_args_list[3:]]
            for index, role in enumerate(("radio", "worker")):
                self.assertEqual(commands[index][-9:], [
                    "run", "--rm", "--no-deps", role, "python", "-B", "-m", "radio.limits", role])
            self.assertEqual(commands[2][-1], "radio.roots")
            self.assertEqual(commands[3][-4:], ["up", "-d", "--no-build", "radio"])
            self.assertEqual(commands[4][-4:], ["up", "-d", "--no-build", "worker"])

    def test_active_driver_with_ineffective_controls_stops_before_any_up(self):
        config = dict(NAS_LAN_IP="10.0.0.4", SCANNER_IP="10.0.0.5",
                      RADIO_FIREWALL_CONFIRMED="yes", RADIO_CLEAR_ONLY_CONFIRMED="yes")
        for mode, ai, denied in (("hardware", False, "radio"), ("demo", True, "radio"),
                                 ("demo", True, "worker"), ("hardware", True, "worker")):
            args = ["deploy.py", mode, *(["--ai"] if ai else []), "up"]
            probes = []

            def probe(cmd, **kwargs):
                self.assertTrue(kwargs["check"])
                self.assertEqual(cmd[-2], "radio.limits")
                self.assertNotIn("up", cmd)
                probes.append(cmd[-1])
                if probes[-1] == denied:
                    raise subprocess.CalledProcessError(1, cmd)

            with (self.subTest(args=args, denied=denied),
                  patch.object(deploy, "settings", return_value=config),
                  patch.object(subprocess, "check_output", return_value="cgroupfs\n"),
                  patch.object(subprocess, "run", side_effect=probe),
                  patch("sys.argv", args), self.assertRaises(subprocess.CalledProcessError)):
                deploy.main()
            self.assertEqual(probes, ["radio", "worker"] if denied == "worker" else ["radio"])

    def test_stopped_copy_preserves_source_index_metadata_and_permissions(self):
        old = self.directory / "legacy"
        old.mkdir(mode=0o700)
        (old / "owner.hash").write_bytes(b"legacy")
        for mode in BASE:
            new = self.directory / mode
            validate_root(new, mode, initialize=True)
            (new / "owner.hash").write_bytes(mode.encode())
            archive = Archive(old / mode, mode, 1 << 20, 0)
            try:
                key = archive.save(Clip(1700000000.25, Channel(name=mode), (), bytes(320)))
                archive.bookmark(key, True)
                original = archive.search()
                path = archive.path(key)
                with self.assertRaises(BlockingIOError):
                    copy_archive(old, new, mode)
            finally:
                archive.close()
            copy_archive(old, new, mode)
            validate_root(new, mode)
            restored = Archive(new / mode, mode, 1 << 20, 0)
            try:
                self.assertEqual(restored.search(), original)
                self.assertEqual(restored.path(key).read_bytes(), path.read_bytes())
                self.assertEqual(restored.path(key).stat().st_mode, path.stat().st_mode)
                self.assertEqual(restored.path(key).stat().st_mtime_ns, path.stat().st_mtime_ns)
                self.assertEqual((new / "owner.hash").read_bytes(), mode.encode())
            finally:
                restored.close()
            with self.assertRaises(ValueError):
                copy_archive(old, new, mode)
        self.assertEqual((old / "owner.hash").read_bytes(), b"legacy")

    def test_interrupted_migration_is_unservable(self):
        validate_root(self.hardware, "hardware", initialize=True)
        (self.hardware / "owner.hash").touch(mode=0o600)
        folder = self.demo / "hardware" / "archive"
        folder.mkdir(parents=True, mode=0o700)
        (folder / "index.sqlite3").symlink_to(self.hardware / "owner.hash")
        with self.assertRaises(ValueError):
            copy_archive(self.demo, self.hardware, "hardware")
        with self.assertRaises(ValueError):
            validate_root(self.hardware, "hardware")

    @unittest.skipUnless(shutil.which("docker"), "Compose CLI required for static rendering")
    def test_all_four_compose_configurations(self):
        docker = ["docker", "--host=unix:///var/run/docker.sock", "compose", "--env-file", "/dev/null"]
        if subprocess.run([*docker, "version"], capture_output=True).returncode:
            self.skipTest("Compose v2 required")
        for mode in BASE:
            self.configure(mode, ai=True)
            for ai in (False, True):
                with self.subTest(mode=mode, ai=ai):
                    env = {"PATH": os.environ["PATH"], **settings(self.directory, mode, ai)}
                    env.update(SCANNER_IP="192.168.50.11", NAS_LAN_IP="192.168.50.10")
                    cmd = [*docker, "-f", BASE[mode]]
                    if ai:
                        cmd += ["-f", "compose.ai.yaml", "--profile", "ai"]
                    raw = subprocess.check_output([*cmd, "config", "--format", "json"], cwd=PROJECT, env=env)
                    services = json.loads(raw)["services"]
                    app = services["radio"]
                    self.assertEqual(app["environment"]["RADIO_MODE"], mode)
                    self.assertEqual("worker" in services, ai)
                    self.assertEqual("RADIO_AI" in app["environment"], ai)
                    self.assertEqual(app["ports"][0]["host_ip"], "127.0.0.1")
                    self.assertEqual(app["ports"][0]["published"], "18765")
                    self.assertEqual(len(app["ports"]), 2 if mode == "hardware" else 1)
                    if mode == "hardware":
                        self.assertEqual(app["restart"], "no")
                        self.assertEqual(app["environment"]["RADIO_FIREWALL_CONFIRMED"], "no")
                        self.assertEqual(app["environment"]["RADIO_CLEAR_ONLY_CONFIRMED"], "no")
                        udp = app["ports"][1]
                        self.assertEqual((udp["protocol"], udp["host_ip"], udp["target"], udp["published"]),
                                         ("udp", env["NAS_LAN_IP"], 41000, "41000"))
                    binds = {v["target"]: v["source"] for v in app["volumes"]}
                    expected = {"/data": str(self.directory / mode)}
                    if ai:
                        expected.update({"/" + role: str(self.directory / f"{mode}-{role}")
                                         for role in ("inbox", "results")})
                        worker = services["worker"]
                        self.assertEqual(worker["network_mode"], "none")
                        self.assertFalse(worker.get("ports"))
                        self.assertEqual({v["target"]: v.get("read_only", False) for v in worker["volumes"]},
                                         {"/inbox": True, "/models": True, "/results": False})
                        self.assertEqual(worker["environment"]["RADIO_MODE"], mode)
                    self.assertEqual(binds, expected)
                    for service in services.values():
                        self.assertEqual(service["user"], "18765:18765")
                        self.assertTrue(service["read_only"])
                        self.assertEqual(service["cap_drop"], ["ALL"])
                        self.assertIn("no-new-privileges:true", service["security_opt"])

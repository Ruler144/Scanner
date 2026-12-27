"""The paste-in projects for the UGREEN Docker app. Nothing is started here."""
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

from radio.__main__ import wait_for_owner
from radio.config import Config, environment
from radio.egress import require_gate

PROJECT = Path(__file__).resolve().parents[1]
SANDBOX = ("user", "read_only", "init", "cap_drop", "security_opt", "tmpfs", "mem_limit",
           "cpus", "pids_limit", "stop_grace_period")


def render(path, **env):
    result = subprocess.run(["docker", "compose", "-f", str(PROJECT / path), "config", "--format", "json"],
                            env=os.environ | env, capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


class PasteInProjects(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.demo = render("nas/relay-demo.yaml")
        cls.scanner = render("nas/relay-scanner.yaml")

    def test_recorder_keeps_the_reviewed_sandbox(self):
        reviewed = render("compose.yaml", DEMO_DATA_DIR="/x", RADIO_ORIGIN="https://x.example")["services"]["radio"]
        for project in (self.demo, self.scanner):
            radio = project["services"]["radio"]
            for name in SANDBOX:
                self.assertEqual(radio.get(name), reviewed.get(name), name)
            self.assertNotIn("cap_add", radio)
            self.assertNotIn("ports", radio)

    def test_only_scanner_audio_is_published(self):
        for service in self.demo["services"].values():
            self.assertNotIn("ports", service)
        self.assertNotIn("ports", self.scanner["services"]["tailscale"])
        self.assertEqual(self.scanner["services"]["gate"]["ports"], [dict(
            mode="ingress", target=41000, published="41000", host_ip="192.168.1.10", protocol="udp")])

    def test_networks(self):
        for project in (self.demo, self.scanner):
            private = project["networks"]["private"]
            self.assertTrue(private["internal"])
            self.assertEqual(private["driver_opts"]["com.docker.network.bridge.gateway_mode_ipv4"], "isolated")
        self.assertEqual(list(self.demo["services"]["radio"]["networks"]), ["private"])
        self.assertEqual(self.scanner["services"]["radio"]["network_mode"], "service:gate")

    def test_no_container_has_wide_access(self):
        for project in (self.demo, self.scanner):
            for name, service in project["services"].items():
                self.assertEqual(service["cap_drop"], ["ALL"], name)
                self.assertEqual(service.get("cap_add", []), ["NET_ADMIN"] if name == "gate" else [])
                self.assertTrue(service["read_only"])
                self.assertFalse(service.get("privileged", False))
                self.assertNotEqual(service.get("network_mode"), "host")
                self.assertTrue(all(v["type"] == "volume" for v in service.get("volumes", [])))

    def test_modes_share_tailscale_but_never_recordings(self):
        self.assertEqual(self.demo["services"]["tailscale"], self.scanner["services"]["tailscale"])
        names = [project["volumes"][project["services"]["radio"]["volumes"][0]["source"]]["name"]
                 for project in (self.demo, self.scanner)]
        self.assertEqual(names, ["relay-demo-data", "relay-scanner-data"])

    def test_scanner_mode_needs_the_owners_statement(self):
        values = self.scanner["services"]["radio"]["environment"]
        values = {**values, "RADIO_ORIGIN": "https://relay.tail1234.ts.net"}
        with patch.dict(os.environ, values), self.assertRaisesRegex(ValueError, "clear-only"):
            environment()
        with patch.dict(os.environ, values | dict(RADIO_CLEAR_ONLY_CONFIRMED="yes")):
            self.assertEqual(environment().ip, "192.168.1.50")

    def test_placeholder_address_is_refused(self):
        with patch.dict(os.environ, self.demo["services"]["radio"]["environment"]), self.assertRaises(ValueError):
            environment()


class StartupGuards(unittest.TestCase):
    config = Config(Path("/data"), "https://relay.example", mode="hardware", ip="192.168.1.50")

    def gate(self, *results):
        with patch("socket.socket.sendto", side_effect=results) as send:
            require_gate(self.config, "192.168.1.10")
        return [call.args[1] for call in send.call_args_list]

    def test_gate_must_refuse_every_probe(self):
        refused = PermissionError()
        self.assertEqual(self.gate(refused, refused, refused),
                         [("192.0.2.1", 9), ("192.168.1.10", 9), ("192.168.1.50", 9)])
        for results in ((0,), (refused, 0), (refused, refused, 0), (OSError("Network is unreachable"),)):
            with self.subTest(results), self.assertRaisesRegex(RuntimeError, "not active"):
                self.gate(*results)

    def test_waits_until_the_owner_file_is_written(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        with patch("builtins.print") as shown:
            waiting = threading.Thread(target=wait_for_owner, args=(root,), daemon=True)
            waiting.start()
            for _ in range(100):  # until it has seen that no file exists
                if shown.called:
                    break
                time.sleep(.05)
            (root / "owner.hash").touch()
            time.sleep(1.2)
            self.assertTrue(waiting.is_alive())
            (root / "owner.hash").write_text("hash")
            waiting.join(5)
            self.assertFalse(waiting.is_alive())
            self.assertIn("python -m radio setup", shown.call_args_list[0].args[0])


if __name__ == "__main__":
    unittest.main()

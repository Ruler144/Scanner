"""Pure parts of the NAS setup tool. No Docker, firewall or root needed."""
from pathlib import Path
import os
import shutil
import socket
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import deploy, nas

ORIGIN = "https://my-nas.tail1234.ts.net:8443"


class FirewallTests(unittest.TestCase):
    def test_without_a_scanner_nothing_new_is_allowed(self):
        rules = nas.firewall_rules().splitlines()
        allowed = [r for r in rules if r.endswith("RETURN")]
        self.assertTrue(allowed and all("--ctstate ESTABLISHED" in r for r in allowed))
        self.assertIn("-A RELAY-FORWARD -j DROP", rules)
        self.assertIn("-A RELAY-INPUT -j DROP", rules)

    def test_only_the_scanner_and_reviewed_ports_are_added(self):
        closed = nas.firewall_rules().splitlines()
        rules = nas.firewall_rules("10.0.0.5", "10.0.0.4").splitlines()
        added = [r for r in rules if r not in closed]
        self.assertEqual(len(added), 3)
        for rule in added:
            self.assertIn("10.0.0.5/32", rule)
            self.assertIn("br-sds-radio", rule)
            self.assertNotIn("br-sds-demo", rule)
            self.assertLess(rules.index(rule), rules.index("-A RELAY-FORWARD -j DROP"))
        self.assertEqual(sorted(r.split("--dport ")[1].split()[0] for r in added), ["41000", "50536", "554"])

    def test_jumps_must_precede_rules_that_could_accept(self):
        wanted = [rule for chain, rule in nas.hooks("DOCKER-USER") if chain == "INPUT"]
        good = "\n".join(["-P INPUT ACCEPT", *(f"-A INPUT {r}" for r in wanted), "-A INPUT -j ACCEPT"])
        late = "\n".join(["-A INPUT -j ACCEPT", *(f"-A INPUT {r}" for r in wanted)])
        self.assertTrue(nas.hooked(good, "INPUT", wanted))
        for listing in (late, "", good.replace("br-sds-radio", "br-other")):
            self.assertFalse(nas.hooked(listing, "INPUT", wanted))


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        for mode in deploy.BASE:
            shutil.copy(deploy.PROJECT / f".env.{mode}.example", self.root)
        self.enterContext(patch.object(deploy, "PROJECT", self.root))
        self.base = self.root / "relay-data"

    def values(self, mode="hardware"):
        return deploy.read_settings(nas.env_path(mode), nas.allowed(mode))

    def test_new_settings_are_private_and_never_enable_hardware(self):
        nas.configure(self.base, ORIGIN, 50 * nas.GIB)
        values = self.values()
        self.assertEqual(values["HARDWARE_DATA_DIR"], str(self.base / "hardware"))
        self.assertEqual(values["RADIO_BUDGET_MIB"], "51200")
        self.assertEqual((values["SCANNER_IP"], values["RADIO_FIREWALL_CONFIRMED"],
                          values["RADIO_CLEAR_ONLY_CONFIRMED"]), ("", "no", "no"))
        self.assertEqual(self.values("demo")["RADIO_ORIGIN"], ORIGIN)
        self.assertEqual(nas.env_path("demo").stat().st_mode & 0o777, 0o600)

    def test_repeat_install_keeps_owner_choices_and_other_folders(self):
        nas.configure(self.base, ORIGIN, 2048)
        nas.update_env("hardware", {"RADIO_BUDGET_MIB": 9999, "SCANNER_IP": "10.0.0.5"})
        nas.configure(self.base, ORIGIN.replace("my-nas", "renamed"), 2048)
        self.assertEqual(self.values()["RADIO_BUDGET_MIB"], "9999")
        self.assertEqual(self.values()["SCANNER_IP"], "10.0.0.5")
        self.assertIn("renamed", self.values()["RADIO_ORIGIN"])
        with self.assertRaises(nas.Problem):
            nas.configure(self.root / "elsewhere", ORIGIN, 2048)

    def test_new_scanner_address_withdraws_both_confirmations(self):
        nas.configure(self.base, ORIGIN, 2048)
        nas.update_env("hardware", dict(RADIO_FIREWALL_CONFIRMED="yes", RADIO_CLEAR_ONLY_CONFIRMED="yes"))
        args = nas.argparse.Namespace(scanner_ip="10.0.0.5", nas_ip="10.0.0.4", budget_gib=None)
        with (patch.object(nas, "port_free", return_value=True), patch.object(nas, "running_mode", return_value=""),
              patch("builtins.print")):
            nas.scanner(args)
            self.assertEqual(self.values()["RADIO_FIREWALL_CONFIRMED"], "no")
            self.assertEqual(self.values()["RADIO_CLEAR_ONLY_CONFIRMED"], "no")
            self.assertEqual(nas.addresses(), ("10.0.0.5", "10.0.0.4"))
            for bad in ("8.8.8.8", "10.0.0.4", "scanner", "10.0.0.5\nX=1"):
                args.scanner_ip = bad
                with self.subTest(bad=bad), self.assertRaises(nas.Problem):
                    nas.scanner(args)


class HostTests(unittest.TestCase):
    def test_engine_and_budget_limits(self):
        for version, ready in (("29.6.2", True), ("28.0.0", True), ("27.5.1", False), ("", False)):
            self.assertEqual(nas.engine_ready(version), ready)
        self.assertEqual([nas.recommended_budget(n * 2**30) for n in (10, 200, 8000)], [2, 20, 50])

    def test_port_check_sees_listeners_but_not_recently_closed_connections(self):
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
            self.assertFalse(nas.port_free(socket.SOCK_STREAM, "127.0.0.1", port))
            client = socket.create_connection(("127.0.0.1", port))
            server.accept()[0].close()  # the server side keeps a TIME_WAIT entry
            client.close()
        self.assertTrue(nas.port_free(socket.SOCK_STREAM, "127.0.0.1", port))

    def test_files_other_users_could_change_are_reported(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        file = root / "tool.py"
        file.touch(mode=0o600)
        real = os.lstat

        def owned(path):
            info = list(real(path))
            info[4] = info[5] = 0
            return os.stat_result(info)

        with patch.object(Path, "lstat", owned):
            self.assertIsNone(nas.trusted_tree(root))
            file.chmod(0o666)
            self.assertEqual(nas.trusted_tree(root), file)


if __name__ == "__main__":
    unittest.main()

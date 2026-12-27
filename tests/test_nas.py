"""Pure parts of the NAS setup tool. No Docker, firewall or root needed."""
from pathlib import Path
import json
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

    def test_missing_hardware_file_explains_setup(self):
        with (patch.object(nas, "docker") as docker,
              self.assertRaisesRegex(nas.Problem, "installer.*nas.py scanner")):
            nas.start("hardware")
        docker.assert_not_called()

    def test_hardware_address_errors_are_actionable_before_any_side_effect(self):
        nas.configure(self.base, ORIGIN, 2048)
        for mode in deploy.BASE:
            (self.base / mode).mkdir(mode=0o700, parents=True)
        path = nas.env_path("hardware")
        template = path.read_text()
        effects = [self.enterContext(patch.object(nas, name)) for name in (
            "docker", "apply_firewall", "launch", "set_up_owner", "port_free", "prove_firewall")]
        effects.append(self.enterContext(patch.object(deploy, "require_cgroups")))
        effects.append(self.enterContext(patch.object(deploy, "compose_runner")))
        for name in ("SCANNER_IP", "NAS_LAN_IP"):
            for value in (None, "", " ", "scanner", "10.0.0.256", "10.0.0.0", "10.0.0.255",
                          "127.0.0.1", "0.0.0.0", "8.8.8.8", "169.254.1.1", "100.64.0.1",
                          "::1", "10.0.0.4"):
                with self.subTest(name=name, value=value):
                    other = "NAS_LAN_IP" if name == "SCANNER_IP" else "SCANNER_IP"
                    text = template.replace(other + "=\n", other + "=10.0.0.4\n")
                    path.write_text(text.replace(name + "=\n", "" if value is None else f"{name}={value}\n"))
                    with self.assertRaisesRegex(nas.Problem, "nas.py scanner --scanner-ip .* --nas-ip"):
                        nas.start("hardware")
        for effect in effects:
            effect.assert_not_called()

    def test_invalid_settings_and_confirmation_fields_do_not_stop_a_running_recorder(self):
        nas.configure(self.base, ORIGIN, 2048)
        for mode in deploy.BASE:
            (self.base / mode).mkdir(mode=0o700, parents=True)
        nas.update_env("hardware", dict(SCANNER_IP="192.168.1.10", NAS_LAN_IP="192.168.1.11"))
        path = nas.env_path("hardware")
        template = path.read_text()
        with patch.object(nas, "docker") as docker, patch.object(nas, "apply_firewall") as firewall:
            for key, val in (("RADIO_CLEAR_ONLY_CONFIRMED", None), ("RADIO_FIREWALL_CONFIRMED", "gate"),
                             ("RADIO_ORIGIN", "http://example.org"), ("RADIO_RESERVE_MIB", "-1"),
                             ("RETENTION_DAYS", "0"), ("PRE_ROLL_MS", "bad"), ("RADIO_ORIGIN", None)):
                with self.subTest(key=key):
                    path.write_text("\n".join(line if not line.startswith(key + "=") else
                                              "" if val is None else f"{key}={val}"
                                              for line in template.splitlines()))
                    with self.assertRaises(nas.Problem):
                        nas.start("hardware")
            docker.assert_not_called()
            firewall.assert_not_called()


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.items = {}
        self.stops = []
        self.stuck = False
        self.enterContext(patch.object(nas, "docker", side_effect=self.docker))
        self.enterContext(patch.object(nas.os, "geteuid", return_value=0))
        self.enterContext(patch.object(nas.os, "umask"))
        self.enterContext(patch.object(nas.sys, "argv", ["nas.py", "stop"]))
        self.message = self.enterContext(patch("builtins.print"))
        self.launch = self.enterContext(patch.object(nas, "launch"))
        self.settings = self.enterContext(patch.object(deploy, "settings", return_value=dict(
            NAS_LAN_IP="10.0.0.4", SCANNER_IP="10.0.0.5", RADIO_ORIGIN=ORIGIN,
            DEMO_DATA_DIR="/demo", HARDWARE_DATA_DIR="/hardware",
            AI_INBOX_DIR="/in", AI_RESULTS_DIR="/out", AI_MODELS_DIR="/models")))
        self.enterContext(patch.object(deploy, "compose_runner", side_effect=self.compose))

    def add(self, service, mode, status="running", project="sds-private", once=False, folder=None):
        key = f"{len(self.items)+1:064x}"
        labels = {"com.docker.compose.project": project, "com.docker.compose.service": service,
                  "com.docker.compose.oneoff": str(once),
                  "com.docker.compose.project.working_dir": str(folder or deploy.PROJECT)}
        self.items[key] = dict(Id=key, Config=dict(Labels=labels, Env=["RADIO_MODE=" + mode]),
                               State=dict(Status=status))
        return key

    def docker(self, command, *args):
        if command == "ps":
            self.assertIn("label=com.docker.compose.project=sds-private", args)
            self.assertIn("label=com.docker.compose.oneoff=False", args)
            return " ".join(self.items)
        if command == "inspect":
            return json.dumps(list(self.items.values()))
        self.assertEqual(command, "stop")
        self.stops.append(args)
        for key in args:
            self.items[key]["State"]["Status"] = "exited"

    def compose(self, mode, config, ai):
        def run(command, *services):
            self.assertEqual(command, "stop")
            self.stops.append((mode, ai, set(services)))
            for item in self.items.values():
                labels = item["Config"]["Labels"]
                if (not self.stuck and labels["com.docker.compose.service"] in services
                        and labels["com.docker.compose.project"] == "sds-private"
                        and labels["com.docker.compose.oneoff"] == "False"):
                    item["State"]["Status"] = "exited"
        return run, {}

    def test_stop_plain_ai_and_orphan_in_each_mode_is_scoped_and_repeatable(self):
        for mode in deploy.BASE:
            for names in (["radio"], ["radio", "worker"], ["worker"]):
                with self.subTest(mode=mode, names=names):
                    self.items.clear()
                    self.stops.clear()
                    for service in names:
                        self.add(service, mode)
                    if names == ["worker"]:
                        self.add("radio", mode, "exited")
                    for args in (dict(project="other"), dict(once=True)):
                        self.add("worker", mode, **args)
                    self.add("monitor", mode)
                    nas.main()
                    nas.main()
                    self.assertEqual(self.stops, [(mode, "worker" in names, set(names))])
                    self.launch.assert_not_called()

    def test_partial_start_mixed_modes_and_damaged_settings(self):
        self.add("radio", "demo", "restarting")
        self.add("worker", "hardware")
        nas.main()
        self.assertCountEqual(self.stops, [("demo", False, {"radio"}), ("hardware", True, {"worker"})])
        self.add("radio", "demo", "created")
        orphan = self.add("worker", "demo")
        self.add("worker", "demo", project="other")
        self.settings.side_effect = FileNotFoundError
        nas.main()
        self.assertEqual(self.stops[-1], (orphan,))
        self.settings.side_effect = None
        self.settings.return_value["AI_INBOX_DIR"] = ""
        next_worker = self.add("worker", "demo")
        nas.main()
        self.assertEqual(self.stops[-1], (next_worker,))

    def test_still_running_never_claims_success(self):
        self.stuck = True
        self.add("worker", "demo")
        with self.assertRaisesRegex(nas.Problem, "still running"):
            nas.main()
        self.message.assert_not_called()

    def test_ambiguous_ownership_is_refused(self):
        for extra in (dict(folder="/another/project"), dict()):
            self.items.clear()
            self.add("radio", "demo")
            self.add("radio", "hardware", **extra)
            with self.assertRaises(nas.Problem):
                nas.main()
            self.assertFalse(self.stops)

    def test_symlink_to_this_folder_is_the_same_owner(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        alias, dangling, other = root / "alias", root / "dangling", root / "other"
        alias.symlink_to(deploy.PROJECT)
        dangling.symlink_to(root / "missing")
        other.mkdir()
        self.add("radio", "demo", folder=alias)
        nas.main()
        self.assertEqual(self.stops, [("demo", False, {"radio"})])
        for folder in (dangling, other):
            self.items.clear()
            self.stops.clear()
            self.add("radio", "demo", folder=folder)
            with self.assertRaisesRegex(nas.Problem, "different folder"):
                nas.main()
            self.assertFalse(self.stops)

    def test_inactive_leftover_from_another_folder_does_not_strand_a_live_service(self):
        for status in ("created", "exited", "dead"):
            for ours in ("radio", "worker"):
                with self.subTest(status=status, ours=ours):
                    self.items.clear()
                    self.stops.clear()
                    self.add("worker" if ours == "radio" else "radio", "demo", status, folder="/another/project")
                    # Starting could replace the leftover, so it still refuses.
                    with self.assertRaisesRegex(nas.Problem, "different folder"):
                        nas.active_services()
                    self.add(ours, "demo")
                    nas.main()
                    self.assertEqual(self.stops, [("demo", ours == "worker", {ours})])
        for status in ("running", "restarting", "paused"):
            self.items.clear()
            self.stops.clear()
            self.add("radio", "demo", status, folder="/another/project")
            self.add("worker", "demo")
            with self.assertRaisesRegex(nas.Problem, "different folder"):
                nas.main()
            self.assertFalse(self.stops)

    def test_switch_or_disable_ai_stops_old_services_before_firewall(self):
        for source, target, names, ai in (
                ("demo", "hardware", ["radio", "worker"], True),
                ("hardware", "demo", ["radio", "worker"], False),
                ("demo", "demo", ["radio", "worker"], False),
                ("hardware", "hardware", ["worker"], True)):
            with self.subTest(source=source, target=target, names=names):
                self.items.clear()
                self.stops.clear()
                for service in names:
                    self.add(service, source)
                values = dict(RADIO_ORIGIN=ORIGIN)
                if target == "hardware":
                    values.update(SCANNER_IP="10.0.0.5", NAS_LAN_IP="10.0.0.4",
                                  RADIO_FIREWALL_CONFIRMED="no", RADIO_CLEAR_ONLY_CONFIRMED="no")

                def firewall(*pair):
                    self.assertFalse(nas.active_services())
                    self.assertEqual(pair, ("", "") if target == "demo" else ("10.0.0.5", "10.0.0.4"))
                    raise nas.Problem("end preflight test")

                with (patch.object(deploy, "read_settings", return_value=values),
                      patch.object(nas, "load", return_value=values),
                      patch.object(deploy, "require_cgroups"),
                      patch.object(nas, "port_free", return_value=True),
                      patch.object(nas, "apply_firewall", side_effect=firewall),
                      self.assertRaisesRegex(nas.Problem, "end preflight test")):
                    nas.start(target, ai)
                self.assertEqual(self.stops, [(source, True, set(names))])

    def test_obsolete_address_or_busy_audio_port_is_found_before_any_change(self):
        values = dict(RADIO_ORIGIN=ORIGIN, SCANNER_IP="10.0.0.5", NAS_LAN_IP="10.0.0.4",
                      RADIO_FIREWALL_CONFIRMED="no", RADIO_CLEAR_ONLY_CONFIRMED="no")
        conflict = "Another program uses UDP port"
        cases = (("demo", "", {0, nas.RTP_PORT}, "no longer an address"),
                 ("demo", "", {nas.RTP_PORT}, conflict),
                 ("hardware", "10.0.0.4", {0, nas.RTP_PORT}, "no longer an address"),
                 # Relay itself holds the port when restarting the same mode.
                 ("hardware", "10.0.0.4", {nas.RTP_PORT}, "reached the firewall"),
                 # A recorder on another address or port says nothing about this one.
                 ("hardware", "10.0.0.99", {nas.RTP_PORT}, conflict),
                 ("hardware", "10.0.0.99", (), "reached the firewall"),
                 ("hardware", "", {nas.RTP_PORT}, conflict))
        for running, bound, busy, message in cases:
            with self.subTest(running=running, bound=bound, busy=busy):
                self.items.clear()
                self.stops.clear()
                container = self.add("radio", running)
                ports = {f"{nas.RTP_PORT}/udp": [dict(HostIp=bound, HostPort=str(nas.RTP_PORT))]}
                self.items[container]["NetworkSettings"] = dict(Ports=ports if bound else {})
                with (patch.object(deploy, "read_settings", return_value=values),
                      patch.object(nas, "load", return_value=values),
                      patch.object(deploy, "require_cgroups"),
                      patch.object(nas, "port_free", side_effect=lambda kind, ip, port: port not in busy),
                      patch.object(nas, "apply_firewall", side_effect=nas.Problem("reached the firewall")) as firewall,
                      self.assertRaisesRegex(nas.Problem, message)):
                    nas.start("hardware")
                self.assertFalse(self.stops)
                self.assertEqual(firewall.called, message == "reached the firewall")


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

"""End-to-end rehearsal of tools/nas.py on a disposable x86-64 Docker host, as root.

A simulated scanner runs in its own network namespace and reaches the host over
a virtual cable, so Docker's port mapping and the real firewall rules are used.
Never run this on a NAS. It creates and deletes its own installation.
"""
import argparse
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import pty
import secrets
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import time

PROJECT = Path(__file__).resolve().parents[1]
ORIGIN = "https://relay.invalid:8443"
NAS, SCANNER, STRANGER = "10.77.0.1", "10.77.0.2", "10.77.0.3"
SPACE = "relay-sim"


def sh(*command, check=True):
    return subprocess.run(command, check=check, capture_output=True, text=True).stdout


def interactive(command, cwd, answers, timeout=900):
    """Drive the real prompts through a terminal. Answers follow their prompt."""
    pid, fd = pty.fork()
    if not pid:
        os.chdir(cwd)
        os.execvp(command[0], command)
    seen, pending, deadline = "", list(answers), time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not select.select([fd], [], [], 1)[0]:
            continue
        try:
            data = os.read(fd, 65536)
        except OSError:
            break
        if not data:
            break
        text = data.decode(errors="replace")
        print(text, end="", flush=True)
        seen += text
        while pending and pending[0][0] in seen:
            prompt, answer = pending.pop(0)
            seen = seen.partition(prompt)[2]
            time.sleep(.3)
            os.write(fd, answer.encode() + b"\n")
    else:
        raise AssertionError("Timed out")
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0, "Command failed"
    assert not pending, f"Never asked for {pending[0][0]}"


class Client:
    def __init__(self, password, connect=lambda: http.client.HTTPConnection("127.0.0.1", 18765, timeout=10)):
        self.connect = connect
        self.cookie = self.csrf = ""
        status, headers, body = self.request("login", dict(password=password))
        assert status == 200, status
        self.cookie = headers["Set-Cookie"].partition(";")[0]
        self.csrf = body["csrf"]

    def request(self, path, body=None):
        conn = self.connect()
        headers = {"Host": ORIGIN.removeprefix("https://"), "X-Forwarded-Proto": "https"}
        if self.cookie:
            headers["Cookie"] = self.cookie
        if body is not None:
            headers.update({"Origin": ORIGIN, "X-Console": "1", "Content-Type": "application/json"})
            if self.csrf:
                headers["X-CSRF-Token"] = self.csrf
        conn.request("GET" if body is None else "POST", "/api/" + path,
                     None if body is None else json.dumps(body), headers)
        response = conn.getresponse()
        raw = response.read()
        kind = response.headers.get("Content-Type", "")
        return response.status, response.headers, json.loads(raw) if "json" in kind else raw

    def get(self, path):
        status, _, body = self.request(path)
        assert status == 200, (path, status)
        return body


def wait(condition, seconds, text):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(1)
    raise AssertionError(text)


@contextmanager
def simulated_scanner(app, folder):
    """A scanner and a second device on a private LAN of their own."""
    sh("ip", "netns", "add", SPACE)
    sh("ip", "link", "add", "relay-nas", "type", "veth", "peer", "name", "relay-sds", "netns", SPACE)
    sh("ip", "addr", "add", NAS + "/24", "dev", "relay-nas")
    sh("ip", "link", "set", "relay-nas", "up")
    for address in (SCANNER, STRANGER):
        sh("ip", "-n", SPACE, "addr", "add", address + "/24", "dev", "relay-sds")
    sh("ip", "-n", SPACE, "link", "set", "relay-sds", "up")
    log = folder / "simulator.log"
    with log.open("w") as stream:
        simulator = subprocess.Popen(["ip", "netns", "exec", SPACE, sys.executable, "-B",
                                      str(app / "tools/sim_scanner.py"), SCANNER], stdout=stream, stderr=stream)
    try:
        wait(lambda: "READY" in log.read_text(), 10, "Simulator did not start")
        yield log
    finally:
        simulator.terminate()
        simulator.wait()
        print(log.read_text())


def stranger(code, *args):
    """Run Python as another device on the scanner's LAN."""
    return subprocess.run(["ip", "netns", "exec", SPACE, sys.executable, "-c", code, *map(str, args)]).returncode


SEND_AUDIO = ("import socket,sys; s=socket.socket(type=socket.SOCK_DGRAM); s.bind((sys.argv[1],0)); "
              "s.sendto(b'x'*172,(sys.argv[2],41000))")
REACHES = ("import socket,sys; s=socket.socket(); s.settimeout(2); "
           "sys.exit(s.connect_ex((sys.argv[1],int(sys.argv[2])))==0)")


def refused_audio():
    for line in sh("iptables", "-n", "-v", "-x", "-L", "RELAY-FORWARD").splitlines():
        if " DROP " in line:
            return int(line.split()[0])
    raise AssertionError("No final DROP rule")


def rehearse(app, volume, hardware):
    nas = [sys.executable, "-B", str(app / "tools/nas.py")]
    password, second = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    prompts = lambda value: [("New owner passphrase", value), ("Repeat passphrase", value)]
    interactive([*nas, "install", "--volume", str(volume), "--origin", ORIGIN], app, prompts(password))
    anonymous = http.client.HTTPConnection("127.0.0.1", 18765, timeout=5)
    anonymous.request("GET", "/api/status", headers={"Host": "relay.invalid:8443", "X-Forwarded-Proto": "https"})
    assert anonymous.getresponse().status == 401
    demo = Client(password)
    first = demo.get("status")["saved"]
    wait(lambda: demo.get("status")["saved"] > first, 40, "No new demo recording")
    call = demo.request("browse", dict(filters={}))[2]["items"][0]
    assert demo.get("audio/" + call["id"])[:4] == b"RIFF"
    print("PASS demo installed, login required, recording and playback work", flush=True)
    # A repeated install is the update path. It must keep the owner and recordings.
    interactive([*nas, "install", "--volume", str(volume), "--origin", ORIGIN], app, [])
    assert Client(password).get("audio/" + call["id"])[:4] == b"RIFF"
    print("PASS update keeps the owner and earlier recordings", flush=True)
    if not hardware:
        return

    with simulated_scanner(app, volume) as log:
        interactive([*nas, "scanner", "--scanner-ip", SCANNER, "--nas-ip", NAS], app, [])
        assert "CONNECTED" not in log.read_text()
        interactive([*nas, "start", "hardware"], app, prompts(second) + [("Type CLEAR ONLY", "CLEAR ONLY")])
        owner = Client(second)
        status = wait(lambda: (s := owner.get("status"))["saved"] >= 2 and s, 90, "No scanner recording")
        assert status["mode"] == "hardware" and status["online"] and not status["invalid"], status
        names = {item["name"] for item in owner.request("browse", dict(filters={}))[2]["items"]}
        assert names & {"North Dispatch", "East Patrol", "Creek Rescue"}, names
        print("PASS simulated scanner recorded through Docker and the firewall:", sorted(names), flush=True)
        before = refused_audio()
        assert stranger(SEND_AUDIO, STRANGER, NAS) == 0
        wait(lambda: refused_audio() > before, 5, "Another LAN device was not refused")
        for port in (18765, 8080):
            assert stranger(REACHES, NAS, port) == 0, f"LAN reached port {port}"
        # A separate process in the container lacks the app's own socket filter,
        # so only the firewall can stop it from reaching the rest of the LAN.
        before = refused_audio()
        sh("docker", "exec", "sds-private-radio-1", "python", "-c",
           "import socket,sys; s=socket.socket(); s.settimeout(2); "
           "sys.exit(s.connect_ex((sys.argv[1],554))==0)", STRANGER)
        assert refused_audio() > before, "Container traffic to another LAN device was not refused"
        print("PASS other LAN devices cannot send audio or open the web page", flush=True)
        interactive([*nas, "stop"], app, [])
        wait(lambda: "TEARDOWN" in log.read_text(), 5, "Scanner session was not released")
        print("PASS scanner session released on stop", flush=True)


def clean():
    sh("docker", "compose", "-p", "sds-private", "down", check=False)
    for tool, forward in (("iptables", "DOCKER-USER"), ("ip6tables", "FORWARD")):
        for chain in (forward, "INPUT"):
            for line in sh(tool, "-S", chain, check=False).splitlines():
                if "-j RELAY-" in line:
                    sh(tool, "-D", *line.split()[1:], check=False)
        for chain in ("RELAY-FORWARD", "RELAY-INPUT"):
            sh(tool, "-F", chain, check=False)
            sh(tool, "-X", chain, check=False)
    sh("ip", "link", "del", "relay-nas", check=False)
    sh("ip", "netns", "del", SPACE, check=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable-host", action="store_true", required=True)
    parser.add_argument("--demo-only", action="store_true", help="for hosts without cgroup v2")
    args = parser.parse_args()
    if os.geteuid():
        raise SystemExit("Run as root")
    if sh("docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=sds-private"):
        raise SystemExit("A Relay installation exists here. Refusing to touch it.")
    with tempfile.TemporaryDirectory(prefix="relay-rehearsal-", dir="/opt") as place:
        root = Path(place)
        app, volume = root / "app", root / "volume"
        # Only committed or listed files, so no private .env can be copied.
        names = subprocess.check_output(["git", "-c", f"safe.directory={PROJECT}", "ls-files", "-co",
                                         "--exclude-standard"], cwd=PROJECT, text=True).splitlines()
        for name in names:
            (app / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(PROJECT / name, app / name)
        # As in docs/ugreen.md. Inherited ACLs on the parent can override the umask.
        sh("chmod", "-R", "go-w", str(app))
        volume.mkdir()
        try:
            rehearse(app, volume, not args.demo_only)
        finally:
            clean()
    print("All NAS rehearsal checks passed.")


if __name__ == "__main__":
    main()

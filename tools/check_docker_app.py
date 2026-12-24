"""Rehearse the paste-in projects in nas/ on a disposable x86-64 Docker host, as root.

Only steps that the UGREEN Docker app offers are used: paste and deploy a project,
read a log, and open a container's terminal. The scanner is simulated on a private
LAN of its own. Never run this on a NAS. It creates and deletes its own volumes.
"""
import argparse
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile

from tools.check_nas import (NAS, ORIGIN, PROJECT, REACHES, SCANNER, SEND_AUDIO, SPACE, STRANGER, Client,
                             interactive, sh, simulated_scanner, stranger, wait)

IMAGE = "ghcr.io/ruler144/scanner:1"
ADDRESS = "https://relay.YOUR-TAILNET.ts.net"
VOLUMES = ("relay-demo-data", "relay-scanner-data", "relay-tailscale")


def paste(name, folder, **changes):
    """The published file with only the lines the guide says to change, using this checkout's image."""
    text = (PROJECT / "nas" / name).read_text()
    for old, new in {ADDRESS: ORIGIN, "pull_policy: always": "pull_policy: never", **changes}.items():
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    file = folder / name
    file.write_text(text)
    return ["docker", "compose", "-f", str(file)]


def deploy(project):
    subprocess.run([*project, "up", "-d", "--remove-orphans"], check=True)


def logs(service):
    result = subprocess.run(["docker", "logs", f"relay-{service}-1"], capture_output=True, text=True)
    return result.stdout + result.stderr


def inside(service, *command):
    return subprocess.run(["docker", "exec", f"relay-{service}-1", *command], capture_output=True).returncode


def web(service):
    """Connect as the Tailscale container does. The host has no route to Relay."""
    def connect():
        details = json.loads(sh("docker", "inspect", "relay-tailscale-1", f"relay-{service}-1"))
        address = details[1]["NetworkSettings"]["Networks"]["relay_private"]["IPAddress"]
        home = os.open("/proc/self/ns/net", os.O_RDONLY)
        there = os.open(f"/proc/{details[0]['State']['Pid']}/ns/net", os.O_RDONLY)
        conn = http.client.HTTPConnection(address, 8080, timeout=10)
        try:
            os.setns(there)
            conn.connect()
        finally:
            os.setns(home)
            os.close(there)
            os.close(home)
        return conn
    return connect


def answers(connect):
    try:
        conn = connect()
        conn.request("GET", "/", headers={"Host": ORIGIN.removeprefix("https://"), "X-Forwarded-Proto": "https"})
        return conn.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False


def set_up_owner(connect):
    wait(lambda: "python -m radio setup" in logs("radio"), 30, "Relay did not ask for an owner")
    assert not answers(connect), "The web page opened without an owner"
    password = secrets.token_urlsafe(24)
    interactive(["docker", "exec", "-it", "relay-radio-1", "python", "-m", "radio", "setup"], PROJECT,
                [("New owner passphrase", password), ("Repeat passphrase", password)], timeout=30)
    wait(lambda: answers(connect), 30, "Relay did not start after setup")
    return password


def published():
    found = {}
    for name in sh("docker", "ps", "--filter", "label=com.docker.compose.project=relay", "--format", "{{.Names}}").split():
        ports = json.loads(sh("docker", "inspect", name))[0]["HostConfig"]["PortBindings"]
        found.update({port: [b["HostIp"] for b in bindings] for port, bindings in ports.items()})
    return found


def check_tailscale(online):
    # Its web proxy finds Relay by name. 403 or similar is Relay refusing a wrong Host.
    script = "wget -q -T 5 -O /dev/null http://relay-web:8080/ 2>&1 || true"
    reply = sh("docker", "exec", "relay-tailscale-1", "sh", "-c", script)
    assert "server returned error" in reply, reply
    if online:
        wait(lambda: "https://login.tailscale.com/a/" in logs("tailscale"), 60, "No login link in the log")
        print("PASS the Tailscale login link appears in the container log", flush=True)


def rehearse_demo(folder, online):
    project = paste("relay-demo.yaml", folder)
    deploy(project)
    connect = web("radio")
    password = set_up_owner(connect)
    assert not published(), "The demo opened a NAS port"
    owner = Client(password, connect)
    first = owner.get("status")["saved"]
    wait(lambda: owner.get("status")["saved"] > first, 40, "No new demo recording")
    call = owner.request("browse", dict(filters={}))[2]["items"][0]
    assert owner.get("audio/" + call["id"])[:4] == b"RIFF"
    check_tailscale(online)
    print("PASS demo installed without a shell, login required, recording and playback work", flush=True)
    # A process without the app's own filter still has no way out of the network.
    with socket.create_server(("0.0.0.0", 0)) as listener:
        gateways = [c["Gateway"] for name in ("bridge", "relay_outside")
                    for c in json.loads(sh("docker", "network", "inspect", name))[0]["IPAM"]["Config"]]
        for address in gateways:
            code = inside("radio", "python", "-c", REACHES, address, str(listener.getsockname()[1]))
            assert code == 0, f"Relay reached the NAS at {address}"
    assert sh("docker", "exec", "relay-radio-1", "cat", "/proc/net/route").count("\n") == 2, "Unexpected route"
    print("PASS the demo cannot reach the NAS or any other network", flush=True)
    sh(*project, "down")
    deploy(project)
    wait(lambda: answers(connect), 30, "Relay did not return after an update")
    assert Client(password, connect).get("audio/" + call["id"])[:4] == b"RIFF"
    print("PASS deleting and deploying the project again keeps the owner and recordings", flush=True)


def rehearse_scanner(folder):
    edits = {"&scanner 192.168.1.50": "&scanner " + SCANNER, "&nas 192.168.1.10": "&nas " + NAS}
    with simulated_scanner(PROJECT, folder) as log:
        deploy(paste("relay-scanner.yaml", folder, **edits))
        wait(lambda: "clear-only" in logs("radio"), 30, "Relay did not ask for the clear-only statement")
        assert "CONNECTED" not in log.read_text()
        project = paste("relay-scanner.yaml", folder, **edits, **{'&clear "no"': '&clear "yes"'})
        deploy(project)
        connect = web("gate")
        password = set_up_owner(connect)
        owner = Client(password, connect)
        status = wait(lambda: (s := owner.get("status"))["saved"] >= 2 and s, 90, "No scanner recording")
        assert status["mode"] == "hardware" and status["online"] and not status["invalid"], status
        print("PASS simulated scanner recorded through the gate", flush=True)

        assert published() == {"41000/udp": [NAS]}, published()

        def refused(chain):
            listing = sh("docker", "exec", "relay-gate-1", "iptables-nft", "-nvxL", chain)
            return int(listing.split("policy DROP ")[1].split()[0])
        before = refused("INPUT")
        assert stranger(SEND_AUDIO, STRANGER, NAS) == 0
        wait(lambda: refused("INPUT") > before, 5, "Another LAN device was not refused")
        assert stranger(REACHES, NAS, 8080) == 0, "The LAN reached the web page"
        before = refused("OUTPUT")
        for address in (STRANGER, NAS):
            assert inside("radio", "python", "-c", REACHES, address, "554") == 0
        assert refused("OUTPUT") > before
        status = sh("docker", "exec", "relay-radio-1", "cat", "/proc/self/status")
        assert "CapEff:\t0000000000000000" in status and "CapBnd:\t0000000000000000" in status
        print("PASS other devices are refused both ways, and Relay cannot change the firewall", flush=True)

        saved = owner.get("status")["saved"]
        sh("docker", "stop", "relay-radio-1")
        wait(lambda: "TEARDOWN" in log.read_text(), 5, "Scanner session was not released")
        sh("docker", "exec", "relay-gate-1", "iptables-nft", "-P", "OUTPUT", "ACCEPT")
        connected = log.read_text().count("CONNECTED")
        sh("docker", "start", "relay-radio-1")
        wait(lambda: "firewall is not active" in logs("radio"), 20, "Relay started without its firewall")
        assert log.read_text().count("CONNECTED") == connected
        sh("docker", "stop", "relay-radio-1")
        sh("docker", "restart", "relay-gate-1")
        sh("docker", "start", "relay-radio-1")
        wait(lambda: answers(connect), 30, "Relay did not return")
        owner = Client(password, connect)
        wait(lambda: owner.get("status")["online"], 60, "The scanner did not reconnect")
        assert saved
        print("PASS session released on stop, and no start without the firewall", flush=True)
        sh(*project, "down")


def clean():
    for name in sh("docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=relay").split():
        sh("docker", "rm", "-f", name)
    for name in ("relay_private", "relay_outside", "relay_scanner"):
        sh("docker", "network", "rm", name, check=False)
    sh("docker", "volume", "rm", *VOLUMES, check=False)
    sh("ip", "link", "del", "relay-nas", check=False)
    sh("ip", "netns", "del", SPACE, check=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable-host", action="store_true", required=True)
    parser.add_argument("--offline", action="store_true", help="skip the login link from Tailscale's server")
    args = parser.parse_args()
    if os.geteuid():
        raise SystemExit("Run as root")
    volumes = sh("docker", "volume", "ls", "--format", "{{.Name}}").split()
    if (sh("docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=relay")
            or set(VOLUMES) & set(volumes)):
        raise SystemExit("A Relay installation exists here. Refusing to touch it.")
    sh("docker", "tag", "sds-private:1-local", IMAGE)
    try:
        with tempfile.TemporaryDirectory(prefix="relay-app-") as place:
            rehearse_demo(Path(place), not args.offline)
            rehearse_scanner(Path(place))
    except BaseException:
        for service in ("gate", "radio", "tailscale"):
            print(f"---- {service}\n{logs(service)[-3000:]}")
        raise
    finally:
        clean()
    print("All Docker app rehearsal checks passed.")


if __name__ == "__main__":
    main()

"""Guided setup for one UGREEN NAS (UGOS Pro, x86-64). Run on the NAS as root.

Everything stays inside one new data directory and this project's own containers
and firewall chains. Hardware mode is never enabled by installing.
"""
import argparse
import grp
import http.client
import ipaddress
import json
import os
from pathlib import Path
import platform
import pwd
import re
import shutil
import socket
import stat
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from radio.config import Config, recording_config, validate_ip
from tools import deploy

UID = 18765
WEB_PORT = 18765
RTP_PORT = 41000
DOCKER = ["docker", "--host=unix:///var/run/docker.sock"]
BRIDGES = {"demo": "br-sds-demo", "hardware": "br-sds-radio"}
IMAGE = "sds-private:1-local"
NETWORK_FILESYSTEMS = ("nfs", "cifs", "smb", "fuse", "9p", "sshfs", "ceph")
GIB = 1024  # settings are in MiB


class Problem(Exception):
    """An explained stop. The message is shown to the owner."""


def output(*command):
    try:
        return subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip()
    except FileNotFoundError:
        raise Problem(f"The command {command[0]} is not available on this host.") from None
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or "").strip().splitlines()
        raise Problem(f"{command[0]} failed. {detail[-1] if detail else ''}") from None


def docker(*args):
    return output(*DOCKER, *args)


# ---- Host checks. Nothing here changes the NAS. ----

def engine_ready(version):
    """Before 28, ports published on localhost could be reached from the same LAN."""
    major = re.match(r"([0-9]+)\.", version)
    return bool(major) and int(major[1]) >= 28


def trusted_tree(project):
    """Files run as root must not be replaceable by other NAS users."""
    for path in (project, *project.rglob("*")):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            continue
        if info.st_uid != 0 or info.st_mode & 0o002 or (info.st_mode & 0o020 and info.st_gid != 0):
            return path
    return None


PROJECT_NAME = "sds-private"
SCANNER_HELP = ("Configure both addresses with sudo python3 tools/nas.py scanner "
                "--scanner-ip SCANNER_IP --nas-ip NAS_IP")


def same_folder(path):
    """Compose records the path as typed, which can be a symlink to this folder."""
    try:
        return bool(path) and os.path.samefile(path, deploy.PROJECT)
    except OSError:
        return False


def active_services(*, stopping=False):
    """Return live recorder/worker IDs and modes, excluding setup and probe runs.

    Starting can replace an exited container, so its owner matters too. A stop
    does not touch one, so a leftover must not keep a live service running.
    """
    ids = docker("ps", "--all", "--quiet", "--no-trunc",
                 "--filter", f"label=com.docker.compose.project={PROJECT_NAME}",
                 "--filter", "label=com.docker.compose.oneoff=False").split()
    if not ids:
        return {}
    services = {}
    for item in json.loads(docker("inspect", "--type", "container", *ids)):
        config = item["Config"]
        labels = config["Labels"]
        service = labels.get("com.docker.compose.service")
        if (labels.get("com.docker.compose.project") != PROJECT_NAME
                or labels.get("com.docker.compose.oneoff") != "False"
                or service not in ("radio", "worker")):
            continue
        inactive = item["State"]["Status"] in ("created", "exited", "dead")
        if stopping and inactive:
            continue
        # Compose selects by project and service. A colliding project name
        # from another checkout must never authorize a stop or a replacement.
        if not same_folder(labels.get("com.docker.compose.project.working_dir")):
            raise Problem("A different folder owns the sds-private project. Check Docker before continuing.")
        if inactive:
            continue
        modes = [v.partition("=")[2] for v in config["Env"] if v.startswith("RADIO_MODE=")]
        if len(modes) != 1 or modes[0] not in deploy.BASE or service in services:
            raise Problem("Ambiguous Relay service or mode. Inspect the sds-private project.")
        services[service] = (modes[0], item["Id"])
    return services


def running_mode():
    return active_services().get("radio", ("", ""))[0]


def stop():
    """Stop only Relay services, respecting their own configured grace periods."""
    active = active_services(stopping=True)
    for mode in deploy.BASE:
        names = [name for name, (owner, _) in active.items() if owner == mode]
        if not names:
            continue
        ai = "worker" in names
        try:
            config = deploy.settings(deploy.PROJECT, mode, ai, verify=False)
            deploy.validate_publication(mode, config)
            required = ["RADIO_ORIGIN", mode.upper() + "_DATA_DIR"]
            if ai:
                required.extend(["AI_INBOX_DIR", "AI_RESULTS_DIR", "AI_MODELS_DIR"])
            if not all(config.get(key) for key in required):
                raise ValueError("Incomplete Compose settings")
        except (KeyError, ValueError, OSError):
            # Missing configuration must not strand an orphan. Docker uses
            # each container's StopTimeout when no override is supplied.
            docker("stop", *(active[name][1] for name in names))
        else:
            run, _ = deploy.compose_runner(mode, config, ai)
            run("stop", *names)
    if active_services(stopping=True):
        raise Problem("Relay is still running. Check radio and worker in the sds-private project.")


def receives_on(container, address):
    """Whether this container itself publishes the audio port on that address."""
    item = next(item for item in json.loads(docker("inspect", "--type", "container", container))
                if item["Id"] == container)
    ports = (item.get("NetworkSettings") or {}).get("Ports") or {}
    return any((bound.get("HostIp"), bound.get("HostPort")) == (address, str(RTP_PORT))
               for bound in ports.get(f"{RTP_PORT}/udp") or ())


def port_free(kind, address, port):
    with socket.socket(socket.AF_INET, kind) as sock:
        if kind == socket.SOCK_STREAM:
            # Ignore closed connections from a Relay stopped a moment ago.
            # Linux still refuses the address while anything listens on it.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((address, port))
        except OSError:
            return False
    return True


def reserved(lookup, number):
    try:
        return lookup(number)[0]
    except KeyError:
        return ""


def check(volume):
    """Return (level, text) pairs. FAIL stops an install. WARN blocks hardware mode only."""
    results = []

    def report(ok, good, bad, level="FAIL"):
        results.append(("OK", good) if ok else (level, bad))

    report(platform.machine() == "x86_64", "64-bit Intel or AMD processor",
           "This build supports x86-64 processors only, such as the DXP4800 Plus.")
    path = trusted_tree(deploy.PROJECT)
    report(path is None, "Project files are controlled by the administrator",
           f"Other users could change {path}. Repeat step 2 of docs/ugreen.md, including chmod.")
    version = docker("version", "--format", "{{.Server.Version}}")
    report(engine_ready(version), f"Docker Engine {version}",
           f"Docker Engine {version} is too old. Update UGOS and its Docker app to version 28 or newer.")
    compose = output("docker", "compose", "version", "--short").lstrip("v")
    report(int(compose.split(".")[0]) >= 2, f"Docker Compose {compose}", "Docker Compose v2 or newer is required.")
    driver, group = docker("info", "--format", "{{.CgroupDriver}} {{.CgroupVersion}}").split()
    report(driver != "none" and group == "2", "Resource limits use cgroup v2",
           f"This host uses cgroup v{group} ({driver}). The demo works, but the real scanner and "
           "transcription stay blocked because their limits cannot be verified.", "WARN")
    rules = subprocess.run(["iptables", "-w", "5", "-n", "-L", "DOCKER-USER"], capture_output=True)
    report(rules.returncode == 0, "Docker firewall chain found",
           "Docker's DOCKER-USER firewall chain was not found. Relay cannot be isolated here.")
    for lookup, kind in ((pwd.getpwuid, "User"), (grp.getgrgid, "Group")):
        name = reserved(lookup, UID)
        report(not name, f"{kind} ID {UID} is unused", f"{kind} ID {UID} already belongs to {name}.")
    active = running_mode()
    report(active or port_free(socket.SOCK_STREAM, "127.0.0.1", WEB_PORT), f"Web port {WEB_PORT} available",
           f"Another program uses TCP port {WEB_PORT}.")
    report(active == "hardware" or port_free(socket.SOCK_DGRAM, "0.0.0.0", RTP_PORT),
           f"Audio port {RTP_PORT} available", f"Another program uses UDP port {RTP_PORT}.")
    if not volume.is_dir() or volume.resolve() != volume:
        results.append(("FAIL", f"{volume} is not a storage volume on this NAS."))
        return results
    kind = output("stat", "-f", "-c", "%T", str(volume))
    report(not kind.startswith(NETWORK_FILESYSTEMS), f"{volume} is local storage ({kind})",
           f"{volume} is network storage ({kind}). Choose a local volume.")
    free = shutil.disk_usage(volume).free / 2**30
    report(free >= 10, f"{free:.0f} GiB free on {volume}", f"Only {free:.1f} GiB free on {volume}. Free at least 10 GiB.")
    return results


def show_checks(volume):
    results = check(volume)
    for level, text in results:
        print(f"  [{level:4}] {text}")
    if any(level == "FAIL" for level, _ in results):
        raise Problem("Fix the FAIL lines above, then run this command again. Nothing was changed.")


# ---- Private folders and settings ----

def private_folder(path, uid, mode):
    if not os.path.lexists(path):
        path.mkdir(mode=0o700)
        os.chown(path, uid, uid)
        path.chmod(mode)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or stat.S_IMODE(info.st_mode) != mode:
        raise Problem(f"{path} already exists with other permissions. Relay will not change it.")


def write_new(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def env_path(mode):
    return deploy.PROJECT / f".env.{mode}"


def allowed(mode):
    names = deploy.COMMON | {mode.upper() + "_DATA_DIR"}
    return names | deploy.HARDWARE if mode == "hardware" else names


def update_env(mode, changes):
    """Replace known values and keep the owner's comments and other lines."""
    path = env_path(mode)
    if not changes.keys() <= deploy.read_settings(path, allowed(mode)).keys():
        raise Problem(f"{path.name} is missing settings. Compare it with {path.name}.example.")
    lines = []
    for line in path.read_text().splitlines():
        name = line.partition("=")[0]
        lines.append(f"{name}={changes[name]}" if name in changes else line)
    temporary = path.with_name(path.name + ".new")
    temporary.unlink(missing_ok=True)
    write_new(temporary, "\n".join(lines) + "\n")
    os.replace(temporary, path)


def configure(base, origin, budget):
    for mode in deploy.BASE:
        folder = str(base / mode)
        if os.path.lexists(env_path(mode)):
            values = deploy.read_settings(env_path(mode), allowed(mode))
            if values.get(mode.upper() + "_DATA_DIR") != folder:
                raise Problem(f"{env_path(mode).name} uses a different data folder. Check it before continuing.")
            if values.get("RADIO_ORIGIN") != origin:
                update_env(mode, {"RADIO_ORIGIN": origin})
            continue
        text = (deploy.PROJECT / f".env.{mode}.example").read_text()
        write_new(env_path(mode), text)
        changes = {mode.upper() + "_DATA_DIR": folder, "RADIO_ORIGIN": origin}
        if mode == "hardware":
            changes["RADIO_BUDGET_MIB"] = budget
        update_env(mode, changes)


# ---- Firewall. Only chains named RELAY-* are ever rewritten. ----

def firewall_rules(scanner="", nas=""):
    """iptables-restore input. Without addresses, both bridges are fully closed."""
    lines = ["*filter", ":RELAY-FORWARD - [0:0]", ":RELAY-INPUT - [0:0]",
             # Replies only. RELATED could admit helper-negotiated ports.
             "-A RELAY-FORWARD -m conntrack --ctstate ESTABLISHED -j RETURN"]
    if scanner:
        bridge = BRIDGES["hardware"]
        lines += [
            f"-A RELAY-FORWARD -i {bridge} -d {scanner}/32 -p tcp --dport 554 -j RETURN",
            f"-A RELAY-FORWARD -i {bridge} -d {scanner}/32 -p udp --dport 50536 -j RETURN",
            # Match the address before Docker's translation as well, so a direct
            # route to the container address cannot bypass the published port.
            f"-A RELAY-FORWARD -o {bridge} -s {scanner}/32 -p udp --dport {RTP_PORT}"
            f" -m conntrack --ctorigdst {nas}/32 --ctorigdstport {RTP_PORT} -j RETURN",
        ]
    return "\n".join(lines + [
        "-A RELAY-FORWARD -j DROP",
        # The bridge gateway is the NAS itself. Allow only replies to the local
        # web proxy, never connections from the container to NAS services.
        "-A RELAY-INPUT -m conntrack --ctstate ESTABLISHED -j RETURN",
        "-A RELAY-INPUT -j DROP", "COMMIT", ""])


def hooks(forward):
    rules = []
    for bridge in BRIDGES.values():
        rules += [(forward, f"-i {bridge} -j RELAY-FORWARD"), (forward, f"-o {bridge} -j RELAY-FORWARD"),
                  ("INPUT", f"-i {bridge} -j RELAY-INPUT")]
    return rules


def hooked(listing, chain, wanted):
    """Our jumps must come before every other rule that could accept the traffic."""
    rules = [line.split(" ", 2)[2] for line in listing.splitlines() if line.startswith(f"-A {chain} ")]
    first = next((i for i, rule in enumerate(rules) if "-j RELAY-" not in rule), len(rules))
    return set(wanted) <= set(rules[:first])


def apply_firewall(scanner="", nas=""):
    families = [("iptables", "DOCKER-USER", firewall_rules(scanner, nas))]
    if Path("/proc/net/if_inet6").exists():
        # Relay uses IPv4 only. Close the same bridges for IPv6.
        families.append(("ip6tables", "FORWARD", firewall_rules()))
    for tool, forward, rules in families:
        result = subprocess.run([tool + "-restore", "-w", "5", "--noflush"], input=rules,
                                text=True, capture_output=True)
        if result.returncode:
            raise Problem(f"{tool} refused the rules. Relay was not started.")
        for chain in (forward, "INPUT"):
            wanted = [rule for name, rule in hooks(forward) if name == chain]
            if hooked(output(tool, "-w", "5", "-S", chain), chain, wanted):
                continue
            for rule in wanted:
                output(tool, "-w", "5", "-I", chain, "1", *rule.split())
            if not hooked(output(tool, "-w", "5", "-S", chain), chain, wanted):
                raise Problem(f"The {chain} firewall rules could not be verified. Relay was not started.")


def dropped():
    """Packets refused by the final rule of RELAY-INPUT."""
    listing = output("iptables", "-w", "5", "-n", "-v", "-x", "-L", "RELAY-INPUT")
    return sum(int(line.split()[0]) for line in listing.splitlines() if " DROP " in line)


PROBE = """import socket, sys
s = socket.socket()
s.settimeout(3)
sys.exit(s.connect_ex((sys.argv[1], int(sys.argv[2]))) == 0)"""


def prove_firewall(mode, run):
    """Try to reach a real listener on the NAS from Relay's own network."""
    with socket.socket() as listener:
        listener.bind(("0.0.0.0", 0))
        listener.listen()
        port = str(listener.getsockname()[1])
        before = dropped()
        run("up", "--no-start", "--no-build", "radio")
        gateway = json.loads(docker("network", "inspect", f"sds-private_{mode}"))[0]["IPAM"]["Config"][0]["Gateway"]
        with socket.create_connection(("127.0.0.1", int(port)), timeout=3):
            pass  # the target really is listening
        try:
            run("run", "--rm", "--no-deps", "--entrypoint", "python", "radio", "-I", "-c", PROBE, gateway, port)
        except subprocess.CalledProcessError:
            raise Problem("Firewall test failed. The container could reach the NAS. Relay was not started.") from None
        if dropped() <= before:
            raise Problem("Firewall test was inconclusive. No refused packet was counted. Relay was not started.")


# ---- Commands ----

def load(mode, ai=False):
    config = deploy.settings(deploy.PROJECT, mode, ai)
    deploy.validate_publication(mode, config)
    return config


def addresses():
    values = deploy.read_settings(env_path("hardware"), allowed("hardware"))
    if not {"SCANNER_IP", "NAS_LAN_IP"} <= values.keys():
        raise ValueError("Restore missing address lines from .env.hardware.example first.")
    return deploy.hardware_addresses(values)


def launch(mode, *command, ai=False):
    subprocess.run([sys.executable, "-B", str(deploy.PROJECT / "tools/deploy.py"), mode,
                    *(["--ai"] if ai else []), *command], check=True)


def set_up_owner(mode, config):
    if os.path.lexists(Path(config[mode.upper() + "_DATA_DIR"]) / "owner.hash"):
        return
    print(f"\nChoose the {mode} passphrase. Use at least 15 characters from a password manager.")
    launch(mode, "setup")


def healthy(origin, seconds=40):
    host = origin.removeprefix("https://")
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            conn = http.client.HTTPConnection("127.0.0.1", WEB_PORT, timeout=3)
            conn.request("GET", "/", headers={"Host": host, "X-Forwarded-Proto": "https"})
            if conn.getresponse().status == 200:
                return True
        except (OSError, http.client.HTTPException):
            pass
        time.sleep(1)
    return False


def confirm_hardware(config):
    if config["RADIO_CLEAR_ONLY_CONFIRMED"] == "yes":
        return
    print("\nThe SDS200 has no documented signal that marks encrypted traffic.\n"
          "Only continue if you programmed it with traffic you may receive and record,\n"
          "and every encrypted channel is avoided or removed on the scanner itself.")
    if input("Type CLEAR ONLY to confirm: ").strip() != "CLEAR ONLY":
        raise Problem("Not confirmed. The scanner was not contacted.")
    update_env("hardware", {"RADIO_CLEAR_ONLY_CONFIRMED": "yes"})


def start(mode, ai=False):
    # Finish all address validation before Docker, firewall or service changes.
    if mode == "hardware":
        try:
            addresses()
        except FileNotFoundError:
            raise Problem("Missing .env.hardware. Run the NAS installer first. " + SCANNER_HELP) from None
        except ValueError as error:
            raise Problem(f"{error} {SCANNER_HELP}") from None
    config = load(mode, ai)
    pair = deploy.hardware_addresses(config) if mode == "hardware" else ("", "")
    if mode == "hardware" and any(config.get(gate) not in ("yes", "no") for gate in (
            "RADIO_FIREWALL_CONFIRMED", "RADIO_CLEAR_ONLY_CONFIRMED")):
        raise Problem("Check .env.hardware. Restore missing or invalid safety confirmations to no.")
    try:
        recording_config(config, mode)
    except (ValueError, KeyError) as error:
        raise Problem(f"Check .env.{mode} before starting. {error}") from None
    run, env = deploy.compose_runner(mode, config, ai)
    if ai or mode == "hardware":
        deploy.require_cgroups(env)
    active = active_services()
    if mode == "hardware":
        # The saved address can be obsolete after a router change. Find out
        # before stopping anything that still records.
        if not port_free(socket.SOCK_DGRAM, pair[1], 0):
            raise Problem(f"{pair[1]} is no longer an address of this NAS. Nothing was changed. {SCANNER_HELP}")
        owner, container = active.get("radio", ("", ""))
        if (not (owner == "hardware" and receives_on(container, pair[1]))
                and not port_free(socket.SOCK_DGRAM, pair[1], RTP_PORT)):
            raise Problem(f"Another program uses UDP port {RTP_PORT}. Nothing was changed.")
    if (any(owner != mode for owner, _ in active.values())
            or ("worker" in active and (not ai or "radio" not in active))):
        print("Stopping the previous Relay services. Recordings stay on disk.")
        stop()
    apply_firewall(*pair)
    set_up_owner(mode, config)
    if mode == "hardware":
        # A saved confirmation never outlives a failed test.
        update_env("hardware", {"RADIO_FIREWALL_CONFIRMED": "no"})
        prove_firewall(mode, run)
        confirm_hardware(config)
        update_env("hardware", {"RADIO_FIREWALL_CONFIRMED": "yes"})
    else:
        prove_firewall(mode, run)
    launch(mode, "up", ai=ai)
    if not healthy(config["RADIO_ORIGIN"]):
        raise Problem("The recorder did not answer. See: docker compose -p sds-private logs radio")
    print(f"\nRelay is running in {mode} mode, reachable only from this NAS.")
    return config


def install(options):
    try:
        Config(Path("/data"), options.origin)
    except ValueError:
        raise Problem("Use your NAS's Tailscale HTTPS address, for example "
                      "https://my-nas.tail1234.ts.net:8443 with no slash at the end.") from None
    print("Checking this NAS. Nothing is changed yet.")
    show_checks(options.volume)
    base = options.volume / "relay-data"
    private_folder(base, 0, 0o711)
    for mode in deploy.BASE:
        private_folder(base / mode, UID, 0o700)
    budget = options.budget_gib or recommended_budget(shutil.disk_usage(options.volume).free)
    configure(base, options.origin, budget * GIB)
    load("demo")
    print("\nBuilding Relay. The first build downloads its pinned base image and packages.")
    launch("demo", "build")
    config = start(running_mode() or "demo")
    port = config["RADIO_ORIGIN"].rpartition(":")[2]
    port = port if port.isdigit() else "443"
    print(f"\nNext, share it with your own Tailscale devices. Use the line that fits your NAS:\n"
          f"  sudo tailscale serve --bg --https={port} http://127.0.0.1:{WEB_PORT}\n"
          f"  sudo docker exec tailscale tailscale serve --bg --https={port} http://127.0.0.1:{WEB_PORT}\n"
          f"Then open {config['RADIO_ORIGIN']}/ on your phone or computer. Never use Funnel.")


def recommended_budget(free):
    """Up to 50 GiB, about 38 days of nonstop audio, but never over a tenth of free space."""
    return max(2, min(50, int(free / 2**30 / 10)))


def scanner(options):
    try:
        device, nas = validate_ip(options.scanner_ip), validate_ip(options.nas_ip)
    except ipaddress.AddressValueError as error:
        raise Problem(f"Not an IPv4 address. {error}") from None
    except ValueError as error:
        raise Problem(str(error)) from None
    if device == nas:
        raise Problem("The scanner and the NAS need different addresses.")
    if not port_free(socket.SOCK_DGRAM, nas, 0):
        raise Problem(f"{nas} is not an address of this NAS.")
    if running_mode() == "hardware":
        raise Problem("Stop hardware mode before changing its addresses.")
    changes = dict(SCANNER_IP=device, NAS_LAN_IP=nas, RADIO_FIREWALL_CONFIRMED="no",
                   RADIO_CLEAR_ONLY_CONFIRMED="no")
    if options.budget_gib:
        changes["RADIO_BUDGET_MIB"] = options.budget_gib * GIB
    update_env("hardware", changes)
    print("Saved. The scanner has not been contacted. Review the hardware checklist, then run:\n"
          "  sudo python3 tools/nas.py start hardware")


def budget_size(text):
    value = int(text)
    if not 2 <= value <= 100_000:
        raise argparse.ArgumentTypeError("choose 2 to 100000 GiB")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("check", "check this NAS without changing it"),
                       ("install", "install or update Relay and start the simulated demo")):
        command = commands.add_parser(name, help=text)
        command.add_argument("--volume", type=Path, default=Path("/volume1"))
        if name == "install":
            command.add_argument("--origin", required=True, help="https://NAS.TAILNET.ts.net:8443")
            command.add_argument("--budget-gib", type=budget_size, help="space for real recordings")
    command = commands.add_parser("scanner", help="save the scanner address without contacting it")
    command.add_argument("--scanner-ip", required=True)
    command.add_argument("--nas-ip", required=True)
    command.add_argument("--budget-gib", type=budget_size)
    command = commands.add_parser("start", help="apply the firewall, test it, then start one mode")
    command.add_argument("mode", choices=deploy.BASE)
    command.add_argument("--ai", action="store_true", help="include the prepared transcription worker")
    command = commands.add_parser("stop", help="stop the recorder and worker and keep all data")
    options = parser.parse_args()
    if os.geteuid() != 0:
        raise Problem("Run this command with sudo.")
    os.umask(0o077)
    if options.command == "check":
        show_checks(options.volume)
        print("This NAS is ready.")
    elif options.command == "install":
        install(options)
    elif options.command == "scanner":
        scanner(options)
    elif options.command == "start":
        start(options.mode, options.ai)
    else:
        stop()
        print("Relay is stopped. Recordings and settings are unchanged.")


if __name__ == "__main__":
    try:
        main()
    except Problem as error:
        raise SystemExit(f"Stopped: {error}") from None
    except subprocess.CalledProcessError:
        raise SystemExit("Stopped: the last command failed. See the message above.") from None
    except (ValueError, OSError, KeyError) as error:
        raise SystemExit(f"Stopped: {error}") from None

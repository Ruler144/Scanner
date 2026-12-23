"""Opt-in synthetic containment exercise for a dedicated local Docker test host.

Requires prebuilt images. No scanner adapter starts and no Tailscale or NAS is used.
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
import time

PROJECT = Path(__file__).resolve().parents[1]
DOCKER = ["docker", "--host=unix:///var/run/docker.sock"]
FIXTURE = """
import os, secrets
from pathlib import Path
from radio.auth import setup
from radio.roots import validate_root

for mode in ("demo", "hardware"):
    root = Path("/fixture") / mode
    root.mkdir(mode=0o700)
    validate_root(root, mode, initialize=True)
    setup(root, secrets.token_urlsafe(24))
    (root / mode).mkdir(mode=0o700)
    (root / mode / "sentinel").write_text(mode)
    for role in ("models", "inbox", "results"):
        (root.parent / f"{mode}-{role}").mkdir(mode=0o700)
"""
CHECK_APP = """
from pathlib import Path
import os,hashlib
mode = os.environ["RADIO_MODE"]
root = Path("/data")
other = "hardware" if mode == "demo" else "demo"
assert not (root / other).exists() and not Path("/fixture").exists()
assert (root / mode / "sentinel").read_text() == mode
assert not Path("/models").exists()
assert not Path("/app/worker").exists()
assert all((Path("/app/radio/static") / name).is_file()
           for name in ("ai.js", "daily.js", "browse.js", "app.js"))
assert Path("/inbox").is_dir() == (os.environ.get("RADIO_AI")=="1")
assert Path("/results").is_dir() == (os.environ.get("RADIO_AI")=="1")
assert os.getuid() == os.getgid() == 18765
print(hashlib.sha256((root / "owner.hash").read_bytes()).hexdigest())
"""
CHECK_WORKER = """
from pathlib import Path
import os,socket
assert os.getuid() == os.getgid() == 18765
assert {n for _,n in socket.if_nameindex()} == {"lo"}
assert not Path("/data").exists() and not Path("/fixture").exists()
for role in ("models","inbox","results"):
    root=Path("/") / role
    assert root.is_dir() and not (root / "owner.hash").exists()
    assert os.access(root, os.W_OK) == (role == "results")
    if role != "models":
        assert (root / ".relay-mode").read_text().split()[1:] == [os.environ["RADIO_MODE"],role]
"""
CHECK_CONFINEMENT = """
from pathlib import Path
import os
assert os.getuid() == os.getgid() == 18765
assert os.statvfs("/").f_flag & os.ST_RDONLY
assert not Path("/var/run/docker.sock").exists()
status = dict(line.split(":", 1) for line in Path("/proc/1/status").read_text().splitlines())
assert int(status["CapEff"], 16) == 0 and int(status["NoNewPrivs"]) == 1
assert int(status["Seccomp"]) == 2
"""
CHECK_FILTER = """
import socket,errno
from radio.egress import restrict_container
restrict_container(allow_scanner=False)
with socket.socket() as s:
    assert s.connect_ex(("127.0.0.1",8080)) == errno.EPERM
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
    s.bind(("127.0.0.1", 0))
    try:
        s.sendto(b"synthetic", s.getsockname())
    except PermissionError as exc:
        assert exc.errno == errno.EPERM
    else:
        raise AssertionError("Demo UDP egress allowed")
"""
CHECK_READY = """
from pathlib import Path
import time
from radio.contract import parse_ready
from radio.jobfiles import read

for n in range(40):
    path = Path("/results/ready.json")
    if path.exists():
        assert parse_ready(read(path), "demo")["models"] == {}
        break
    time.sleep(.1)
else:
    raise AssertionError("Expected no-model worker heartbeat")
"""
CHECK_BINARIES = """
import subprocess
for tool in ("whisper-cli", "relay-select"):
    libs = subprocess.check_output(["ldd", "/usr/local/bin/" + tool])
    assert b"not found" not in libs
assert subprocess.run(["whisper-cli", "--help"], capture_output=True, timeout=5).returncode == 0
assert subprocess.run(["relay-select"], capture_output=True, timeout=5).returncode == 1
"""
CHECK_PROGRESS = """
from pathlib import Path
import sqlite3, time, wave
directory = Path("/data/demo/archive")
assert (directory.parent / "jobs.sqlite3").is_file()
assert (directory.parent / "daily.sqlite3").is_file()
with sqlite3.connect((directory / "index.sqlite3").as_uri() + "?mode=ro", uri=True) as db:
    def rows():
        return dict(db.execute("SELECT id,size FROM calls WHERE source='demo' AND state='ready'"))
    before = rows()
    assert before
    for n in range(100):
        time.sleep(.2)
        current = rows()
        new = current.keys() - before.keys()
        if new:
            assert before.items() <= current.items()
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            for key in new:
                path = directory / (key + ".wav")
                assert path.stat().st_size == current[key] and path.stat().st_mode & 0o777 == 0o600
                with wave.open(str(path)) as stream:
                    assert stream.getparams()[:3] == (1, 2, 8000) and stream.getnframes() > 0
            print("Finalized synthetic WAVs while worker stopped:", len(new))
            break
    else:
        raise AssertionError("No new demo recording after worker stopped")
"""
READ_CGROUP = """
import json, sys
from pathlib import Path
from radio.limits import LimitError, require_limits
root = Path("/sys/fs/cgroup")
keys = ("memory.max", "memory.swap.max", "cpu.max", "cpu.weight", "pids.max")
actual = {}
for key in keys:
    try:
        actual[key] = (root / key).read_text().strip()
    except (OSError, UnicodeError):
        actual[key] = "unavailable"
try:
    require_limits(sys.argv[1])
except LimitError as exc:
    print(json.dumps([actual, str(exc)]))
else:
    print(json.dumps([actual, None]))
"""
CHECK_REFUSAL = """
import os, subprocess, sys
assert os.environ["RADIO_MODE"] == "demo"
role = sys.argv[1]
cmd = ["radio", "serve"] if role == "radio" else ["worker.run"]
out = subprocess.run([sys.executable, "-B", "-m", *cmd], capture_output=True, timeout=15)
assert out.returncode == 1 and f"Cannot verify {role} cgroup v2".encode() in out.stderr
"""


def check_limits(run, interpreter, role):
    """Use the shipped verifier. Independently report the visible kernel values."""
    actual, error = json.loads(run(*interpreter, "-B", "-c", READ_CGROUP, role))
    print(role, "visible cgroup v2 controls", actual, flush=True)
    if error:
        print("WARNING:", error, flush=True)
    return error is None


def exercise(app_image, worker_image, require_limits=False):
    if not __debug__:
        raise RuntimeError("Enable assertions")
    excluded = {"DOCKER_TLS", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH", "DOCKER_HOST", "DOCKER_CONTEXT"}
    env = {k: v for k, v in os.environ.items()
           if k not in excluded and not k.startswith(("COMPOSE_", "RADIO_", "AI_"))}
    name = "relay" + secrets.token_hex(4)
    for image in (app_image, worker_image):
        subprocess.run([*DOCKER, "image", "inspect", image], env=env, check=True, stdout=subprocess.DEVNULL)

    def run(*command):
        return subprocess.check_output([*DOCKER, *command], cwd=PROJECT, text=True, env=env).strip()

    driver = run("info", "--format", "{{.CgroupDriver}}").lower()
    driver_active = driver not in ("", "none", "<no value>")
    limits = [driver_active]
    print("Docker cgroup driver:", driver or "missing", flush=True)
    with tempfile.TemporaryDirectory(dir=PROJECT.parent) as private:
        directory = Path(private)
        fixture = directory / "fixture"
        fixture.mkdir()
        # In a private 0700 test directory, let the mapped non-root UID create its roots.
        fixture.chmod(0o733)
        helper = ["run", "--pull=never", "--network=none", "--rm", "--cap-drop=ALL",
                  "--security-opt=no-new-privileges:true", "--read-only", "--user=18765:18765",
                  "-v", f"{fixture}:/fixture", "--entrypoint", "python", app_image, "-B", "-c"]
        try:
            run(*helper, FIXTURE)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            env.update(RADIO_PORT=str(port), RADIO_ORIGIN="https://relay.invalid:8443",
                       SCANNER_IP="192.0.2.2", NAS_LAN_IP="192.0.2.3", RTP_PORT="41000",
                       RADIO_FIREWALL_CONFIRMED="no", RADIO_CLEAR_ONLY_CONFIRMED="no")
            fingerprints = {}
            for mode in ("demo", "hardware"):
                env[mode.upper() + "_DATA_DIR"] = str(fixture / mode)
                env["AI_MODE"] = mode
                for role in ("inbox", "results", "models"):
                    env["AI_" + role.upper() + "_DIR"] = str(fixture / f"{mode}-{role}")
                for ai in (False, True):
                    base = "compose.yaml" if mode == "demo" else "compose.hardware.yaml"
                    cmd = ["compose", "-p", name, "--env-file", "/dev/null", "-f", base]
                    override = {"services": {"radio": {"image": app_image}},
                                "networks": {mode: {"driver_opts": {
                                    "com.docker.network.bridge.name": name}}}}
                    if ai:
                        cmd += ["-f", "compose.ai.yaml", "--profile", "ai"]
                        override["services"]["worker"] = {"image": worker_image}
                    file = directory / "test.json"
                    file.write_text(json.dumps(override))
                    cmd += ["-f", str(file)]
                    diagnostic = [*cmd, "run", "-T", "--rm", "--no-deps", "--entrypoint", "python"]
                    try:
                        # Hardware config is tested with inert commands only. No ports published.
                        run(*diagnostic, "radio", "-B", "-m", "radio.roots")
                        token = run(*diagnostic, "radio", "-B", "-c", CHECK_APP)
                        assert len(token) == 64 and fingerprints.setdefault(mode, token) == token
                        if ai:
                            run(*diagnostic, "worker", "-B", "-c", CHECK_WORKER + CHECK_CONFINEMENT)
                            if mode == "demo" and worker_image != app_image:
                                run(*diagnostic, "worker", "-B", "-c", CHECK_BINARIES)
                        probes = {}
                        if ai or mode == "hardware":
                            for role in (("radio", "worker") if ai else ("radio",)):
                                probes[role] = check_limits(run, [*diagnostic, role], role)
                            limits.extend(probes.values())
                        if mode == "demo" and ai and not (driver_active and all(probes.values())):
                            for role, verified in probes.items():
                                if not verified and (role == "radio" or app_image != worker_image):
                                    run(*diagnostic, role, "-B", "-c", CHECK_REFUSAL, role)
                                    print(role, "refused demo AI startup as expected", flush=True)
                            print("Skipping demo AI service and outage checks until limits pass.", flush=True)
                        elif mode == "demo":
                            run(*cmd, "up", "--no-build", "-d", "radio")
                            cid = run(*cmd, "ps", "-q", "radio")
                            data = json.loads(run("inspect", cid))[0]
                            hc = data["HostConfig"]
                            assert (hc["ReadonlyRootfs"] and not hc["Privileged"]
                                    and hc["CapDrop"] == ["ALL"]
                                    and hc["SecurityOpt"] == ["no-new-privileges:true"])
                            assert hc["Memory"] == 384 << 20 and hc["PidsLimit"] == 80
                            assert hc["NanoCpus"] == 10**9
                            limits.append(check_limits(run, ["exec", cid, "python"], "radio"))
                            run("exec", cid, "python", "-B", "-c", CHECK_CONFINEMENT)
                            mounts = {m["Destination"] for m in data["Mounts"] if m["Type"] == "bind"}
                            assert mounts == ({"/data", "/inbox", "/results"} if ai else {"/data"})
                            assert data["NetworkSettings"]["Ports"] == {
                                "8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(port)}]}
                            for attempt in range(50):
                                try:
                                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                                    conn.request("GET", "/api/live", headers={
                                        "Host": "relay.invalid:8443", "X-Forwarded-Proto": "https"})
                                    assert conn.getresponse().status == 401
                                    conn.close()
                                    break
                                except OSError:
                                    if attempt == 49:
                                        raise
                                    time.sleep(.2)
                            run("exec", cid, "python", "-B", "-c", CHECK_FILTER)
                            if ai and worker_image != app_image:
                                run(*cmd, "up", "--no-build", "-d", "worker")
                                worker = run(*cmd, "ps", "-q", "worker")
                                meta = json.loads(run("inspect", worker))[0]
                                policy = meta["HostConfig"]
                                assert policy["NetworkMode"] == "none"
                                assert policy["ReadonlyRootfs"] and policy["CapDrop"] == ["ALL"]
                                assert not policy["Privileged"] and policy["PidsLimit"] == 80
                                assert policy["SecurityOpt"] == ["no-new-privileges:true"]
                                assert policy["Memory"] == 2 << 30 and policy["NanoCpus"] == 10**9
                                assert policy["MemorySwap"] == 2 << 30 and policy["CpuShares"] == 128
                                binds = {m["Destination"]: m["RW"] for m in meta["Mounts"]
                                         if m["Type"] == "bind"}
                                assert binds == {"/models": False, "/inbox": False, "/results": True}
                                assert not meta["NetworkSettings"]["Ports"]
                                limits.append(check_limits(run, ["exec", worker, "python"], "worker"))
                                run("exec", worker, "python", "-B", "-c", CHECK_CONFINEMENT)
                                run("exec", worker, "python", "-B", "-c", CHECK_WORKER)
                                run("exec", worker, "python", "-B", "-c", CHECK_READY)
                                print("Worker started offline. No weights reported.", flush=True)
                                run(*cmd, "stop", "worker")
                                print(run("exec", cid, "python", "-B", "-c", CHECK_PROGRESS), flush=True)
                                assert json.loads(run("inspect", cid))[0]["RestartCount"] == 0
                        print(mode, "AI" if ai else "base", "isolation checks passed", flush=True)
                    finally:
                        run(*cmd, "down")
            assert fingerprints["demo"] != fingerprints["hardware"]
            print("Separate owners confirmed. Worker mounts tested via diagnostic interpreter.")
            if require_limits and not all(limits):
                raise SystemExit("Could not verify requested cgroup v2 limits")
        finally:
            run(*helper, '''import shutil, pathlib
for mode in ("demo", "hardware"):
    for suffix in ("", "-inbox", "-results", "-models"):
        directory = pathlib.Path("/fixture") / (mode + suffix)
        if directory.exists():
            shutil.rmtree(directory)''')


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", default="sds-private:1-local")
    parser.add_argument("--worker", default="relay-worker:1-local")
    parser.add_argument("--require-limits", action="store_true",
                        help="Exit unsuccessfully if effective cgroup v2 limits cannot be verified.")
    args = parser.parse_args()
    exercise(args.app, args.worker, args.require_limits)

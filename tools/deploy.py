"""Local, single-mode Compose launcher. Never combine the two base files."""
import argparse
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from radio.config import validate_ip

PROJECT = Path(__file__).resolve().parents[1]
BASE = {"demo": "compose.yaml", "hardware": "compose.hardware.yaml"}
COMMON = {"RADIO_ORIGIN", "RADIO_PORT", "RADIO_BUDGET_MIB", "RADIO_RESERVE_MIB",
          "RETENTION_DAYS", "PRE_ROLL_MS", "END_DELAY_MS"}
HARDWARE = {"SCANNER_IP", "NAS_LAN_IP", "RTP_PORT", "RADIO_FIREWALL_CONFIRMED",
            "RADIO_CLEAR_ONLY_CONFIRMED"}
AI = {"AI_MODE", "AI_INBOX_DIR", "AI_RESULTS_DIR", "AI_MODELS_DIR", "AI_BUDGET_MIB"}
MODELS = {"verified.json", "ggml-tiny.en.bin", "ggml-base.en.bin",
          "qwen2.5-1.5b-instruct-q4_k_m.gguf"}


def read_settings(path, allowed):
    """Accept literals only. Keep shell, .env expansion and Docker variables out."""
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Use regular configuration files")
    values = {}
    for line in path.read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition("=")
        if (not sep or name not in allowed or name in values
                or not re.fullmatch(r"[a-zA-Z0-9/.:_-]*", value)):
            raise ValueError(f"Invalid or duplicate setting in {path.name}")
        values[name] = value
    return values


def distinct(paths):
    """Require existing absolute paths and reject aliases and nesting."""
    roots = []
    for raw in paths:
        path = Path(raw)
        if not path.is_absolute() or str(path.resolve(strict=True)) != raw or path == Path("/"):
            raise ValueError("Use canonical absolute directories without symlinks")
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("All data and job directories must be private (0700)")
        if any(parent.samefile(previous) for previous in roots for parent in (path, *path.parents)):
            raise ValueError("Overlapping Relay roots")
        if any(parent.samefile(path) for previous in roots for parent in previous.parents):
            raise ValueError("Overlapping Relay roots")
        roots.append(path)


def settings(directory, mode, ai, *, verify=True):
    config = {}
    paths = []
    for selected in BASE:
        data = selected.upper() + "_DATA_DIR"
        allowed = COMMON | {data} | (HARDWARE if selected == "hardware" else set())
        values = read_settings(directory / f".env.{selected}", allowed)
        paths.append(values[data])
        if selected == mode:
            config.update(values)
        extra = directory / f".env.{selected}.ai"
        if ai and (selected == mode or extra.exists()):
            jobs = read_settings(extra, AI)
            if jobs["AI_MODE"] != selected:
                raise ValueError("AI mode must match its configuration")
            paths.extend(jobs[key] for key in sorted(AI) if key.endswith("_DIR"))
            if selected == mode:
                config.update(jobs)
    if verify:
        distinct(paths)
        if ai:
            # Never expose a misplaced data or owner directory to the worker.
            for item in Path(config["AI_MODELS_DIR"]).iterdir():
                info = item.lstat()
                if (item.name not in MODELS or not stat.S_ISREG(info.st_mode)
                        or info.st_nlink != 1):
                    raise ValueError("Use a dedicated directory of prepared models only")
    return config


def hardware_addresses(config):
    scanner, nas = config.get("SCANNER_IP"), config.get("NAS_LAN_IP")
    if not scanner or not nas:
        raise ValueError("Set both SCANNER_IP and NAS_LAN_IP before starting hardware.")
    try:
        scanner, nas = validate_ip(scanner), validate_ip(nas)
    except ValueError:
        raise ValueError("Use private IPv4 addresses for the scanner and NAS, excluding .0 and .255.") from None
    if scanner == nas:
        raise ValueError("Scanner and NAS must have distinct private addresses.")
    return scanner, nas


def validate_publication(mode, config):
    # Docker publishes ports before the server can reject an unsafe address.
    # Validate these values in the host-side launcher as well.
    if config.get("RADIO_PORT", "18765") != "18765":
        raise ValueError("Keep the private web mapping on loopback port 18765")
    if mode == "hardware":
        if config.get("RTP_PORT", "41000") != "41000":
            raise ValueError("Keep the reviewed RTP mapping on UDP 41000")
        hardware_addresses(config)


def require_cgroups(env):
    """An engine without a cgroup driver can silently ignore Compose limits."""
    driver = subprocess.check_output(
        ["docker", "--host=unix:///var/run/docker.sock", "info", "--format", "{{.CgroupDriver}}"],
        env=env, text=True,
    ).strip().lower()
    if driver in ("", "none", "<no value>"):
        raise ValueError("No active Docker cgroup driver. Verify resource limits before hardware or AI use.")


def compose_runner(mode, config, ai=False):
    """Return a function running Compose with reviewed files and literal settings only."""
    excluded = COMMON | HARDWARE | AI | {"DEMO_DATA_DIR", "HARDWARE_DATA_DIR",
                                        "DOCKER_CONTEXT", "DOCKER_HOST", "DOCKER_TLS",
                                        "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH"}
    env = {k: v for k, v in os.environ.items() if k not in excluded and not k.startswith("COMPOSE_")}
    compose = ["docker", "--host=unix:///var/run/docker.sock", "compose", "--env-file", "/dev/null",
               "-f", BASE[mode]]
    if ai:
        compose += ["-f", "compose.ai.yaml", "--profile", "ai"]

    def run(*args):
        subprocess.run([*compose, *args], cwd=PROJECT, env={**env, **config}, check=True)

    return run, env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=BASE)
    parser.add_argument("--ai", action="store_true")
    parser.add_argument("command", choices=["check", "setup", "build", "up", "down", "stop", "ps"])
    args = parser.parse_args()
    if args.ai and args.command == "setup":
        parser.error("Set up the owner with the base file alone")
    config = settings(PROJECT, args.mode, args.ai, verify=args.command in {"check", "setup", "up"})
    run, env = compose_runner(args.mode, config, args.ai)

    if args.command == "setup":
        run("run", "--rm", "--no-deps", "radio", "python", "-B", "-m", "radio", "setup")
    elif args.command == "up":
        if args.mode == "hardware" and any(config.get(key) != "yes" for key in (
                "RADIO_FIREWALL_CONFIRMED", "RADIO_CLEAR_ONLY_CONFIRMED")):
            parser.error("Confirm both hardware safety gates before starting")
        validate_publication(args.mode, config)
        if args.ai or args.mode == "hardware":
            require_cgroups(env)
            # Probe each service without publishing ports or starting either entry point.
            # The real processes repeat the checks in their own cgroups on every start.
            for role in (("radio", "worker") if args.ai else ("radio",)):
                run("run", "--rm", "--no-deps", role, "python", "-B", "-m", "radio.limits", role)
        run("run", "--rm", "--no-deps", "radio", "python", "-B", "-m", "radio.roots")
        run("up", "-d", "--no-build", "radio")
        if args.ai:
            run("up", "-d", "--no-build", "worker")
    elif args.command == "check":
        validate_publication(args.mode, config)
        run("config")
    else:
        run(args.command)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Deployment halted: {exc}") from None

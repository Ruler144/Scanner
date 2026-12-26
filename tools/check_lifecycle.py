"""Exercise NAS stop on inert Compose services. Requires a local Relay app image."""
import argparse
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

from tools import deploy, nas


def service(image, mode):
    script = ("import signal, sys, time; "
              "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0)); "
              "print('ready', flush=True); time.sleep(180)")
    return dict(image=image, pull_policy="never", network_mode="none", read_only=True,
                user="18765:18765", cap_drop=["ALL"], security_opt=["no-new-privileges:true"],
                entrypoint=["python", "-I", "-B", "-c", script], command=[],
                environment={"RADIO_MODE": mode}, stop_grace_period="5s", restart="no")


def exercise(root, project, image):
    # Use only generated files. No Relay data directories, bridges, ports or models.
    for mode, file in deploy.BASE.items():
        base = dict(name=project, services=dict(radio=service(image, mode),
                                               bystander=service(image, "demo")))
        (root / file).write_text(json.dumps(base))
        (root / f".env.{mode}").write_text(
            f"{mode.upper()}_DATA_DIR={root}/{mode}\nRADIO_ORIGIN=https://synthetic.invalid\n" +
            ("SCANNER_IP=10.1.2.3\nNAS_LAN_IP=10.1.2.4\n" if mode == "hardware" else ""))
        (root / f".env.{mode}.ai").write_text(
            f"AI_MODE={mode}\nAI_INBOX_DIR={root}/in\nAI_RESULTS_DIR={root}/out\nAI_MODELS_DIR={root}/models\n")
    worker = service(image, "${AI_MODE}") | dict(profiles=["ai"])
    (root / "compose.ai.yaml").write_text(json.dumps(dict(services=dict(worker=worker))))

    def runner(mode):
        return deploy.compose_runner(mode, deploy.settings(root, mode, True, verify=False), True)[0]

    run = runner("demo")
    probe = project + "-probe"
    probe_started = False
    try:
        run("run", "--rm", "-d", "--no-deps", "--name", probe, "worker")
        probe_started = True
        run("up", "--no-build", "-d", "bystander")
        bystander = nas.docker("ps", "--quiet", "--filter", f"label=com.docker.compose.project={project}",
                               "--filter", "label=com.docker.compose.service=bystander")
        for mode in deploy.BASE:
            for names in (["radio"], ["radio", "worker"], ["worker"]):
                run = runner(mode)
                run("up", "--no-build", "-d", *names)
                active = nas.active_services()
                assert set(active) == set(names) and all(owner == mode for owner, _ in active.values())
                ids = [item[1] for item in active.values()]
                for key in ids:
                    started = nas.docker("inspect", "--format", "{{.State.StartedAt}}", key)
                    deadline = time.monotonic() + 10
                    while nas.docker("logs", "--since", started, key) != "ready":
                        if time.monotonic() > deadline:
                            raise RuntimeError("Synthetic service failed to start")
                        time.sleep(.1)
                nas.stop()
                nas.stop()
                for item in json.loads(nas.docker("inspect", *ids)):
                    assert item["State"]["Status"] == "exited" and item["State"]["ExitCode"] == 0
                for untouched in (bystander, probe):
                    assert nas.docker("inspect", "--format", "{{.State.Running}}", untouched) == "true"
                print("PASS", mode, *names, "graceful exit, repeated stop, bystander unaffected", flush=True)
    finally:
        try:
            if probe_started:
                nas.docker("stop", probe)
        finally:
            run("down")


def main():
    if not __debug__:
        raise RuntimeError("Enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", default=nas.IMAGE, help="existing local Relay recorder image")
    args = parser.parse_args()
    info = json.loads(nas.docker("image", "inspect", args.image))[0]
    if info["Config"].get("Volumes"):
        raise SystemExit("Use an image without declared volumes")
    project = "relaycheck" + secrets.token_hex(12)
    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        with patch.object(deploy, "PROJECT", root), patch.object(nas, "PROJECT_NAME", project):
            exercise(root, project, info["Id"])


if __name__ == "__main__":
    main()

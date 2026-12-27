"""CLI entry points. The demo launcher ignores deployment configuration."""
import argparse
import getpass
import logging
import os
import sys
import threading
import time
from pathlib import Path

from . import auth, egress
from .config import Config, environment
from .limits import require_limits


def wait_for_owner(root: Path):
    """Idle without opening a port until setup, run in this container, has finished."""
    owner = root / "owner.hash"
    if owner.exists():
        return
    print("Relay is waiting for its owner passphrase. Open this container's terminal and run:\n"
          "  python -m radio setup", flush=True)
    # Setup creates the file and then fills it.
    while not (owner.exists() and owner.stat().st_size):
        time.sleep(1)
    print("Owner found. Starting Relay.", flush=True)


def main():
    os.umask(0o077)
    os.environ["OTEL_SDK_DISABLED"] = "true"
    cli = argparse.ArgumentParser()
    cli.add_argument("command", choices=["setup", "demo", "serve"])
    cli.add_argument("--port", type=int, default=18765, help="local demo only")
    args = cli.parse_args()
    if args.command == "setup":
        if not sys.stdin.isatty():
            raise RuntimeError("Run owner setup in an interactive terminal")
        from .roots import validate_root
        validate_root(Path(os.getenv("RADIO_DATA", "/data")), os.getenv("RADIO_MODE", "demo"),
                      initialize=True)
        password = getpass.getpass("New owner passphrase (at least 15 characters): ")
        if getpass.getpass("Repeat passphrase: ") != password:
            raise ValueError("Passphrases do not match")
        auth.setup(Path(os.getenv("RADIO_DATA", "/data")), password)
        print("Owner created.")
        return

    import uvicorn
    from .web import create_app

    if args.command == "demo":
        config = Config(Path.cwd() / ".radio-demo", f"http://127.0.0.1:{args.port}", trial=True)
        host, port = "127.0.0.1", args.port
        print(f"Local simulated calls only. Open {config.origin}/ after startup.", flush=True)
    else:
        from .roots import validate_root
        config = environment()
        if config.mode == "hardware" or config.ai:
            require_limits("radio")
        if os.getenv("RADIO_FIREWALL_CONFIRMED") == "gate" and config.mode == "hardware":
            egress.require_gate(config, os.environ["NAS_LAN_IP"])
        if os.getenv("RADIO_WAIT_FOR_OWNER") == "1":
            wait_for_owner(config.root)
        validate_root(config.root, config.mode)
        host = "0.0.0.0" if os.getenv("RADIO_CONTAINER") == "1" else "127.0.0.1"
        port = 8080
        auth.Auth(config.root, False)  # fail clearly before attempting to bind
    if not config.trial and os.getenv("RADIO_CONTAINER") == "1":
        egress.restrict_container(allow_scanner=config.mode == "hardware")
    egress.install(config)
    # Uvicorn exception/access loggers may include URLs or request data.
    logging.disable(logging.CRITICAL)
    threading.excepthook = lambda args: print("Background worker stopped.", file=sys.stderr)
    server = uvicorn.Server(uvicorn.Config(
        create_app(config), host=host, port=port, loop="asyncio", http="h11", ws="none",
        proxy_headers=False, server_header=False, access_log=False, log_config=None,
        limit_concurrency=32, timeout_keep_alive=5, h11_max_incomplete_event_size=16384,
        timeout_graceful_shutdown=10,
    ))
    server.run()
    if not server.started:
        raise RuntimeError("Service failed to start. Check data permissions, disk and port.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        # Uvicorn replays Ctrl+C after lifespan shutdown and queue drainage.
        sys.exit(130)
    except FileExistsError:
        sys.exit("Owner file already exists. Setup refuses to overwrite it.")
    except (ValueError, KeyError, RuntimeError) as error:
        sys.exit(f"Configuration or setup error: {error}")
    except OSError:
        sys.exit("Check storage permissions, free space and port availability.")

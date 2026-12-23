"""Private one-job worker. Read-only handoff in, validated atomic results out."""
import json
import os
import re
import resource
import time
from itertools import islice
from pathlib import Path

from radio.contract import parse_job, parse_result, require
from radio.jobfiles import Exchange, MAX_WAV, publish, read
from radio.limits import LimitError, require_limits
from .infer import infer
from .weights import Weights


class Worker:
    def __init__(self, mode, inbox, results, models):
        require(mode in ("hardware", "demo"))
        Exchange(inbox, results, mode)
        self.inbox, self.results, self.mode = inbox, results, mode
        self.weights = Weights(models)
        self.last = float("-inf")
        (results / ".ready.tmp").unlink(missing_ok=True)

    def pulse(self):
        if time.monotonic() - self.last >= 15:
            models = self.weights.verified()
            ready = dict(mode=self.mode, time=time.time(),
                         models={k: p["size"] for k, (_, p, _) in models.items()},
                         hashes={k: p["sha256"] for k, (_, p, _) in models.items()})
            publish(self.results / "ready.json", json.dumps(ready).encode())
            self.last = time.monotonic()

    def step(self):
        self.pulse()
        with os.scandir(self.inbox) as files:
            jobs = [f.name for f in islice(files, 64) if re.fullmatch("[a-f0-9]{32}\\.json", f.name)]
        for name in jobs:
            target = self.results / name
            if target.exists():
                continue
            try:
                self.process(name, target)
            except (ValueError, OSError):
                continue
            break

    def process(self, name, target):
        path = self.inbox / name
        raw = read(path)
        job = parse_job(raw)
        require(job["mode"] == self.mode and job["token"] + ".json" == name)
        started = time.monotonic()

        def active():
            self.pulse()
            return path.exists()

        try:
            model, pin, _ = self.weights.verified()[job["model"]]
            require(pin["sha256"] == job["sha256"])
            wav = read(path.with_suffix(".wav"), MAX_WAV) if job["kind"] == "speech" else None
            status, data = infer(job, model, wav, active)
            require(job["model"] in self.weights.verified())
        except Exception:
            status, data = "error", []
        elapsed = time.monotonic() - started
        peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * 1024
        result = dict(job, status=status, data=data, elapsed=elapsed, rss=peak)
        try:
            parse_result(json.dumps(result).encode(), job)
        except ValueError:
            result.update(status="error", data=[])
        require(read(path) == raw)
        publish(target, json.dumps(result).encode())


def main():
    try:
        require_limits("worker")
    except LimitError as exc:
        raise SystemExit(str(exc)) from None
    os.umask(0o077)
    os.nice(10)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (4 << 20, 4 << 20))
    try:
        worker = Worker(os.environ["RADIO_MODE"], Path("/inbox"), Path("/results"), Path("/models"))
    except Exception:
        raise SystemExit("Check worker mode, ownership and private mount permissions") from None
    while True:
        try:
            worker.step()
        except (ValueError, OSError):
            pass  # failed heartbeat expires, no private diagnostics
        time.sleep(1)


if __name__ == "__main__":
    main()

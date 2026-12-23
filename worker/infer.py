"""Run exactly one native engine. Never put transcript data on its command line."""
import json
import re
import subprocess
import tempfile
import time
import wave
from pathlib import Path

from radio.contract import decode, require
from radio.pcm import WAV_HEADER, upsample_2x, wav_header


def resample(wav: bytes, duration: float) -> bytes:
    """Little-endian 8 kHz mono to 16 kHz, preserving every original sample."""
    # The worker accepts only the recorder's exact format, without extra chunks.
    n, partial = divmod(len(wav) - WAV_HEADER.size, 2)
    require(not partial and 0 < n <= 720000 and abs(n / 8000 - duration) < 1e-6)
    require(wav[:WAV_HEADER.size] == wav_header(len(wav)))
    return upsample_2x(wav[WAV_HEADER.size:])


def segments(raw: bytes, duration: float):
    parts = decode(raw).get("transcription")
    require(type(parts) is list and len(parts) <= 512)
    spans = []
    # The engine clamps an end time to the audio, in whole 10 ms steps, but
    # can still invent a segment that starts there or later. No audio supports
    # it, so omit that segment instead of failing the whole transcript.
    limit = int(duration * 100 + 1e-6) * 10
    for part in parts:
        require(type(part) is dict and type(part.get("offsets")) is dict)
        lo, hi = part["offsets"].get("from"), part["offsets"].get("to")
        require(type(lo) is int and type(hi) is int and 0 <= lo and 0 <= hi <= duration * 1000 + 20)
        require(type(part.get("text")) is str)
        if lo >= limit:
            continue
        require(lo <= hi)
        words = " ".join(part["text"].split())
        if not words or re.fullmatch(r"\[.*?\]|\(.*?\)", words):
            continue
        start = lo / 1000
        end = min(duration, hi / 1000)
        require(start < end)
        spans.append(dict(start=start, end=end, text=words))
    return ("ok", spans) if spans else ("unintelligible", [])


def select(raw, count):
    require(type(count) is int and 1 <= count <= 16 and len(raw) == 2 and raw[1:] == b"\n")
    if raw == b"X\n":
        return []
    index = raw[0] - ord("A")
    require(0 <= index < count)
    return [index]


def execute(args, stdin, stdout, active):
    with subprocess.Popen(args, stdin=stdin, stdout=stdout, stderr=subprocess.DEVNULL,
                          env={"LC_ALL": "C", "OMP_NUM_THREADS": "1"}) as child:
        try:
            deadline = time.monotonic() + 180
            while child.poll() is None:
                require(active() and time.monotonic() < deadline)
                time.sleep(0.2)
            require(child.returncode == 0)
        finally:
            if child.poll() is None:
                child.kill()


def infer(job, model: Path, wav: bytes | None, active=lambda: True):
    binaries = Path("/usr/local/bin")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        if job["kind"] == "speech":
            pcm = resample(wav, job["data"])
            if not any(pcm):
                return "silent", []
            src = root / "in.wav"
            with wave.open(str(src), "wb") as out:
                out.setparams((1, 2, 16000, 0, "NONE", ""))
                out.writeframes(pcm)
            execute([binaries / "whisper-cli", "-m", model, "-t", "1", "-ng", "-l", "en",
                     "-f", src, "-oj", "-of", root / "out"],
                    subprocess.DEVNULL, subprocess.DEVNULL, active)
            with (root / "out.json").open("rb") as f:
                return segments(f.read(262145), job["data"])
        with tempfile.TemporaryFile() as prompt, tempfile.TemporaryFile() as reply:
            quotes = {chr(65 + i): s for i, s in enumerate(job["data"])}
            prompt.write(json.dumps(quotes, ensure_ascii=False).encode() + b"\n")
            prompt.seek(0)
            execute([binaries / "relay-select", model, str(len(quotes))], prompt, reply, active)
            reply.seek(0)
            return "ok", select(reply.read(3), len(quotes))

"""Versioned, bounded JSON protocol for the private, untrusted inference worker."""
import datetime
import json
import math
import re
import time
import unicodedata

ENGINE_VERSION = "whisper.cpp-1.9.6+llama.cpp-1.2.0-relay3"
LIMIT = 256 * 1024
SPEECH = {"tiny.en", "base.en"}
MODELS = SPEECH | {"qwen"}
COMMON = {"token", "mode", "source", "revision", "kind", "model", "sha256"}


def require(ok):
    if not ok:
        raise ValueError("Invalid worker message")


def unique_object(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def decode(raw: bytes) -> dict:
    require(isinstance(raw, bytes) and 0 < len(raw) <= LIMIT)
    try:
        obj = json.loads(raw.decode(), object_pairs_hook=unique_object)
    except (ValueError, RecursionError, OverflowError):
        raise ValueError("Invalid worker JSON") from None
    require(type(obj) is dict)
    return obj


def number(n):
    return type(n) in (int, float) and 0 <= n < 1e12 and math.isfinite(n)


def text(s, limit):
    return (type(s) is str and bool(s.strip()) and
            not any(unicodedata.category(c).startswith("C") for c in s)
            and len(s.encode()) <= limit)


def parse_job(raw: bytes) -> dict:
    job = decode(raw)
    require(job.keys() == COMMON | {"data"} and all(type(job[k]) is str for k in COMMON))
    require(re.fullmatch("[a-f0-9]{32}", job["token"]))
    require(job["mode"] in ("demo", "hardware"))
    require(re.fullmatch("[a-f0-9]{64}", job["revision"]))
    require(re.fullmatch("[a-f0-9]{64}", job["sha256"]))
    data = job["data"]
    if job["kind"] == "speech":
        require(re.fullmatch("[a-f0-9]{32}", job["source"]))
        require(job["model"] in SPEECH)
        require(number(data) and 0 < data <= 90)
    else:
        require(job["kind"] == "summary" and job["model"] == "qwen")
        require(datetime.date.fromisoformat(job["source"]).isoformat() == job["source"])
        require(type(data) is list and 1 <= len(data) <= 16)
        require(all(text(s, 256) for s in data))
    return job


def parse_result(raw: bytes, job: dict) -> dict:
    obj = decode(raw)
    require(obj.keys() == COMMON | {"status", "data", "elapsed", "rss"})
    require(all(obj[k] == job[k] for k in COMMON))
    require(number(obj["elapsed"]) and obj["elapsed"] <= 240)
    require(type(obj["rss"]) is int and 0 <= obj["rss"] <= 4 << 30)
    data = obj["data"]
    require(type(data) is list)
    if obj["status"] != "ok":
        require(obj["status"] == "error" or
                (job["kind"] == "speech" and obj["status"] in ("silent", "unintelligible")))
        require(not data)
    elif job["kind"] == "speech":
        require(0 < len(data) <= 512)
        last = 0
        for span in data:
            require(type(span) is dict and span.keys() == {"start", "end", "text"})
            require(number(span["start"]) and number(span["end"]))
            require(last <= span["start"] < span["end"] <= job["data"])
            require(text(span["text"], 2048))
            last = span["end"]
    else:
        require(all(type(n) is int and 0 <= n < len(job["data"]) for n in data))
        require(len(data) <= 1)  # one selected position or an explicit abstention
    return obj


def parse_ready(raw: bytes, mode: str) -> dict:
    obj = decode(raw)
    require(obj.keys() == {"time", "mode", "models", "hashes"} and obj["mode"] == mode)
    require(number(obj["time"]) and -3 <= time.time() - obj["time"] <= 60)
    models = obj["models"]
    require(type(models) is dict and models.keys() <= MODELS)
    hashes = obj["hashes"]
    require(type(hashes) is dict and hashes.keys() == models.keys())
    require(all(type(h) is str and re.fullmatch("[a-f0-9]{64}", h) for h in hashes.values()))
    require(all(type(v) is int and 0 < v <= 2 << 30 for v in models.values()))
    return obj

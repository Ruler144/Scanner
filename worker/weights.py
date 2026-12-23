"""Only local, reviewed files. No Hub client in the worker."""
import hashlib
import os
import re
from pathlib import Path

from radio.contract import decode, require
from radio.jobfiles import check_directory, check_file, read

SOURCES = {
    "tiny.en": ("ggerganov/whisper.cpp", "ggml-tiny.en.bin", "mit"),
    "base.en": ("ggerganov/whisper.cpp", "ggml-base.en.bin", "mit"),
    "qwen": ("Qwen/Qwen2.5-1.5B-Instruct-GGUF", "qwen2.5-1.5b-instruct-q4_k_m.gguf", "apache-2.0"),
}


def check_pin(name, pin):
    repo, filename, license_id = SOURCES[name]
    require(type(pin) is dict and pin.keys() == {
        "repo", "filename", "license", "revision", "size", "sha256",
    })
    require((pin["repo"], pin["filename"], pin["license"]) == (repo, filename, license_id))
    require(type(pin["size"]) is int and 0 < pin["size"] <= 2 << 30)
    for field, length in (("revision", 40), ("sha256", 64)):
        require(type(pin[field]) is str and len(pin[field]) == length
                and re.fullmatch("[a-f0-9]+", pin[field]))


def identity(st):
    check_file(st, 2 << 30)
    return st.st_dev, st.st_ino, st.st_size, st.st_ctime_ns


class Weights:
    def __init__(self, root: Path):
        self.active = {}
        self.root = root
        check_directory(root)
        try:
            verified = decode(read(root / "verified.json"))
        except (OSError, ValueError):
            return
        for name in SOURCES:
            try:
                pin = verified.get(name)
                check_pin(name, pin)
                path = root / pin["filename"]
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as stream:
                    stamp = identity(os.fstat(fd))
                    require(stamp[2] == pin["size"])
                    require(hashlib.file_digest(stream, "sha256").hexdigest() == pin["sha256"])
                    require(identity(path.lstat()) == stamp)
                self.active[name] = (path, pin, stamp)
            except (ValueError, OSError):
                continue

    def verified(self):
        for name, (path, pin, stamp) in self.active.copy().items():
            try:
                require(identity(path.lstat()) == stamp)
            except (ValueError, OSError):
                del self.active[name]
        return self.active

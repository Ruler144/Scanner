"""Receiver boundary. Times are monotonic seconds except for UTC epoch start."""
from dataclasses import dataclass
from threading import Event
from typing import Protocol


@dataclass(frozen=True)
class Channel:
    name: str = ""
    system: str = ""
    department: str = ""
    site: str = ""
    talkgroup: str = ""
    unit: str = ""
    hz: int | None = None
    modulation: str = ""
    kind: str = "unknown"  # trunked / conventional / unknown


@dataclass(frozen=True)
class Clip:
    start: float
    channel: Channel
    flags: tuple[str, ...]
    pcm: bytes  # mono signed little-endian 16-bit 8000 Hz


class Sink(Protocol):
    def status(self, xml: bytes) -> bool | None: ...  # True while excluded
    def audio(self, pcm: bytes, gap: bool = False) -> None: ...
    def archive_audio(self, pcm: bytes, gap: bool = False) -> None: ...
    def connection(self, online: bool) -> None: ...


class Receiver(Protocol):
    def run(self, sink: Sink, stop: Event) -> None: ...

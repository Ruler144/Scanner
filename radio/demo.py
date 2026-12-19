"""Fabricated channel snapshots and local audio. No sockets or audio files."""
import audioop
import math
import struct
import time
from array import array
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import lru_cache
from threading import Event

from .model import Sink
from .rtp import RTPStream

FRAME_MS = 20
POLL_MS = 250
SLOT_FRAMES = 600
SEED_SECONDS = 120


@dataclass(frozen=True)
class Station:
    name: str
    department: str
    mhz: str
    tg: str = ""
    unit: str = ""

    def xml(self, quiet: bool = False) -> bytes:
        mute = "Mute" if quiet else "Unmute"
        unit = f"UID {self.unit}" if self.unit else "None"
        if self.tg:
            # The explicit U_Id on TGID is an optional synthetic extension.
            # SDS v2.00 p.20 documents this field on ConvFrequency only.
            mode, screen, system, kind = "Trunk Scan", "trunk_scan", "MOSWIN", "P25 Trunk"
            uid = f' U_Id="{unit}"' if self.unit else ""
            radio = (f'<TGID Name="{self.name}" TGID="TGID:{self.tg}"{uid}/>'
                     f'<Site Name="Oak Ridge" Mod="NFM"/>'
                     f'<SiteFrequency Freq=" {self.mhz}MHz"/>')
        else:
            mode, screen = "Scan Mode", "conventional_scan"
            system, kind = "Local VHF", "Conventional"
            radio = (f'<ConvFrequency Name="{self.name}" Freq=" {self.mhz}MHz" '
                     f'Mod="NFM" U_Id="{unit}"/>')
        return (f'<?xml version="1.0" encoding="utf-8"?>'
                f'<ScannerInfo Mode="{mode}" V_Screen="{screen}">'
                f'<System Name="{system}" SystemType="{kind}"/>'
                f'<Department Name="{self.department}"/>{radio}'
                f'<Property Mute="{mute}"/></ScannerInfo>').encode()


NORTH = Station("North Dispatch", "County Fire", "851.2125", "3401", "52018")
EAST = Station("East Patrol", "Public Safety", "851.2125", "3402", "71320")
CREEK = Station("Creek Rescue", "Emergency Services", "154.4300", unit="2184")
HARBOR = Station("Harbor Ops", "Marine", "156.4500")
WEST = Station("West Dispatch", "County Fire", "853.8875", "3404", "52031")
TRANSIT = Station("Transit Control", "Public Works", "852.9375", "3466")
MEDICAL = Station("Medic Dispatch", "County EMS", "852.7125", "3430", "60421")
# Lengths in 20 ms frames. Each slot is 12 seconds including the quiet interval.
SCHEDULE = (
    (NORTH, 510), (EAST, 453), (CREEK, 380), (MEDICAL, 512), (HARBOR, 283),
    (NORTH, 410), (TRANSIT, 430), (WEST, 474), (CREEK, 325), (EAST, 488),
)


@lru_cache(maxsize=16)
def _tone(hz: int) -> bytes:
    """A soft, bell-like 320 ms note with a rounded attack and release."""
    samples = array("h")
    for i in range(2560):
        phase = math.tau * hz * i / 8000
        wave = math.sin(phase) + .25 * math.sin(phase * 2)
        env = min(i / 100, (2559 - i) / 400, 1) * math.exp(-i / 1500)
        samples.append(round(3600 * wave * env))
    return audioop.lin2ulaw(samples.tobytes(), 2)


def _payload(index: int, offset: int) -> bytes:
    scale = (294, 330, 392, 440, 494, 587, 659, 784)
    note, phase = divmod(offset, 16)
    if note % 5 == 4:
        return b"\xff" * 160
    step = (0, 2, 3, 1, 0, 3, 5, 1, 0, 0)[note % 10]
    return _tone(scale[(step + index) % len(scale)])[phase*160:(phase+1)*160]


def frames(*, status_loss: bool = False) -> Iterator[tuple[bytes | None, bytes]]:
    """One repeatable cycle. XML and real RTP headers enter the normal decoders."""
    seq = 65500
    ts = 0xFFFFFC00
    for index, (station, duration) in enumerate(SCHEDULE):
        poll = 0
        for offset in range(SLOT_FRAMES):
            # The scanner is sampled at the poll instant. It never announces
            # an onset or closure merely because the synthetic sound changed.
            quiet = offset >= duration or 136 <= offset < 146
            xml = None
            if offset * FRAME_MS >= poll:
                at = poll // FRAME_MS
                if not (status_loss and index == 6 and 200 <= at < 310):
                    xml = station.xml(at >= duration or 136 <= at < 146)
                poll += POLL_MS
            payload = b"\xff" * 160 if quiet else _payload(index, offset)
            header = struct.pack("!BBHII", 0x80, 0, seq, ts, 0x7812)
            yield xml, header + payload
            seq = (seq + 1) % 65536
            ts = (ts + 160) % (1 << 32)


def events(*, status_loss: bool = False) -> Iterator[tuple[int, bytes | None, bytes]]:
    """Interleave 250 ms GSI and 20 ms RTP on their own exact deadlines."""
    for n, (xml, packet) in enumerate(frames(status_loss=status_loss)):
        at = n * FRAME_MS
        if xml:
            yield at - at % POLL_MS, xml, b""
        yield at, None, packet


def _send(sink: Sink, stream: RTPStream, xml: bytes | None, packet: bytes) -> None:
    if xml:
        sink.status(xml)
    else:
        for pcm, gap in stream.feed(packet):
            sink.audio(pcm, gap)


def seed(sink: Sink, advance: Callable[[float], None]) -> None:
    """Replay two minutes at a virtual clock, without sleeping or networking."""
    stream = RTPStream()
    previous = 0
    for at, xml, packet in events():
        advance((at - previous) / 1000)
        _send(sink, stream, xml, packet)
        previous = at
    advance(SEED_SECONDS - previous / 1000)


class Demo:
    def run(self, sink: Sink, stop: Event) -> None:
        sink.connection(True)
        try:
            while not stop.is_set():
                stream = RTPStream()
                start = time.monotonic()
                for at, xml, packet in events(status_loss=True):
                    remaining = start + at / 1000 - time.monotonic()
                    if stop.wait(max(remaining, 0)):
                        return
                    if remaining < -.1:
                        start -= remaining  # avoid bursts after a long scheduler stall
                    _send(sink, stream, xml, packet)
                stop.wait(max(0, start + SEED_SECONDS - time.monotonic()))
        finally:
            sink.connection(False)

"""RTP v2, static payload type 0. Exactly one SSRC per RTSP session."""
import audioop
import struct
import sys

_HEADER = struct.Struct("!BBHII")
REORDER = 3
MAX_PAYLOAD = 1600  # no more than 200 ms at 8 kHz
MAX_DATAGRAM = 2048


class RTPStream:
    """Bound reordering by sequence distance, conceal short losses with silence."""

    def __init__(self, ssrc: int | None = None) -> None:
        self._ssrc = ssrc
        self._excluded = False
        self._next: int | None = None
        self._timestamp: int | None = None
        self._pending: dict[int, tuple[int, bytes]] = {}

    def exclude(self, active: bool) -> None:
        """Drop undecided packets at both edges without resetting replay order."""
        if self._excluded != active:
            self._excluded = active
            self._drain(True, discard=True)

    def feed(self, datagram: bytes) -> list[tuple[bytes, bool]]:
        """Return (PCM16 little endian, discontinuity) for each ready packet."""
        n = len(datagram)
        if not _HEADER.size < n <= MAX_DATAGRAM:
            return []
        flags, payload, seq, ts, ssrc = _HEADER.unpack_from(datagram)
        if flags >> 6 != 2 or payload & 0x7f != 0:
            return []
        start = _HEADER.size + 4 * (flags & 15)
        if flags & 0x10:  # extension header followed by N 32-bit words
            if start + 4 > n:
                return []
            words = int.from_bytes(datagram[start + 2:start + 4], "big")
            start += 4 + 4 * words
        if flags & 0x20:
            if datagram[-1] == 0:
                return []
            n -= datagram[-1]
        if not 1 <= n - start <= MAX_PAYLOAD:
            return []

        if self._ssrc is None:
            self._ssrc = ssrc
        if self._ssrc != ssrc:
            return []
        if self._next is None:
            self._next = seq
        distance = (seq - self._next) % (1 << 16)
        if distance >= 1 << 15 or seq in self._pending:
            return []  # other stream, late packet or duplicate
        data = b"\xff" * (n - start) if self._excluded else datagram[start:n]
        self._pending[seq] = ts, data
        return self._drain(False)

    def flush(self) -> list[tuple[bytes, bool]]:
        """Release the tail if no further packets arrive after a loss."""
        return self._drain(True)

    def _drain(self, force: bool, discard: bool = False) -> list[tuple[bytes, bool]]:
        frames = []
        while self._pending:
            gap = self._next not in self._pending
            if gap:
                # A large jump skips missing numbers in constant bounded work.
                offsets = [(s - self._next) % 65536 for s in self._pending]
                if not force and max(offsets) < REORDER:
                    break
                self._next = (self._next + min(offsets)) % 65536
            ts, data = self._pending.pop(self._next)
            self._next = (self._next + 1) % 65536
            missing = 0 if self._timestamp is None else (ts - self._timestamp) % (1 << 32)
            if missing >= 1 << 31:  # replay/overlap. Don't rewind the sample clock.
                continue
            self._timestamp = (ts + len(data)) % (1 << 32)
            if discard:
                continue
            pcm = audioop.ulaw2lin(data, 2)
            if sys.byteorder == "big":
                pcm = audioop.byteswap(pcm, 2)
            silence = bytes(2 * min(missing, MAX_PAYLOAD))
            frames.append((silence + pcm, gap or bool(missing)))
        return frames

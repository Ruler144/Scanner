"""Single receiver thread. Only UTC labels leave this monotonic state machine."""
from collections.abc import Callable
from dataclasses import replace

from .model import Channel, Clip
from .status_xml import Snapshot, parse_status

RATE = 16000  # bytes/second
STALE = 1.5
LIMIT = 90 * RATE


def _identity(ch: Channel) -> tuple:
    if ch.kind == "trunked" and ch.talkgroup:
        return ch.kind, ch.system, ch.talkgroup
    return ch.kind, ch.system, ch.department, ch.name, ch.hz, ch.modulation


class Segmenter:
    def __init__(self, emit: Callable[[Clip], None], pre: float, delay: float):
        if not (0 <= pre <= 2 and 0 <= delay <= 5):
            raise ValueError("invalid segment timing")
        self._emit = emit
        self._pre = int(pre * 8000) * 2
        self._delay = delay
        self._clip: Channel | None = None
        self._start = 0.0
        self._pcm = bytearray()
        self._flags: set[str] = set()
        self._lead = bytearray()
        self.flush()

    def _finish(self) -> None:
        if self._clip is None:
            return
        clip = Clip(self._start, self._clip, tuple(sorted(self._flags)), bytes(self._pcm))
        self._clip = None
        self._pcm.clear()
        self._flags.clear()
        self._emit(clip)

    def _clear_lead(self) -> None:
        self._lead.clear()
        self._lead_gap = 0

    def flush(self) -> None:
        self._finish()
        self._clear_lead()
        self._last_status = float("-inf")
        self._quiet_since: float | None = None
        self.channel = Channel()
        self.state = "stale"

    def _expire_tail(self, now: float) -> None:
        if self._quiet_since is not None and now - self._quiet_since >= self._delay:
            self._finish()

    def _transition(self, snapshot: Snapshot, now: float) -> None:
        new = snapshot.channel
        state = snapshot.state
        self._expire_tail(now)
        if state != self.state and {state, self.state} & {"stale", "encrypted"}:
            if self._clip and state == "stale":
                self._flags.add("status_gap")
            self._finish()
            self._clear_lead()
            self._quiet_since = None
        if self.channel.kind != "unknown" and _identity(self.channel) != _identity(new):
            # Do not carry a known channel's pre-roll through a blank scan screen.
            self._clear_lead()
        if new.kind != "unknown" or state == "receiving":
            if self._clip and _identity(self._clip) != _identity(new):
                self._finish()
        if state == "quiet":
            if self._quiet_since is None:
                self._quiet_since = now
            self._expire_tail(now)
        elif state == "receiving":
            self._quiet_since = None
        self.state, self.channel = state, new

    def status(self, xml: bytes, now: float) -> None:
        if now < self._last_status:
            raise ValueError("late snapshot")
        snapshot = parse_status(xml)
        # An absent mute value is not evidence that encryption has cleared.
        if self.state == "encrypted" and snapshot.state == "stale":
            return
        if self.state in ("receiving", "quiet") and now - self._last_status >= STALE:
            self._transition(Snapshot(Channel(), "stale"), now)
        self._transition(snapshot, now)
        self._last_status = now

    def _begin(self, utc: float) -> None:
        ch = self.channel
        self._clip = ch
        self._start = utc - len(self._lead) / RATE
        self._pcm.extend(self._lead)
        if self._lead_gap > 0:
            self._flags.add("packet_gap")
        self._clear_lead()
        if self.state == "stale":
            self._flags.add("stale_status")
        elif (not ch.system or ch.kind == "unknown"
              or (ch.kind == "trunked" and not ch.talkgroup)
              or (ch.kind == "conventional" and not ch.hz)):
            self._flags.add("incomplete_identity")

    def _check_metadata(self) -> None:
        if self._clip is None or self.state != "receiving":
            return
        if self.channel.unit != self._clip.unit:
            # A partial/conflicting unit ID should not identify the whole WAV.
            self._clip = replace(self._clip, unit="")
            self._flags.add("unit_uncertain")
        if self.channel.hz != self._clip.hz:
            self._flags.add("frequency_changed")

    def _buffer(self, frame: bytes, gap: bool) -> None:
        self._lead.extend(frame)
        if len(self._lead) > self._pre:
            del self._lead[:len(self._lead) - self._pre]
        self._lead_gap = self._pre if gap else max(0, self._lead_gap - len(frame))

    def audio(self, pcm: bytes, gap: bool, now: float, utc: float) -> bytes:
        if not pcm or len(pcm) % 2:
            raise ValueError("expected whole PCM16 samples")
        if self.state == "encrypted":
            return bytes(len(pcm))
        if now - self._last_status >= STALE:
            self._transition(Snapshot(Channel(), "stale"), now)
        if self.state == "stale":
            # Without a gate, only exact digital silence can safely count as idle.
            if pcm.count(0) != len(pcm):
                self._quiet_since = None
            elif self._quiet_since is None:
                self._quiet_since = now
        self._expire_tail(now)
        self._check_metadata()
        offset = 0
        while offset < len(pcm):
            if self._clip is None:
                if self._quiet_since is not None:
                    self._buffer(pcm[offset:], gap)
                    break
                self._begin(utc + offset / RATE)
            n = min(LIMIT - len(self._pcm), len(pcm) - offset)
            self._pcm.extend(pcm[offset:offset + n])
            offset += n
            if gap:
                self._flags.add("packet_gap")
            if len(self._pcm) == LIMIT:
                self._flags.add("duration_limit")
                self._finish()
        return pcm

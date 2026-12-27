"""Resolve ordered PCM between independent GSI reports. Single receiver thread."""
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace

from .model import Channel, Clip
from .pcm import rms
from .status_xml import Snapshot, parse_status

RATE = 16000  # bytes/second
STALE = 1.5
LIMIT = 90 * RATE
WINDOW = .75  # one poll plus the response timeout
MAX_BLOCKS = 128
BLOCK = 320  # up to 20 ms of mono 16-bit samples


@dataclass(frozen=True, slots=True)
class _Frame:
    media_time: float
    arrival: float
    utc: float
    pcm: bytes
    gap: bool
    level: int


def _identity(ch: Channel) -> tuple:
    if ch.kind == "trunked" and ch.talkgroup:
        return ch.kind, ch.system, ch.talkgroup
    return ch.kind, ch.system, ch.department, ch.name, ch.hz, ch.modulation


def _incomplete(ch: Channel) -> bool:
    if ch.kind == "trunked":
        return not (ch.system and ch.talkgroup)
    return not (ch.system and ch.department and ch.name and ch.hz and ch.modulation)


def _signal(frame: _Frame, state: str) -> bool:
    # A confirmed open squelch supports quieter signals. With no such evidence
    # apply a higher energy floor. Digital silence and loss padding never trigger.
    return frame.level >= (64 if state == "receiving" else 96)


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
        self._pending: deque[_Frame] = deque()
        self._clear_pending()
        self._clear_lead()
        self._quiet_since: float | None = None
        self._muted = False
        self._last_status = self._last_audio = self._switched_at = float("-inf")
        self._uncertain_until = float("-inf")
        self._sample = 0
        self._origin: float | None = None
        self.channel = Channel()
        self.state = "stale"

    @property
    def capturing(self) -> bool:
        return self._clip is not None or any(_signal(f, self.state) for f in self._pending)

    @property
    def uncertain(self) -> bool:
        if self.state == "encrypted":
            return False
        return (self.state == "stale" or _incomplete(self.channel) or self._lagged
                or self._last_audio - self._last_status > .5
                or self._last_audio < self._uncertain_until
                or any(f.media_time + .002 < self._switched_at for f in self._pending)
                or bool(self._flags & {"stale_status", "uncertain_channel", "incomplete_identity"})
                or (self.state == "quiet" and any(_signal(f, "quiet") for f in self._pending)))

    def _finish(self) -> None:
        if self._clip is None:
            return
        clip = Clip(self._start, self._clip, tuple(sorted(self._flags)), bytes(self._pcm))
        self._clip = None
        self._pcm.clear()
        self._flags.clear()
        self._muted = False
        self._emit(clip)

    def _clear_lead(self) -> None:
        self._lead.clear()
        self._lead_gap = 0

    def _clear_pending(self) -> None:
        self._pending.clear()
        self._pending_bytes = 0
        self._lagged = False

    def flush(self) -> None:
        self._resolve(None, self._last_audio, final=True)
        self._finish()
        self._clear_lead()
        self._last_status = self._last_audio = self._switched_at = float("-inf")
        self._uncertain_until = float("-inf")
        self._sample = 0
        self._origin = None
        self._quiet_since = None
        self.channel = Channel()
        if self.state != "encrypted":
            self.state = "stale"

    def _expire_tail(self, now: float) -> None:
        if self._quiet_since is not None and now - self._quiet_since >= self._delay:
            self._finish()

    def _resolve(self, following: Snapshot | None, now: float, *, final: bool = False) -> None:
        """Decide only the interval since the last report, exactly once."""
        state, ch = self.state, self.channel
        if self._lagged:
            state, ch = "stale", Channel()
        elif following and state != "stale":
            if _identity(ch) != _identity(following.channel):
                # Adjacent sample-aligned snapshots can support a single block.
                # Across a real poll interval no switch instant is known.
                aligned = self._pending_bytes <= BLOCK and now - self._last_status <= .020001
                if not aligned:
                    state, ch = "uncertain", Channel()
            elif state == "quiet" and following.state == "receiving":
                # The later report corroborates the channel and supplies the
                # active unit. Never borrow a unit from a muted snapshot.
                state, ch = "onset", following.channel

        # The final poll has no successor to corroborate the pending sound.
        # Keep the opening squelch evidence for the energy threshold only.
        tail = final and state in ("receiving", "quiet")
        if tail:
            ch = Channel()

        for frame in self._pending:
            # A reordered RTP block can emerge after the GSI boundary while
            # belonging to the unresolved interval on the sample clock.
            if frame.media_time + .002 < self._switched_at:
                self._consume(frame, "uncertain", Channel(), tail=tail)
            else:
                self._consume(frame, state, ch, tail=tail)
        self._clear_pending()

    def _transition(self, snapshot: Snapshot, now: float) -> None:
        new, state = snapshot.channel, snapshot.state
        if state == "encrypted":
            self._clear_pending()
        elif state == "stale":
            # Expiry is not a corroborating scanner report, even for one block.
            self._resolve(None, now, final=True)
        else:
            self._resolve(snapshot, now)
        self._expire_tail(now)
        already_unknown = state == "stale" and "stale_status" in self._flags
        if (state != self.state and {state, self.state} & {"stale", "encrypted"}
                and not already_unknown):
            if self._clip and state == "stale":
                self._flags.add("status_gap")
            self._finish()
            self._clear_lead()
            self._quiet_since = None
        if _identity(self.channel) != _identity(new):
            self._switched_at = now
            if self.channel.kind != "unknown":
                self._clear_lead()
        elif state == self.state == "receiving" and self._clip:
            self._check_metadata(new)
        if self._clip and (new.kind != "unknown" or state == "receiving"):
            # Keep an unobserved quiet burst together across repeated muted polls.
            if _identity(self._clip) != _identity(new) and not (
                    self._clip.kind == "unknown" and state == "quiet"):
                self._finish()
        if state == "quiet":
            self._muted = self._clip is not None
            if self._quiet_since is None:
                self._quiet_since = now
            self._expire_tail(now)
        self.state, self.channel = state, new

    def status(self, xml: bytes, now: float) -> None:
        if now < max(self._last_status, self._last_audio):
            raise ValueError("late snapshot")
        snapshot = parse_status(xml)
        if self.state == "encrypted" and not snapshot.explicit_clear:
            self._last_status = now
            return
        if (self.state in ("receiving", "quiet") and now - self._last_status >= STALE
                and snapshot.state != "encrypted"):
            self._transition(Snapshot(Channel(), "stale"), now)
        self._transition(snapshot, now)
        self._last_status = now

    def _begin(self, utc: float, ch: Channel, state: str) -> None:
        self._clip = ch
        self._start = utc - len(self._lead) / RATE
        self._pcm.extend(self._lead)
        if self._lead_gap > 0:
            self._flags.add("packet_gap")
        self._clear_lead()
        if state == "stale":
            self._flags.add("stale_status")
        elif state in ("uncertain", "quiet"):
            self._flags.add("uncertain_channel")
        elif _incomplete(ch):
            self._flags.add("incomplete_identity")

    def _check_metadata(self, ch: Channel) -> None:
        if self._clip is None:
            return
        if _identity(ch) != _identity(self._clip):
            self._finish()
            return
        if ch.unit != self._clip.unit:
            if self._muted and ch.unit and self._clip.unit:
                self._finish()
                return
            self._clip = replace(self._clip, unit="")
            self._flags.add("unit_uncertain")
        if ch.hz != self._clip.hz:
            self._flags.add("frequency_changed")

    def _buffer(self, pcm: bytes, gap: bool) -> None:
        self._lead.extend(pcm)
        if len(self._lead) > self._pre:
            del self._lead[:len(self._lead) - self._pre]
        self._lead_gap = self._pre if gap else max(0, self._lead_gap - len(pcm))

    def _quiet_reply(self, frame: _Frame, state: str, ch: Channel) -> None:
        """Sound after a confirmed mute may already be the next speaker."""
        if state == "onset":
            # The next report announced who is speaking. Start their recording
            # at the first sound, or clear the unit if either one is unknown.
            if any(frame.pcm) and ch.unit != self._clip.unit:
                self._check_metadata(ch)
                if self._clip is None:
                    self._quiet_since = None
                    self._begin(frame.utc, ch, state)
        elif _signal(frame, "receiving"):
            # Loud enough for an open squelch, but muted at both reports. Keep
            # it here. The flag hides the unit, as nothing shows who spoke. The
            # stored unit can still split off a different one announced later.
            self._flags.add("unit_uncertain")

    def _consume(self, frame: _Frame, state: str, ch: Channel, *, tail: bool = False) -> None:
        self._expire_tail(frame.arrival)
        if ((tail or state in ("stale", "uncertain")) and self._clip is not None
                and self._clip != ch):
            # Digital silence may finish the prefix. Split at the first sound
            # even when an expired decision window forced early eviction.
            # A quiet continuation must never inherit the prefix's identity.
            if any(frame.pcm):
                self._finish()
                self._begin(frame.utc, ch, "stale" if state == "stale" else "uncertain")
            else:
                tail = False
        # Late polls disqualify identity, but until status expires the last
        # open squelch still supports the quieter recording threshold.
        meaningful = _signal(frame, self.state if state == "stale" else state)
        if meaningful:
            if state == "quiet":
                ch = Channel()
            if state in ("uncertain", "quiet", "stale"):
                # Keep a recently resolved ambiguous boundary visible to the UI.
                self._uncertain_until = self._last_audio + 1
            self._check_metadata(ch)
            self._quiet_since = None
            self._muted = False
        else:
            if self._muted and self._clip and state in ("onset", "quiet"):
                self._quiet_reply(frame, state, ch)
            if self._quiet_since is None:
                self._quiet_since = frame.arrival

        offset = 0
        while offset < len(frame.pcm):
            if self._clip is None:
                if not meaningful:
                    self._buffer(frame.pcm[offset:], frame.gap)
                    break
                self._begin(frame.utc + offset / RATE, ch, "uncertain" if tail else state)
            if tail:
                self._flags.update(("uncertain_channel", "unconfirmed_tail"))
            n = min(LIMIT - len(self._pcm), len(frame.pcm) - offset)
            self._pcm.extend(frame.pcm[offset:offset + n])
            offset += n
            if frame.gap:
                self._flags.add("packet_gap")
            if len(self._pcm) == LIMIT:
                self._flags.add("duration_limit")
                self._finish()

    def _hold(self, frame: _Frame) -> None:
        # Never evict meaningful undecided samples, even with zero user pre-roll.
        while self._pending and (
            len(self._pending) >= MAX_BLOCKS
            or self._pending_bytes + len(frame.pcm) > RATE * WINDOW
            or frame.arrival - self._pending[0].arrival >= WINDOW
        ):
            old = self._pending.popleft()
            self._pending_bytes -= len(old.pcm)
            self._lagged = True
            self._consume(old, "stale", Channel())
        self._pending.append(frame)
        self._pending_bytes += len(frame.pcm)

    def audio(self, pcm: bytes, gap: bool, now: float, utc: float) -> bytes:
        if not pcm or len(pcm) % 2:
            raise ValueError("expected whole PCM16 samples")
        if self.state == "encrypted":
            return bytes(len(pcm))
        if self.state != "stale" and now - self._last_status >= STALE:
            self._transition(Snapshot(Channel(), "stale"), now)
        if self._clip and self._quiet_since is not None and now - self._quiet_since >= self._delay:
            # Sound below the recording threshold still needs a second report.
            # It may belong to the next channel or precede an exclusion.
            if not any(any(f.pcm) for f in self._pending):
                self._resolve(None, now)
                self._expire_tail(now)
        self._last_audio = now
        if now - self._last_status >= WINDOW:
            self._lagged = True
        # The ordered decoder includes any concealed gap samples. Anchor this
        # sample clock to monotonic time, re-anchoring after long discontinuities.
        if self._origin is None or abs(now - self._origin - self._sample/8000) > .25:
            self._origin = now - self._sample/8000
        for offset in range(0, len(pcm), BLOCK):
            data = pcm[offset:offset + BLOCK]
            media_time = self._origin + self._sample / 8000
            label = utc + (media_time - now)
            self._hold(_Frame(media_time, now, label, data, gap, rms(data)))
            self._sample += len(data)//2
        return pcm

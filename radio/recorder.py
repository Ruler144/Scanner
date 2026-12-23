"""One receiver thread, one bounded writer, no work per connected listener."""
import queue
import sqlite3
import threading
import time
from dataclasses import asdict

from .archive import Archive, StorageLimit
from .config import Config
from .demo import Demo, SEED_SECONDS, seed
from .model import Channel, Clip, Receiver
from .pcm import peak
from .segment import Segmenter


class LiveBuffer:
    """Byte offsets are local to a process. A late client jumps to the live edge."""
    def __init__(self):
        self.data = bytearray()
        self.cursor = 0
        self.lock = threading.Lock()

    def append(self, pcm: bytes):
        with self.lock:
            self.data.extend(pcm)
            self.cursor += len(pcm)
            del self.data[:-48000]

    def clear(self):
        with self.lock:
            self.data.clear()

    def history(self) -> bytes:
        """Last 3 seconds at this instant, left-padded with silence."""
        with self.lock:
            return bytes(self.data).rjust(48000, b"\0")

    def read(self, after: int):
        with self.lock:
            size = self.cursor - after
            if after < 0 or size < 0 or size > min(16000, len(self.data)):
                size = min(4800, len(self.data))
            return self.cursor, bytes(self.data[len(self.data) - size:])


class Recorder:
    def __init__(self, config: Config, archive: Archive, source: Receiver | None = None):
        self.config = config
        self.archive = archive
        if source is None:
            if config.mode == "hardware":
                from .hardware import Hardware
                source = Hardware(config.ip, config.rtp_port)
            else:
                source = Demo()
        self.source = source
        self.segment = Segmenter(self._enqueue, config.pre, config.delay)
        self.live = LiveBuffer()
        self.pending: queue.Queue[Clip | None] = queue.Queue(12)
        self.stop = threading.Event()
        self.writer = threading.Thread(target=self._writer, name="archive", daemon=True)
        self.radio = threading.Thread(target=self._receive, name="receiver", daemon=True)
        self.lock = threading.RLock()
        self.since = time.monotonic()
        self.online = self.seen = False
        self.reconnects = self.gaps = self.invalid = self.dropped = self.saved = 0
        self.last_audio = self.last_status = None
        self.audio_time = self.status_time = float("-inf")
        self.recording = "ready"
        self.failed = False
        self.pending_count = self.write_errors = 0
        self.last_save = None
        self.health = None  # optional non-blocking event sink

    def _event(self, kind):
        if self.health is not None:
            self.health.event(kind, time.time())

    def start(self):
        # Historical demo calls use a virtual clock. Never open a hardware adapter here.
        if self.config.mode == "demo" and self.archive.stats(self.config.days)["count"] == 0:
            self._seed()
        self.writer.start()
        self.radio.start()

    def _seed(self):
        virtual = 0.0
        base = time.time() - SEED_SECONDS
        segment = Segmenter(self._save, self.config.pre, self.config.delay)

        def advance(seconds):
            nonlocal virtual
            virtual += seconds

        class Replay:
            def connection(self, online):
                if not online:
                    segment.flush()

            def status(self, xml):
                segment.status(xml, virtual)

            def audio(self, pcm, gap=False):
                segment.audio(pcm, gap, virtual, base + virtual)

            archive_audio = audio

        seed(Replay(), advance)
        segment.flush()

    def _enqueue(self, clip):
        try:
            self.pending.put_nowait(clip)
            self.pending_count += 1
        except queue.Full:
            self.dropped += 1
            self.recording = "overloaded"
            self._event("drop")

    def _save(self, clip, queued=False):
        try:
            self.archive.save(clip)
        except StorageLimit:
            state = "limited"
        except (OSError, sqlite3.Error):
            state = "error"
        else:
            state = "ready"
        with self.lock:
            if queued:
                self.pending_count -= 1
            self.recording = state
            if state != "ready":
                self.dropped += 1
                self.write_errors += int(state == "error")
                self._event("drop")
            else:
                self.last_save = time.time()
                self.saved += 1

    def _writer(self):
        while (clip := self.pending.get()) is not None:
            self._save(clip, queued=True)

    def _receive(self):
        try:
            self.source.run(self, self.stop)
        finally:
            self.connection(False)
            self.failed = not self.stop.is_set()

    def close(self):
        with self.lock:
            self.stop.set()
        # The receiver drains its reorder queue and flushes the segment
        # before the writer can see the end-of-queue sentinel.
        self.radio.join()
        while self.writer.is_alive():
            try:
                self.pending.put(None, timeout=.25)
                break
            except queue.Full:
                continue
        self.writer.join()

    def connection(self, online: bool):
        with self.lock:
            if self.online != online:
                self._event("online" if online else "offline")
            if not online:
                self.segment.flush()
                self.live.clear()
                self.audio_time = self.status_time = float("-inf")
            elif not self.online:
                self.reconnects += int(self.seen)
                self.seen = True
            self.online = online

    def status(self, xml: bytes) -> bool:
        with self.lock:
            now = time.monotonic()
            try:
                self.segment.status(xml, now)
            except ValueError:
                self.invalid += 1
            else:
                if self.segment.state == "encrypted":
                    self.live.clear()
                self.last_status = time.time()
                self.status_time = now
            return self.segment.state == "encrypted"

    def audio(self, pcm: bytes, gap: bool = False):
        self._audio(pcm, gap, live=True)

    def archive_audio(self, pcm: bytes, gap: bool = False):
        self._audio(pcm, gap, live=False)

    def _audio(self, pcm: bytes, gap: bool, *, live: bool):
        with self.lock:
            if gap:
                self._event("gap")
                self.gaps += 1
            self.audio_time = time.monotonic()
            self.last_audio = time.time()
            safe = self.segment.audio(pcm, gap, self.audio_time, self.last_audio)
            if live and not self.stop.is_set():
                self.live.append(safe)

    def snapshot(self):
        with self.lock:
            now = time.monotonic()
            online = self.online and now - self.audio_time < 3
            state = self.segment.state if online else "offline"
            if online and state != "encrypted" and now - self.status_time > 1.5:
                state = "stale"
            channel = Channel() if state in ("offline", "stale", "encrypted") else self.segment.channel
            recording = self.recording if self.writer.is_alive() else "error"
            saving = self.pending_count > 0
            capturing = self.segment.capturing
            if recording == "ready":
                recording = "recording" if capturing else "saving" if saving else "waiting"
            samples = self.live.history()
            result = dict(
                mode=self.config.mode, online=online, failed=self.failed, state=state,
                capturing=capturing, saving=saving, pending=self.pending_count,
                status_fresh=online and state != "stale" and now - self.status_time <= 1.5,
                uncertain=state == "stale" or self.segment.uncertain,
                last_save=self.last_save, write_errors=self.write_errors,
                recording=recording, channel=asdict(channel), uptime=int(now - self.since),
                last_audio=self.last_audio, last_status=self.last_status, reconnects=self.reconnects,
                gaps=self.gaps, invalid=self.invalid, dropped=self.dropped, saved=self.saved,
            )
        # Compute the 40 ms peak envelope without holding up the receiver lock.
        result["levels"] = [peak(samples[i:i + 640]) for i in range(0, 48000, 640)]
        return result

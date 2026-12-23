"""Synthetic transport teardown through the real recorder, writer, SQLite and WAV."""
from collections import deque
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
import wave

from radio import hardware
from radio.archive import Archive
from radio.config import Config
from radio.demo import CREEK, HARBOR
from radio.model import Channel
from radio.pcm import decode_ulaw
from radio.recorder import Recorder
from radio.segment import Segmenter
from tests.test_poll_timing import A, B, BASE


DENY = A.xml().replace(b'<Property ', b'<Property Encrypted="yes" ')
CLEAR = B.xml().replace(b'<Property ', b'<Property Encrypted="no" ')
# Packet 1 is missing. A duplicate of 2 has a different payload to expose replay.
HELD = [(1, (0, 0xff)), (41, (2, 0x94)), (51, (2, 0x21)), (61, (3, 0x21))]
ORDERED = bytes(640) + decode_ulaw(b"\x94" * 160 + b"\x21" * 160)


def read_wav(archive, row):
    with wave.open(str(archive.path(row["id"])), "rb") as wav:
        return wav.readframes(wav.getnframes())


class ReceiverShutdown(TestCase):
    def replay(self, events):
        root = Path(self.enterContext(TemporaryDirectory()))
        cfg = Config(root, "https://example.invalid", mode="hardware", ip="192.168.88.12",
                     reserve=0)
        archive = Archive(root, cfg.mode, cfg.budget, 0)
        self.addCleanup(archive.close)
        recorder = Recorder(cfg, archive)
        script = deque(events)
        finished = Event()
        wait_for_close = recorder.stop.wait
        now = 1.0
        clock = SimpleNamespace(monotonic=lambda: now, time=lambda: BASE + now)
        peer = (cfg.ip, 22000)

        def stop():
            finished.set()
            if not wait_for_close(5):
                raise TimeoutError("close never signaled stop")
            return True

        def retry(_delay):
            # Only the reconnect scenarios have more input after the error.
            return False if script else stop()

        def select_ready(readers, *_):
            nonlocal now
            tcp, audio, status = readers
            ms, action = script.popleft()
            now = 1 + ms / 1000
            ready = []
            if isinstance(action, bytes):
                poll.return_value.receive.return_value = action
                ready.append(status)
            elif isinstance(action, tuple):
                seq, marker = action
                packet = struct.pack("!BBHII", 128, 0, seq, seq * 160, 4)
                audio.recvfrom.return_value = (packet + bytes([marker]) * 160, peer)
                ready.append(audio)
            elif action == "stop":
                stop()
            elif action in ("control", "deny_control"):
                ready.append(tcp)
                if action == "deny_control":
                    poll.return_value.receive.return_value = DENY
                    ready.append(status)
            elif action == "media":
                audio.recvfrom.side_effect = ConnectionResetError
                ready.append(audio)
            elif action != "idle":
                raise AssertionError(action)
            return ready, [], []

        with (patch.object(hardware.socket, "socket", side_effect=lambda *_: MagicMock()),
              patch.object(hardware.Control, "start", return_value=(peer[1], 4)),
              patch.object(hardware.Control, "receive", side_effect=hardware.ProtocolError),
              patch.object(hardware, "monotonic", clock.monotonic),
              patch.object(hardware, "StatusPoll") as poll,
              patch.object(hardware.select, "select", select_ready),
              patch.object(recorder.stop, "wait", retry),
              patch("radio.recorder.time", clock)):
            recorder.start()
            try:
                self.assertTrue(finished.wait(5))
            finally:
                recorder.close()

        self.assertFalse(script)
        self.assertFalse(recorder.radio.is_alive() or recorder.writer.is_alive())
        self.assertFalse(recorder.failed or recorder.online)
        self.assertEqual((recorder.dropped, recorder.pending_count), (0, 0))
        self.assertEqual(recorder.live.read(-1)[1], b"")
        rows = archive.search(oldest=True)
        self.assertEqual(recorder.saved, len(rows))
        return recorder, [(row, read_wav(archive, row)) for row in rows]

    def check_drain(self, *ending, published=320):
        recorder, rows = self.replay([(0, A.xml()), *HELD, *ending])
        self.assertEqual(recorder.gaps, 1)
        self.assertEqual(recorder.live.cursor, published)
        self.assertEqual(len(rows), 1)
        row, pcm = rows[0]
        self.assertEqual(pcm, ORDERED)
        self.assertEqual(set(row["flags"]), {"packet_gap", "uncertain_channel", "unconfirmed_tail"})
        self.assertEqual((row["kind"], row["talkgroup"], row["unit"]), ("unknown", "", ""))

    def test_stop_before_and_after_reorder_timeout(self):
        self.check_drain((65, "stop"))
        self.check_drain((101, "stop"))
        # Ordinary release while still running remains audible exactly once.
        self.check_drain((86, "idle"), (101, "stop"), published=len(ORDERED))

    def test_control_loss(self):
        self.check_drain((65, "control"))

    def test_media_source_failure(self):
        self.check_drain((65, "media"))

    def test_exclusion_before_during_and_at_teardown(self):
        for events in (
            [(0, DENY), *HELD, (65, "stop")],
            [(0, A.xml()), *HELD, (63, DENY), (65, "media")],
            [(0, A.xml()), *HELD, (65, "deny_control")],
        ):
            with self.subTest(ending=events[-1]):
                recorder, rows = self.replay(events)
                self.assertEqual(rows, [])
                self.assertEqual(recorder.live.cursor, 320)
                self.assertEqual(recorder.segment.state, "encrypted")

    def test_reconnect_does_not_reuse_media_or_identity(self):
        for first in (DENY, A.xml()):
            with self.subTest(excluded=first == DENY):
                recorder, rows = self.replay([
                    (0, first), *HELD, (65, "control"),
                    (1000, CLEAR), (1001, (0, 0x33)), (1021, B.xml()), (1022, "stop")
                ])
                self.assertEqual(recorder.reconnects, 1)
                self.assertEqual(recorder.live.cursor, 640)
                self.assertEqual(len(rows), 1 if first == DENY else 2)
                if first != DENY:
                    self.assertEqual(rows[0][1], ORDERED)
                    self.assertEqual(rows[0][0]["kind"], "unknown")
                last, pcm = rows[-1]
                self.assertEqual(last["talkgroup"], B.tg)
                self.assertEqual(last["flags"], [])
                self.assertEqual(pcm, decode_ulaw(b"\x33" * 160))


class FinalInterval(TestCase):
    def test_lagged_soft_continuation_is_unknown_even_after_eviction(self):
        prefix = struct.pack("<h", 1010) * 160
        # Quiet enough to miss the stale-status trigger, above open squelch.
        soft = struct.pack("<h", 75) * 160
        for pre in (0, .24):
            for ending in ("stop", "late_poll", "deny"):
                with self.subTest(pre=pre, ending=ending):
                    clips = []
                    segment = Segmenter(clips.append, pre, .65)
                    segment.status(A.xml(), 0)
                    for i in range(51):
                        if i == 13:
                            segment.status(A.xml(), .25)
                        segment.audio(prefix if i < 13 else soft, False, i/50, BASE + i/50)
                    # 38 blocks (760 ms) exceed the 750 ms window by one block.
                    # Exclusion discards everything still awaiting a decision.
                    if ending == "deny":
                        segment.status(DENY, 1.02)
                    if ending == "late_poll":
                        segment.status(B.xml(), 1.02)
                    segment.flush()
                    known, unknown = clips
                    self.assertEqual((known.channel.talkgroup, known.pcm), (A.tg, prefix * 13))
                    self.assertEqual(unknown.channel, Channel())
                    self.assertIn("stale_status", unknown.flags)
                    self.assertEqual(unknown.pcm, soft * (1 if ending == "deny" else 38))

    def test_subthreshold_sound_never_inherits_a_different_channel(self):
        prefix = struct.pack("<h", 1010) * 160
        noise = struct.pack("<h", 53) * 160
        for lagged in (False, True):
            for active in (False, True):
                with self.subTest(lagged=lagged, active=active):
                    clips = []
                    segment = Segmenter(clips.append, 0, .65)
                    segment.status(A.xml(), 0)
                    segment.audio(prefix if active else bytes(320), False, 0, BASE)
                    segment.status(A.xml(), .02)
                    for i in range(1, 39 if lagged else 5):
                        segment.audio(noise, False, i/50, BASE + i/50)
                    segment.status(B.xml(), 1 if lagged else .1)
                    segment.flush()
                    if not active:
                        self.assertEqual(clips, [])
                        continue
                    known, unknown = clips
                    self.assertEqual(known.pcm, prefix)
                    self.assertEqual(unknown.channel, Channel())
                    self.assertTrue(unknown.pcm)
                    self.assertEqual(unknown.pcm, noise * (len(unknown.pcm) // len(noise)))

    def test_status_timeout_cannot_confirm_a_lone_block(self):
        clips = []
        segment = Segmenter(clips.append, 0, .65)
        segment.status(A.xml(), 0)
        block = struct.pack("<h", 75) * 160
        segment.audio(block, False, 0, BASE)
        segment.audio(bytes(320), False, 2, BASE + 2)
        segment.flush()
        self.assertEqual(len(clips), 1)
        self.assertEqual(clips[0].pcm, block)
        self.assertEqual(clips[0].channel, Channel())
        self.assertEqual(set(clips[0].flags),
                         {"status_gap", "uncertain_channel", "unconfirmed_tail"})

    def test_prefix_and_unknown_wav_at_two_pre_rolls(self):
        for pre in (0, .24):
            with self.subTest(pre=pre):
                root = Path(self.enterContext(TemporaryDirectory()))
                archive = Archive(root, "hardware", 8 << 20, 0)
                self.addCleanup(archive.close)
                segment = Segmenter(archive.save, pre, .65)
                prefix = struct.pack("<h", 1010) * 160
                other = struct.pack("<h", -2020) * 160
                segment.status(A.xml(), 0)
                for i in range(23):
                    if i == 13:
                        segment.status(A.xml(), .25)
                    segment.audio(prefix if i < 17 else other, False, i / 50, BASE + i / 50)
                segment.flush()
                segment.flush()
                known, unknown = archive.search(oldest=True)
                self.assertEqual((known["talkgroup"], known["unit"], known["flags"]),
                                 (A.tg, A.unit, []))
                self.assertEqual(archive.search(talkgroup=A.tg), [known])
                self.assertEqual(archive.search(unit=A.unit), [known])
                self.assertEqual(archive.search(uncertain=True), [unknown])
                self.assertEqual(unknown["kind"], "unknown")
                self.assertFalse(any(unknown[key] for key in
                                     ("talkgroup", "name", "system", "department", "unit",
                                      "hz", "site", "modulation")))
                self.assertEqual(set(unknown["flags"]), {"uncertain_channel", "unconfirmed_tail"})
                self.assertAlmostEqual(known["start"], BASE)
                self.assertAlmostEqual(unknown["start"], BASE + .26, places=5)
                self.assertEqual(read_wav(archive, known), prefix * 13)
                self.assertEqual(read_wav(archive, unknown), prefix * 4 + other * 6)

    def test_stable_and_single_report_stops(self):
        for station in (A, CREEK, HARBOR):
            for confirmed in (False, True):
                with self.subTest(station=station.name, confirmed=confirmed):
                    clips = []
                    segment = Segmenter(clips.append, 0, .65)
                    segment.status(station.xml(), 0)
                    block = struct.pack("<h", 64) * 160
                    segment.audio(block, False, 0, BASE)
                    if confirmed:
                        segment.status(station.xml(), .02)
                    segment.flush()
                    self.assertEqual(len(clips), 1)
                    self.assertEqual(clips[0].pcm, block)
                    if confirmed:
                        self.assertEqual(clips[0].channel.name, station.name)
                        self.assertEqual(clips[0].flags, ())
                    else:
                        self.assertEqual(clips[0].channel, Channel())
                        self.assertIn("unconfirmed_tail", clips[0].flags)

    def test_late_poll_jitter_soft_samples_and_exclusion(self):
        for exclude in (False, True):
            with self.subTest(exclude=exclude):
                clips = []
                segment = Segmenter(clips.append, 0, .65)
                segment.status(CREEK.xml(), 0)
                prefix = struct.pack("<h", 987) * 160
                soft = struct.pack("<h", 53) * 160
                for i in range(21):
                    now = i / 50 + (i % 4) / 500
                    segment.audio(prefix, False, now, BASE + now)
                segment.status(CREEK.xml(), .413)
                segment.audio(soft, False, .426, BASE + .426)
                if exclude:
                    segment.status(DENY, .45)
                segment.flush()
                self.assertEqual(clips[0].channel.name, CREEK.name)
                self.assertEqual(clips[0].pcm, prefix * 21)
                self.assertEqual(len(clips), 1 if exclude else 2)
                if not exclude:
                    self.assertEqual(clips[1].channel, Channel())
                    self.assertEqual(clips[1].pcm, soft)
                    self.assertIn("unconfirmed_tail", clips[1].flags)

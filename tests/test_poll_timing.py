"""Independent clocks. An 8 kHz sample can be identified in the final WAV."""
from dataclasses import replace
import math
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import MagicMock, patch
import wave

from radio import hardware
from radio.archive import Archive
from radio.config import Config
from radio.demo import CREEK, Station, events
from radio.pcm import decode_ulaw, encode_ulaw
from radio.recorder import Recorder
from radio.rtp import RTPStream
from radio.segment import Segmenter

A = Station("A", "Synthetic", "851.2125", "121", "101")
B = Station("B", "Synthetic", "851.2125", "222", "101")
BASE = 1_700_000_000
SILENCE = b"\xff" * 160
DEFAULT_MARKERS = (0x94, 0x21)
DEFAULT_AMPLITUDES = (13948, -7676)


def voice(n, part):
    # A pair of voiced harmonics with a varying envelope and different pitches.
    def sample(i):
        t = i / 8000
        phase = (185 if part == "A" else 227) * math.tau * t
        return int((math.sin(phase) + .38 * math.sin(phase * 2)) *
                   (3900 + 2300 * math.sin(17 * t)))
    pcm = struct.pack("<160h", *(sample(n * 160 + i) for i in range(160)))
    return encode_ulaw(pcm)


def render(reports, bursts, markers=DEFAULT_MARKERS, *, swap=False, drop=(), pre=.24):
    """Play a virtual stream, including sequence and timestamp rollovers.

    Status may arrive at any millisecond. Neither clock gets to stop the other.
    Results come only from the SQLite index and decoded WAVs.
    """
    with TemporaryDirectory() as tmp:
        archive = Archive(Path(tmp), "hardware", 8 << 20, 0)
        try:
            segment = Segmenter(archive.save, pre, .65)
            stream = RTPStream()
            live = bytearray()
            expected = bytearray()
            events = [(ms, 0, xml) for ms, xml in reports.items()]
            for n in range(100):
                if n in drop:
                    continue
                payload = SILENCE
                for key, start, stop in bursts:
                    if start <= n * 20 < stop:
                        if markers is None:
                            payload = voice(n, key)
                        else:
                            payload = bytes([markers["AB".index(key)]]) * 160
                expected.extend(decode_ulaw(payload))
                packet = struct.pack("!BBHII", 0x80, 0, (65530 + n) % 65536,
                                     (2**32 - 1600 + 160*n) % 2**32, 4) + payload
                delay = 24 if swap and n in (5, 11, 12, 15) else 0
                events.append((20*n + delay, 1, packet))
            for ms, audio, data in sorted(events):
                t = ms / 1000
                if audio:
                    for pcm, gap in stream.feed(data):
                        live.extend(segment.audio(pcm, gap, t, BASE+t))
                else:
                    segment.status(data, t)
            segment.flush()
            clips = []
            for row in archive.search()[::-1]:
                with wave.open(str(archive.path(row["id"])), "rb") as wav:
                    assert wav.getparams()[:3] == (1, 2, 8000)
                    pcm = wav.readframes(wav.getnframes())
                    assert len(pcm) == round(row["duration"] * 16000)
                    clips.append((row, pcm))
            return bytes(expected), bytes(live), clips
        finally:
            archive.close()


def samples(pcm):
    return [sample for sample, in struct.iter_unpack("<h", pcm)]


def signal(pcm):
    return [x for x in samples(pcm) if x]


def quiet(station=A):
    return {ms: station.xml(True) for ms in range(0, 2000, 250)}


class PollTests(TestCase):
    def test_receiver_levels_and_exclusion(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        sink = Recorder(Config(root, "https://example.invalid"), MagicMock())
        sink.connection(True)
        sink.status(A.xml())
        sink.audio(struct.pack("<h", -32768) * 320)
        sink.audio(struct.pack("<hh", 123, -124) * 160)
        self.assertEqual(sink.snapshot()["levels"], [0] * 73 + [32768, 124])
        sink.status(A.xml().replace(b"<Property ", b'<Property Encrypted="yes" '))
        sink.audio(struct.pack("<h", 1234) * 320)
        self.assertEqual(sink.snapshot()["levels"], [0] * 75)
        sink.connection(False)
        self.assertEqual(sink.snapshot()["levels"], [0] * 75)

    def test_recording_gate_at_both_rms_thresholds(self):
        for active, threshold in ((True, 64), (False, 96)):
            for level in (threshold - 1, threshold):
                with self.subTest(active=active, level=level):
                    clips = []
                    segment = Segmenter(clips.append, 0, .65)
                    segment.status(A.xml(quiet=not active), 0)
                    data = struct.pack("<hh", level, -level) * 80
                    segment.audio(data, False, .02, BASE)
                    segment.flush()
                    self.assertEqual([c.pcm for c in clips], [data] if level == threshold else [])

    def check_audio(self, result):
        expected, live, clips = result
        self.assertEqual(signal(live), signal(expected))
        self.assertEqual(signal(b"".join(pcm for _, pcm in clips)), signal(expected))
        return clips

    def check_time(self, clips, ms):
        first, audio = clips[0]
        offset = next(i for i, sample in enumerate(samples(audio)) if sample)
        self.assertAlmostEqual(first["start"] + offset/8000, BASE + ms/1000, places=5)

    def check_uncertain(self, row):
        self.assertEqual(row["kind"], "unknown")
        self.assertFalse(any(row[k] for k in ("talkgroup", "unit", "system", "hz", "name")))
        self.assertTrue({"uncertain_channel", "stale_status"} & set(row["flags"]))

    def test_brief_muted_reply(self):
        for pair in (DEFAULT_MARKERS, (0xA0, 0x33), None):
            for pre in (0, .24):
                with self.subTest(pair=pair, pre=pre):
                    clips = self.check_audio(render(quiet(), [("A", 40, 200)], pair, pre=pre))
                    self.assertEqual(len(clips), 1)
                    self.check_uncertain(clips[0][0])
                    if pair is not None:
                        self.assertEqual(len(signal(clips[0][1])), 1280)
                        self.check_time(clips, 40)

    def test_late_same_group(self):
        for pair in (DEFAULT_MARKERS, (0xAA, 0x11), None):
            reports = quiet() | {250: A.xml()}
            clips = self.check_audio(render(reports, [("A", 160, 360)], pair))
            self.assertEqual(len(clips), 1)
            row, pcm = clips[0]
            self.assertEqual((row["talkgroup"], row["unit"], row["flags"]), ("121", "101", []))
            if pair is not None:
                self.check_time(clips, 160)
                self.assertEqual(len(signal(pcm)), 1600)

    def test_late_new_group(self):
        reports = quiet(B) | {0: A.xml(True), 250: B.xml()}
        for pair in (DEFAULT_MARKERS, (0xAA, 0x11), None):
            clips = self.check_audio(render(reports, [("A", 160, 360)], pair))
            self.check_uncertain(clips[0][0])
            self.assertEqual(clips[-1][0]["talkgroup"], "222")
            if pair is not None:
                self.check_time(clips, 160)
                self.assertEqual(sum(len(signal(pcm)) for _, pcm in clips), 1600)

    def test_active_switch(self):
        for pair in (DEFAULT_MARKERS, (0x98, 0x17), None):
            reports = quiet(B) | {0: A.xml(), 250: B.xml()}
            bursts = [("A", 0, 160), ("B", 160, 360)]
            clips = self.check_audio(render(reports, bursts, pair))
            self.check_uncertain(clips[0][0])
            if pair is not None:
                a, b = samples(decode_ulaw(bytes(pair)))
                all_samples = signal(b"".join(pcm for _, pcm in clips))
                self.assertEqual((all_samples.count(a), all_samples.count(b)), (1280, 1600))
                for row, pcm in clips:
                    if row["talkgroup"] == "121":
                        self.assertNotIn(b, samples(pcm))
                    elif row["talkgroup"] == "222":
                        self.assertNotIn(a, samples(pcm))
                self.check_time(clips, 0)

    def test_two_replies_or_natural_pause(self):
        bursts = [("A", 0, 200), ("B", 500, 700)]
        for unit in ("202", "101", ""):
            second = Station(A.name, A.department, "851.5000", A.tg, unit)
            reports = quiet() | {0: A.xml(), 500: second.xml()}
            for pair in (DEFAULT_MARKERS, (0x9B, 0x28), None):
                clips = self.check_audio(render(reports, bursts, pair))
                if unit == "202":
                    self.assertEqual([row["unit"] for row, _ in clips], ["101", "202"])
                    if pair is not None:
                        self.assertEqual([len(signal(pcm)) for _, pcm in clips], [1600, 1600])
                        self.check_time(clips[1:], 500)
                else:
                    self.assertEqual(len(clips), 1)
                    self.assertEqual(clips[0][0]["unit"], unit)
                    self.assertIn("frequency_changed", clips[0][0]["flags"])

    def test_excluded_bursts_and_pending_audio_are_not_saved(self):
        encrypted = A.xml().replace(b"<Property ", b'<Property Encrypted="yes" ')
        for pair in (DEFAULT_MARKERS, (0x9B, 0x28), None):
            reports = {ms: encrypted for ms in quiet()}
            bursts = [("A", 160, 360)]
            _, live, clips = render(reports, bursts, pair)
            self.assertFalse(any(live))
            self.assertEqual(clips, [])
            _, _, clips = render(reports | {0: A.xml()}, bursts, pair)
            self.assertEqual(clips, [])

    def test_late_exclusion_keeps_only_previously_decided_interval(self):
        # A was corroborated by both polls. A later explicit exclusion on
        # another element takes priority over the conflicting clear field.
        conflict = (A.xml().replace(b"<Property ", b'<Property Encrypted="no" ')
                    .replace(b"<Site ", b'<Site P25Status="ENC" '))
        reports = {0: A.xml(), 250: A.xml(), 500: conflict, 750: B.xml()}
        _, live, clips = render(reports, [("A", 0, 180), ("B", 260, 1100)])
        self.assertEqual(len(clips), 1)
        self.assertEqual(clips[0][0]["talkgroup"], "121")
        self.assertEqual(signal(clips[0][1]), [DEFAULT_AMPLITUDES[0]] * 1440)
        # The live path cannot recall samples already played before the poll.
        self.assertTrue(any(live[260*16:500*16]))
        self.assertFalse(any(live[500*16:]))

    def test_faint_sound_after_the_end_delay_waits_for_the_next_report(self):
        # Marker B is quieter than either recording threshold, and starts
        # between the end delay of A and the report that places it.
        faint = {0xf4: 88, 0xf8: 56}
        excluded = A.xml().replace(b"<Property ", b'<Property Encrypted="yes" ')
        for marker, level in faint.items():
            for following in (B.xml(), B.xml(True), excluded, None):
                for pre in (0, .24):
                    with self.subTest(level=level, following=following, pre=pre):
                        reports = {ms: A.xml(quiet=ms >= 500) for ms in range(0, 1000, 250)}
                        if following:
                            reports[1000] = following
                        self.assertEqual(samples(decode_ulaw(bytes([marker]))), [level])
                        _, _, clips = render(reports, [("A", 0, 260), ("B", 760, 1000)],
                                             (DEFAULT_MARKERS[0], marker), pre=pre)
                        known = [samples(pcm) for row, pcm in clips if row["talkgroup"]]
                        self.assertEqual(sum(part.count(DEFAULT_AMPLITUDES[0]) for part in known), 2080)
                        for row, pcm in clips:
                            if level in samples(pcm):
                                self.assertNotEqual(following, excluded)
                                self.check_uncertain(row)

    def replies(self, unit, burst, marker=0xf4, pre=.24, **changes):
        """A at full volume, a confirmed mute, then a quieter sound on the same group."""
        reports = {ms: A.xml(quiet=ms >= 500) for ms in range(0, 1000, 250)}
        second = replace(A, unit=unit)
        reports.update({1000: second.xml(), 1250: second.xml(), 1500: second.xml(True)})
        if changes.get("muted"):
            reports[1000] = A.xml(True)
        _, _, clips = render(reports, [("A", 0, 260), ("B", *burst), ("A", 1300, 1400)],
                             (DEFAULT_MARKERS[0], marker), pre=pre)
        level = abs(samples(decode_ulaw(bytes([marker])))[0])
        return [(row["unit"], "unit_uncertain" in row["flags"], samples(pcm).count(level))
                for row, pcm in clips]

    def test_faint_reply_belongs_to_the_announced_unit_and_is_never_lost(self):
        for marker in (0xf4, 0xf8):
            for pre in (0, .24):
                with self.subTest(marker=marker, pre=pre):
                    rows = self.replies("202", (760, 1000), marker, pre)
                    self.assertEqual(rows, [("101", False, 0), ("202", False, 1920)])
        # The same unit keeps its label. The usual end delay still applies.
        rows = self.replies("101", (760, 1000))
        self.assertTrue(all((unit, uncertain) == ("101", False) for unit, uncertain, _ in rows))
        self.assertGreater(rows[0][2], 0)
        # An unnamed speaker leaves the unit open instead of borrowing one.
        for unit, uncertain, count in self.replies("", (760, 1000)):
            self.assertTrue(not count or uncertain or not unit)

    def test_faint_sound_between_muted_reports_hides_the_unit(self):
        rows = self.replies("202", (760, 900), muted=True)
        self.assertEqual([(unit, count) for unit, uncertain, count in rows if uncertain and count],
                         [("", 1120)])  # hidden on read
        self.assertIn(("202", False, 0), rows)
        # Background noise under every recording threshold changes nothing.
        rows = self.replies("202", (760, 900), 0xf8, muted=True)
        self.assertFalse(any(uncertain for _, uncertain, _ in rows))

    def test_offsets_drop_reorder_and_conventional_switches(self):
        for before, after in ((CREEK, A), (A, CREEK), (A, B)):
            for ms in (213, 277, 500):
                reports = {0: before.xml(), ms: after.xml(), ms+250: after.xml(True)}
                bursts = [("A", 0, 160), ("B", 160, 600)]
                clips = self.check_audio(render(reports, bursts, swap=True, drop=(4,)))
                self.check_uncertain(clips[0][0])
                self.assertIn("packet_gap", clips[0][0]["flags"])
                a, b = DEFAULT_AMPLITUDES
                for row, pcm in clips:
                    if row["name"] == before.name:
                        self.assertNotIn(b, samples(pcm))
                    if row["name"] == after.name:
                        self.assertNotIn(a, samples(pcm))

    def test_digital_padding_and_low_noise_do_not_open_clips(self):
        for reports in (quiet(), {}, dict.fromkeys(quiet(), A.xml())):
            _, _, clips = render(reports, [("A", 0, 2000)], (0xFC, 0xFC), drop=(6,))
            self.assertEqual(clips, [])
            _, _, clips = render(reports, [], drop=(6,))
            self.assertEqual(clips, [])

    def test_reordered_packet_crosses_a_report(self):
        # Packet 12 covers 240–260 ms. It arrives *after* the 250 ms poll.
        reports = quiet(B) | {0: A.xml(), 250: B.xml()}
        bursts = [("A", 0, 260), ("B", 260, 520)]
        clips = self.check_audio(render(reports, bursts, swap=True))
        a, b = DEFAULT_AMPLITUDES
        for row, pcm in clips:
            if row["talkgroup"] == "222":
                self.assertNotIn(a, samples(pcm))
            elif row["talkgroup"] == "121":
                self.assertNotIn(b, samples(pcm))
            else:
                self.check_uncertain(row)

    def test_exclusion_edges_discard_reorder_queue_without_replaying(self):
        def packet(n):
            return struct.pack("!BBHII", 0x80, 0, n, n*160, 3) + bytes([0x98])*160
        stream = RTPStream()
        self.assertTrue(stream.feed(packet(0)))
        self.assertFalse(stream.feed(packet(2)))
        stream.exclude(True)
        self.assertFalse(stream.flush())
        self.assertFalse(stream.feed(packet(1)))
        self.assertEqual(stream.feed(packet(3)), [(bytes(320), False)])
        self.assertFalse(stream.feed(packet(5)))
        stream.exclude(False)
        self.assertFalse(stream.feed(packet(4)))
        self.assertFalse(stream.feed(packet(5)))
        self.assertFalse(stream.flush())
        self.assertTrue(any(stream.feed(packet(6))[0][0]))

    def test_exclusion_applies_before_first_report_of_reconnected_session(self):
        # Simulate the receiver's select loop without any real network I/O.
        root = Path(self.enterContext(TemporaryDirectory()))
        cfg = Config(root, "https://example.invalid", mode="hardware", ip="192.168.88.12")
        archive = Archive(root, cfg.mode, cfg.budget, 0)
        self.addCleanup(archive.close)
        sink = Recorder(cfg, archive)
        peer = cfg.ip, 22000
        encrypted = A.xml().replace(b"<Property ", b'<Property Encrypted="yes" ')
        clear = B.xml().replace(b"<Property ", b'<Property Encrypted="no" ')

        def packet(n, payload):
            return struct.pack("!BBHII", 0x80, 0, n, n*160, 4) + payload

        def attempt(*steps):
            stop = Event()
            pending = iter(steps)

            def ready(readers, *_):
                _, audio, status = readers
                data = next(pending, None)
                if data is None:
                    stop.set()
                    return [], [], []
                if data.startswith(b"<"):
                    poll.return_value.receive.return_value = data
                    return [status], [], []
                audio.recvfrom.return_value = data, peer
                return [audio], [], []

            with (patch.object(hardware.socket, "socket", side_effect=[MagicMock(), MagicMock()]),
                  patch.object(hardware.Control, "start", return_value=(peer[1], 4)),
                  patch.object(hardware, "monotonic", return_value=1),
                  patch.object(hardware, "StatusPoll") as poll,
                  patch.object(hardware.select, "select", side_effect=ready)):
                sink.source._attempt(sink, stop)

        attempt(encrypted)
        sink.connection(False)
        # Packet 2 arrived while excluded and is held waiting for packet 1.
        # Clearance must not release its contents into the following call.
        attempt(packet(0, SILENCE), packet(2, b"\x94"*160), clear, packet(1, SILENCE),
                packet(3, b"\x21"*160), clear)
        expected = [DEFAULT_AMPLITUDES[1]] * 160
        self.assertEqual(signal(sink.live.read(-1)[1]), expected)
        sink.connection(False)
        clip = sink.pending.get_nowait()
        self.assertEqual(signal(clip.pcm), expected)
        self.assertEqual(clip.channel.talkgroup, "222")
        self.assertTrue(sink.pending.empty())

    def test_missed_reports_and_wall_clock_jump(self):
        clips = []
        segment = Segmenter(clips.append, 0, .65)
        segment.status(A.xml(), 0.0)
        block = b"\x00\x04" * 160
        for n in range(150):
            now = n * .02
            wall = BASE + now + (3600 if n > 75 else 0)
            segment.audio(block, False, now, wall)
            self.assertTrue(segment.capturing)
        self.assertTrue(segment.uncertain)
        segment.flush()
        self.assertFalse(segment.capturing)
        self.assertEqual(len(clips), 1)
        self.assertEqual(clips[0].start, BASE)
        self.assertEqual(clips[0].pcm, block * 150)
        self.assertIn("stale_status", clips[0].flags)
        self.assertFalse(clips[0].channel.talkgroup)
        # Reconnection cannot inherit either speaker or pre-roll.
        segment.status(B.xml(), 5.0)
        segment.audio(block, False, 5.0, BASE + 3605)
        segment.status(B.xml(), 5.02)
        segment.flush()
        self.assertEqual(clips[1].channel.talkgroup, "222")
        self.assertEqual(clips[1].pcm, block)

    def test_demo_has_independent_poll_deadlines(self):
        polls, media = [], []
        for at, xml, packet in events():
            if xml:
                self.assertFalse(packet)
                polls.append(at)
            else:
                self.assertTrue(packet)
                media.append(at)
        self.assertEqual(polls, list(range(0, 120000, 250)))
        self.assertEqual(media, list(range(0, 120000, 20)))

    def test_bounded_hold_and_finalize_latency(self):
        # Virtual completion time at the writer handoff, excluding disk I/O.
        for period, end in ((250, 860), (500, 860), (None, 960)):
            commits = []
            seg = Segmenter(lambda clip: commits.append((ms, clip)), .24, .65)
            for ms in range(0, 3000, 10):
                if period and ms % period == 0:
                    seg.status(A.xml(ms >= 200), ms/1000)
                if ms % 20 == 0:
                    pcm = b"\x11\x04" * 160 if ms < 200 else bytes(320)
                    seg.audio(pcm, False, ms/1000, BASE + ms/1000)
                    self.assertLessEqual(seg._pending_bytes, 12000)
                    self.assertLessEqual(len(seg._pending), 128)
                    self.assertLessEqual(len(seg._lead), 3840)
            self.assertFalse(seg.capturing)
            self.assertEqual([at for at, clip in commits], [end])
            self.assertEqual(len(commits[0][1].pcm), 13760)

    def test_muted_decision_is_visible_and_exclusion_resets_it(self):
        clips = []
        seg = Segmenter(clips.append, .24, .65)
        seg.status(A.xml(True), 0)
        seg.audio(bytes(320), False, 0, BASE)
        self.assertFalse(seg.capturing)
        sound = b"\x11\x04" * 160
        seg.audio(sound, False, .02, BASE + .02)
        self.assertTrue(seg.capturing)
        self.assertTrue(seg.uncertain)
        seg.status(A.xml().replace(b"<Property ", b'<Property Encrypted="yes" '), .25)
        self.assertFalse(seg.capturing)
        self.assertFalse(seg._pending or seg._lead)
        # Neither absent indicators nor an unrelated nested label can clear the latch.
        seg.status(A.xml().replace(b"<Site ", b'<Site Encrypted="no" '), .5)
        self.assertEqual(seg.audio(sound, False, .5, BASE + .5), bytes(320))
        seg.flush()
        self.assertEqual(clips, [])

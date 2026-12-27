"""No listener, hardware, external files, or network needed."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import wave

from radio.archive import Archive
from radio.demo import CREEK, EAST, HARBOR, NORTH, SEED_SECONDS, frames
from radio.model import Channel
from radio.rtp import RTPStream
from radio.segment import LIMIT, Segmenter
from radio.status_xml import parse_status


class StatusTests(TestCase):
    def test_p25_fields_and_explicit_ids(self):
        status = parse_status(NORTH.xml())
        self.assertEqual(status.state, "receiving")
        self.assertEqual(status.channel, Channel(
            "North Dispatch", "MOSWIN", "County Fire", "Oak Ridge",
            "3401", "52018", 851212500, "NFM", "trunked",
        ))
        self.assertEqual(parse_status(NORTH.xml(True)).state, "quiet")
        attributes = (NORTH.xml().replace(b"TGID:3401", b"TGID: 3401")
                      .replace(b'UID 52018', b'UID: 52018'))
        self.assertEqual(parse_status(attributes), status)
        # Never scrape IDs from the name or mix fresh and prior attributes.
        unnamed = NORTH.xml().replace(b'TGID="TGID:3401"', b'Index="34"')
        unnamed = unnamed.replace(b'U_Id="UID 52018"', b'MyId="Tid=52018"')
        ch = parse_status(unnamed).channel
        self.assertEqual((ch.talkgroup, ch.unit), ("", ""))

    def test_documented_conventional_and_trunk_reports(self):
        # Remote command v2 pp.17–20. Missing U_Id is normal for trunked scan.
        conv = parse_status(CREEK.xml())
        self.assertEqual((conv.channel.unit, conv.channel.modulation), ("2184", "NFM"))
        self.assertEqual(parse_status(HARBOR.xml()).channel.unit, "")
        trunk = parse_status(replace(NORTH, unit="").xml())
        self.assertEqual((trunk.channel.unit, trunk.channel.talkgroup), ("", "3401"))
        self.assertEqual((trunk.channel.hz, trunk.channel.modulation), (851212500, "NFM"))
        self.assertEqual(parse_status(HARBOR.xml(True)).state, "quiet")

    def test_convert_mhz_without_float_roundoff(self):
        for raw, hz in [
            ("0154.4300MHz", 154430000), ("154430 kHz", 154430000),
            ("154430000", 154430000), ("154.430001", 154430001),
            ("---", None), ("154", None), ("1e9", None), ("154.4300001", None),
            ("-123.45", None), ("9999999999", None), ("154.1Hz", None),
        ]:
            with self.subTest(raw):
                xml = CREEK.xml().replace(b'154.4300MHz', raw.encode())
                self.assertEqual(parse_status(xml).channel.hz, hz)

    def test_untrusted_text_is_data_and_visual_controls_are_removed(self):
        xml = CREEK.xml().replace(b'Creek Rescue', '../&lt;b&gt;\u202e&amp;'.encode())
        self.assertEqual(parse_status(xml).channel.name, "../<b>&")

    def test_reject_bad_snapshots(self):
        for xml in (
            b'', b'\xff', b'<ScannerInfo/>', b'<Root Mute="0"/>',
            b'<!DOCTYPE a [<!ENTITY x "123">]><ScannerInfo Mute="0">&x;</ScannerInfo>',
            b'<!DOCTYPE a SYSTEM "file:///never"><ScannerInfo Mute="0"/>',
            b'<ScannerInfo Mute="0"><TGID/><TGID/></ScannerInfo>',
            b'<ScannerInfo Mute="0"><TGID/><ConvFrequency/></ScannerInfo>',
            NORTH.xml() + b' ' * 32768,
            b'<ScannerInfo Mute="1">' + b'<x/>' * 128 + b'</ScannerInfo>',
            b'<ScannerInfo Mute="0">' + b'<x>' * 8 + b'</x>' * 8 + b'</ScannerInfo>',
            NORTH.xml().replace(b'MOSWIN', b'A' * 513),
        ):
            with self.subTest(length=len(xml)), self.assertRaises(ValueError):
                parse_status(xml)

    def test_unknown_mute_is_not_trusted_as_active(self):
        self.assertEqual(parse_status(NORTH.xml().replace(b'Mute="Unmute"', b'')).state, "stale")


class SegmentTests(TestCase):
    def setUp(self):
        self.clips = []
        self.seg = Segmenter(self.clips.append, .04, .65)

    def frame(self, t, pcm=b"\x11\x04" * 160, gap=False):
        return self.seg.audio(pcm, gap, t, 1_700_000_000 + t)

    def test_four_transmissions_end_to_end(self):
        # One mute pause, one 20 ms reply, direct channel changes. Reuse a
        # synthetic PT=0 tone to ensure every WAV contains non-zero audio.
        stream = RTPStream()
        examples = frames()
        for i, (station, quiet) in enumerate([
            (NORTH, False), (NORTH, True), (NORTH, False), (EAST, False),
            (CREEK, False), (HARBOR, False), (HARBOR, False),
        ]):
            self.seg.status(station.xml(quiet), i * .02)
            pcm, gap = stream.feed(next(examples)[1])[0]
            self.frame(i * .02, bytes(len(pcm)) if quiet else pcm, gap)
        self.seg.status(HARBOR.xml(), .14)  # corroborate the final block too
        self.seg.flush()
        self.assertEqual(len(self.clips), 4)
        with TemporaryDirectory() as folder:
            archive = Archive(Path(folder), "demo", 2 << 20, 0)
            try:
                for clip in self.clips:
                    archive.save(clip)
                rows = archive.search()[::-1]
                self.assertEqual([(r["system"], r["name"], r["talkgroup"], r["hz"])
                                  for r in rows], [
                    ("MOSWIN", "North Dispatch", "3401", 851212500),
                    ("MOSWIN", "East Patrol", "3402", 851212500),
                    ("Local VHF", "Creek Rescue", "", 154430000),
                    ("Local VHF", "Harbor Ops", "", 156450000),
                ])
                self.assertEqual(rows[-1]["modulation"], "NFM")
                for row, n in zip(rows, [480, 160, 160, 320], strict=True):
                    with wave.open(str(archive.path(row["id"])), "rb") as wav:
                        self.assertEqual(wav.getparams()[:4], (1, 2, 8000, n))
                        self.assertTrue(any(wav.readframes(n)))
            finally:
                archive.close()

    def test_frequency_handoff_and_lost_unit_do_not_split(self):
        self.seg.status(NORTH.xml(), 0)
        self.frame(0)
        changed = replace(NORTH, unit="", mhz="852.0000")
        self.seg.status(changed.xml(), .02)
        self.assertEqual(self.seg.channel.unit, "")
        self.frame(.02)
        self.seg.status(changed.xml(), .04)
        self.seg.flush()
        self.assertEqual(len(self.clips), 1)
        self.assertEqual(self.clips[0].flags, ("frequency_changed", "unit_uncertain"))
        self.assertEqual(self.clips[0].channel.unit, "")

    def test_missing_talkgroup_and_system_changes(self):
        for i, xml in enumerate([NORTH.xml(), NORTH.xml().replace(b"MOSWIN", b"Other"),
                                 NORTH.xml().replace(b'TGID="TGID:3401"', b'')]):
            self.seg.status(xml, i * .02)
            self.frame(i * .02)
        self.seg.status(xml, .06)
        self.seg.flush()
        self.assertEqual(len(self.clips), 3)
        self.assertEqual(self.clips[-1].channel.talkgroup, "")
        self.assertIn("incomplete_identity", self.clips[-1].flags)

    def test_pre_roll_timing_tail_and_gap(self):
        self.seg.status(NORTH.xml(True), 0)
        noise = b"\x11\x00" * 160
        self.frame(0, noise)
        self.frame(.02, noise, gap=True)
        self.frame(.04, noise)
        self.seg.status(NORTH.xml(), .06)
        self.frame(.06)
        self.seg.status(NORTH.xml(True), .08)
        self.frame(.08, noise)
        self.frame(.74, noise)
        # Faint sound after the end delay waits for the report that places it.
        self.assertEqual(self.clips, [])
        self.seg.status(NORTH.xml(True), .76)
        self.assertEqual(len(self.clips), 1)
        clip = self.clips[0]
        self.assertAlmostEqual(clip.start, 1_700_000_000.02, places=5)
        self.assertEqual(len(clip.pcm), 320 * 4)
        self.assertEqual(clip.flags, ("packet_gap",))

    def test_blank_scan_screen_does_not_transfer_known_pre_roll(self):
        self.seg.status(NORTH.xml(True), 0)
        self.frame(0, b"\x22\x00" * 160)
        self.seg.status(b'<ScannerInfo><Property Mute="Mute"/></ScannerInfo>', .02)
        self.frame(.02, bytes(320))
        self.seg.status(EAST.xml(), .04)
        self.frame(.04)
        self.seg.status(EAST.xml(), .06)
        self.seg.flush()
        self.assertEqual(self.clips[0].channel.name, "East Patrol")
        self.assertEqual(self.clips[0].pcm, bytes(320) + b"\x11\x04" * 160)

    def test_status_gaps_do_not_inherit_metadata(self):
        self.seg.status(NORTH.xml(), 1)
        self.frame(1)
        with self.assertRaises(ValueError):
            self.seg.status(EAST.xml(), .99)
        with self.assertRaises(ValueError):
            self.seg.status(b'broken', 2)
        self.frame(2.5)
        self.assertEqual(self.seg.state, "stale")
        self.assertEqual(self.seg.channel, Channel())
        self.seg.status(NORTH.xml(), 2.6)
        self.frame(2.6)
        self.seg.flush()
        self.assertEqual(len(self.clips), 3)
        self.assertIn("status_gap", self.clips[0].flags)
        self.assertEqual(self.clips[1].channel, Channel())
        self.assertEqual(self.clips[1].flags, ("stale_status",))

    def test_encryption_wording_fails_closed(self):
        xml = ('<ScannerInfo><TGID Name="A" TGID="TGID:12"/>'
               '<Property Mute="Unmute" P25Status="{}"/></ScannerInfo>')
        for value in ("ENC", "Encrypted", "Encryption", "Encrypting", "P25_ENC", "P25enc", "AES", "AES256",
                      "AES-256", "DES", "DES-OFB", "DES3", "3DES", "ADP", "RC4", "Scrambled", "Scrambling"):
            with self.subTest(value=value):
                self.assertEqual(parse_status(xml.format(value).encode()).state, "encrypted")
        for value in ("None", "P25", "DMR", "Clear", "Emergency", "Silence", "Reference", "Description", "Unencrypted"):
            with self.subTest(value=value):
                self.assertEqual(parse_status(xml.format(value).encode()).state, "receiving")

    def test_encryption_blocks_live_archive_and_pre_roll_even_if_status_lost(self):
        for flag in (b'Encrypted="true"', b'P25Status="ENC"', b'Encryption="AES"'):
            self.seg.status(NORTH.xml(True), 0)
            self.frame(0)
            self.seg.status(NORTH.xml().replace(b'Property ', b'Property ' + flag + b' '), .1)
            self.assertEqual(self.frame(.1), bytes(320))
            self.assertEqual(self.frame(2), bytes(320))
            self.assertEqual(self.seg.state, "encrypted")
            self.seg.status(NORTH.xml(), 2.1)
            self.assertEqual(self.frame(2.1), bytes(320))
            self.seg.flush()
            self.assertEqual(self.frame(2.2), bytes(320))
            clear = NORTH.xml().replace(b'Property ', b'Property Encrypted="no" ')
            self.seg.status(clear, 2.3)
            self.assertNotEqual(self.frame(2.3), bytes(320))
            self.seg.flush()
            self.assertEqual(len(self.clips[-1].pcm), 320)
        self.assertEqual(len(self.clips), 3)

    def test_long_reception_bounded(self):
        self.seg.status(NORTH.xml(), 0)
        self.frame(0, b"\x02" * (LIMIT + 2))
        self.seg.flush()
        self.assertEqual([len(c.pcm) for c in self.clips], [LIMIT, 2])
        self.assertIn("duration_limit", self.clips[0].flags)

    def test_demo_cycle_decodes_through_rollovers_and_stale_transition(self):
        stream = RTPStream()
        count = 0
        for xml, packet in frames(status_loss=True):
            t = count / 50
            if xml:
                self.seg.status(xml, t)
            for pcm, gap in stream.feed(packet):
                self.assertFalse(gap)
                self.frame(t, pcm)
                count += 1
        self.seg.flush()
        self.assertEqual(count, 50 * SEED_SECONDS)
        self.assertEqual(len(self.clips), 12)
        self.assertEqual(sum("stale_status" in c.flags for c in self.clips), 1)

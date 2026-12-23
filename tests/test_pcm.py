"""Synthetic PCM16 tests. Golden hashes came from CPython 3.12.14 on amd64."""
from hashlib import sha256
from pathlib import Path
import struct
from unittest import TestCase
from unittest.mock import patch

from radio import pcm
from worker.infer import infer, resample
from worker.smoke import wav


class CodecTests(TestCase):
    def test_little_endian_samples_and_amplitudes(self):
        values = [-32768, -1, 0, 1, 32767]
        raw = b"\x00\x80\xff\xff\x00\x00\x01\x00\xff\x7f"
        self.assertEqual(list(pcm.samples(raw)), values)
        self.assertEqual(pcm.pack(values), raw)
        self.assertEqual(pcm.peak(raw), 32768)
        self.assertEqual(pcm.peak(raw[2:]), 32767)
        self.assertEqual(pcm.rms(raw[:2]), 32768)
        self.assertEqual(pcm.rms(raw[-2:]), 32767)
        self.assertEqual(pcm.rms(pcm.pack([3, 4])), 3)
        for level in (0, 63, 64, 65, 95, 96, 97):
            block = struct.pack("<hh", level, -level) * 80
            self.assertEqual(pcm.rms(block), level)
            self.assertEqual(pcm.peak(block), level)

    def test_ulaw_codes_and_silence(self):
        codes = bytes.fromhex("00 7e 7f 80 94 21 d5 fe ff")
        self.assertEqual(pcm.decode_ulaw(codes),
                         struct.pack("<9h", -32124, -8, 0, 32124, 13948, -7676, 716, 8, 0))
        self.assertEqual(pcm.encode_ulaw(pcm.decode_ulaw(codes)), codes.replace(b"\x7f", b"\xff"))
        self.assertEqual(pcm.encode_ulaw(struct.pack("<hhh", -32768, 0, 32767)), b"\0\xff\x80")

    def test_exhaustive_decode_and_encode(self):
        decoded = pcm.decode_ulaw(bytes(range(256)))
        encoded = pcm.encode_ulaw(struct.pack("<65536h", *range(-32768, 32768)))
        self.assertEqual(sha256(decoded).hexdigest(),
                         "3dab54339e520bb2c924826e3b72a917a2b612e9fd12fc867500f1d983a75827")
        self.assertEqual(sha256(encoded).hexdigest(),
                         "81d633c9e6972a18c74a58720b96cb8ca0bdd096d4060b646dd708c3b846019a")

    def test_resampling_and_meter_reference(self):
        # An odd multiplier visits every signed sample and crosses zero often.
        values = [(i * 53777 % 65536) - 32768 for i in range(65536)]
        raw = struct.pack("<65536h", *values)
        blocks = (raw[i:i + 320] for i in range(0, len(raw), 320))
        levels = b"".join(struct.pack("<HH", pcm.peak(b), pcm.rms(b)) for b in blocks)
        self.assertEqual(sha256(levels).hexdigest(),
                         "56ff0fe7cc1e95edff7a30931becab5efbe7fa3e0d0594b652eb0eedad67b32b")
        self.assertEqual(sha256(pcm.upsample_2x(raw)).hexdigest(),
                         "65c7a49cc561d71c072adc9a94d26377749cb5f42e9bcff3bd21136e675c076a")

    def test_rounding_and_held_endpoint(self):
        raw = struct.pack("<5h", -32768, 32767, 0, -3, -4)
        expected = struct.pack("<10h", -32768, -1, 32767, 16383, 0, -2, -3, -4, -4, -4)
        self.assertEqual(pcm.upsample_2x(raw), expected)
        self.assertEqual(resample(wav(raw), 5 / 8000), expected)
        self.assertEqual(pcm.upsample_2x(raw[:2]), raw[:2] * 2)

    def test_empty_and_partial_samples(self):
        self.assertEqual(pcm.decode_ulaw(b""), b"")
        for operation in (pcm.peak, pcm.rms, pcm.encode_ulaw, pcm.upsample_2x):
            with self.subTest(operation=operation):
                self.assertEqual(operation(b""), 0 if operation in (pcm.peak, pcm.rms) else b"")
                with self.assertRaises(ValueError):
                    operation(b"\x00\x00\x00")
        for data, n in ((wav(b""), 0), (wav(bytes(3)), 1), (wav(bytes(2))[:-1], 1),
                        (wav(bytes(1440002)), 720001)):
            with self.subTest(length=len(data)), self.assertRaises(ValueError):
                resample(data, n / 8000)

    def test_silent_pcm_bypasses_inference(self):
        job = dict(kind="speech", data=.02)
        with patch("worker.infer.execute") as execute:
            for code in (0x7F, 0xFF):
                source = pcm.decode_ulaw(bytes([code]) * 160)
                self.assertEqual(infer(job, Path("unused"), wav(source)), ("silent", []))
            execute.assert_not_called()

    def test_worker_requires_canonical_archive_header(self):
        # wav() uses the standard wave writer independently of the archive.
        source = wav(bytes(320))
        self.assertEqual(pcm.wav_header(len(source)), source[:44])
        for offset in range(44):
            damaged = bytearray(source)
            damaged[offset] ^= 1
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                resample(bytes(damaged), .02)
        for damaged in (source + bytes(2), source[:-2]):
            with self.assertRaises(ValueError):
                resample(damaged, (len(damaged) - 44) / 16000)

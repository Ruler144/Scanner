"""G.711 µ-law and mono signed PCM16. All PCM byte strings are little-endian."""
import struct
import sys
from array import array
from collections.abc import Iterable
from math import isqrt

WAV_HEADER = struct.Struct("<4sI4s4sIHHIIHH4sI")


def wav_header(size: int) -> bytes:
    """Canonical 8 kHz archive header given the complete file size in bytes."""
    return WAV_HEADER.pack(
        b"RIFF", size - 8, b"WAVE", b"fmt ", 16, 1, 1,
        8000, 16000, 2, 16, b"data", size - WAV_HEADER.size,
    )


def samples(data: bytes) -> array:
    """Read whole signed samples. The array constructor rejects partial samples."""
    values = array("h", data)
    if sys.byteorder == "big":
        values.byteswap()
    return values


def pack(values: Iterable[int]) -> bytes:
    data = array("h", values)
    if sys.byteorder == "big":
        data.byteswap()
    return data.tobytes()


def _expand(code: int) -> bytes:
    # G.711 transmits the complement of sign, 3 exponent and 4 fraction bits.
    bits = code ^ 0xff
    exponent = (bits >> 4) & 7
    magnitude = ((132 + 8 * (bits & 15)) << exponent) - 132
    value = -magnitude if bits & 128 else magnitude
    return value.to_bytes(2, "little", signed=True)


_DECODE = tuple(_expand(code) for code in range(256))


def decode_ulaw(payload: bytes) -> bytes:
    """Expand one RTP PCMU payload. Both silence codes become signed zero."""
    return b"".join(map(_DECODE.__getitem__, payload))


def _compress(value: int) -> int:
    # Quantize to signed 14-bit first, so small negative values round down.
    scaled = value >> 2
    biased = min(abs(scaled) + 33, 8191)
    exponent = biased.bit_length() - 6
    fraction = (biased >> (exponent + 1)) & 15
    mask = 0x7f if scaled < 0 else 0xff
    return mask ^ (exponent << 4 | fraction)


def encode_ulaw(data: bytes) -> bytes:
    """Encode synthetic demo and test audio as PCMU."""
    return bytes(map(_compress, samples(data)))


def peak(data: bytes) -> int:
    """Largest absolute amplitude, including 32768 for negative full scale."""
    return max(map(abs, samples(data)), default=0)


def rms(data: bytes) -> int:
    """Floor of the root mean square, used for recording thresholds."""
    values = samples(data)
    return isqrt(sum(v * v for v in values) // len(values)) if values else 0


def upsample_2x(data: bytes) -> bytes:
    """Interleave linear midpoints for 8 to 16 kHz, holding the last sample."""
    def interpolate():
        values = iter(samples(data))
        previous = next(values, None)
        if previous is None:
            return
        yield previous
        for value in values:
            yield (previous + value) // 2
            yield value
            previous = value
        yield previous

    return pack(interpolate())

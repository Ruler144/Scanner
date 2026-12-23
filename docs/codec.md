# Audio compatibility

[Relay's audio module](../radio/pcm.py) implements the small set of operations needed by the recorder and the optional worker. It uses the Python standard library and adds no package, native extension, service or file access. CPython removed `audioop` in 3.13. Relay keeps the reviewed Python 3.12 image and wheel pins for this release.

## Audio path

- [RFC 3551](https://www.rfc-editor.org/rfc/rfc3551#section-4.5.14) assigns payload type 0 to mono 8 kHz PCMU. The existing RTP checks limit a payload to 1,600 bytes before decoding. Each byte selects one entry in a 256-entry G.711 µ-law table generated at import. Both zero codes decode to silence. The synthetic fixtures use the inverse mapping with 14-bit input quantization.
- Recorded PCM remains signed 16-bit little-endian at 8 kHz. The segmenter computes the integer root mean square over up to 160 samples at a time. The recording thresholds remain 64 for a receiving report and 96 otherwise. The live display uses 75 absolute peaks covering the most recent three seconds. A negative full-scale sample has magnitude 32,768. The display reads a consistent copy of the history and computes peaks after releasing the receiver lock.
- The archive and worker now share the same fixed 44-byte WAV header definition. Before processing, the worker checks the header against the actual length, the job duration and the limit of 720,000 whole samples. A partial sample, altered header, extra chunk or inconsistent length fails the job. This narrow input format matches the recorder's existing output.
- For speech recognition only, the worker places each original sample at an even index and fills in each intervening midpoint, rounding down. Repeating the final sample gives exactly twice as many samples and preserves the duration. This linear interpolation cannot recover frequencies missing from the source. The original WAV stays unchanged. Digital silence bypasses speech inference.

## Synthetic verification

Run from the project root after [offline installation](../README.md).

```sh
.venv/bin/python -m unittest tests.test_pcm tests.test_poll_timing tests.test_segment tests.test_archive tests.test_worker
.venv/bin/python -m worker.smoke
```

The second command requires the development-only FFmpeg and Flite tools described in [models.md](models.md). It exercises eight synthetic inputs without model files. The former direct host inference options were removed. The isolated model benchmark is documented separately in that guide.

[Codec tests](../tests/test_pcm.py) retain SHA-256 digests of independent CPython 3.12.14 output on Linux amd64. The fixtures cover all 256 decode codes in order, all 65,536 encoder inputs from −32,768 through 32,767 and a second sequence that permutes all 65,536 samples. The reference measurements use 320-byte blocks from that sequence, packing each peak and RMS as two unsigned little-endian 16-bit integers. The resampling reference uses a repeated endpoint and trims to twice the input sample count. No legacy module is required to run these tests.

Direct comparisons in development also matched the previous codec on randomly generated inputs through 90 seconds and on all eight spoken, mixed, noise and silence fixtures. The standalone codec tests passed under CPython 3.12.14 and 3.13.5. A full application upgrade to 3.13 still needs dependency and container validation.

## Timing

These development measurements are medians of five wall-clock batches on a shared Linux amd64 machine with an AMD EPYC 9V74 CPU and CPython 3.12.14. Load can affect the timings. They cover the audio operations alone and exclude disk, sockets, inference and hardware.

| Operation | Iterations per batch | Median per operation |
| --- | ---: | ---: |
| Decode and measure RMS for a 20 ms packet | 10,000 | 45 µs |
| Compute all 75 peaks for a three-second history | 100 | 2.8 ms |
| Upsample a 90-second clip | 1 | 0.41 s |

To repeat the measurement locally on synthetic data, run the following in the project directory.

```sh
.venv/bin/python - <<'PY'
import statistics, timeit
from radio import pcm
payload = bytes(range(160))
window = pcm.decode_ulaw(payload) * 150
clip = window * 30
for expression, n in [
    ("pcm.rms(pcm.decode_ulaw(payload))", 10000),
    ("[pcm.peak(window[i:i+640]) for i in range(0,48000,640)]", 100),
    ("pcm.upsample_2x(clip)", 1),
]:
    times = timeit.repeat(expression, number=n, repeat=5, globals=globals())
    print(expression, statistics.median(times) / n, "seconds per operation")
PY
```

Receiver audio levels, scanner packet cadence, NAS performance and speech recognition accuracy on actual traffic remain unverified. Follow the [hardware checklist](hardware-checklist.md) before planning a hardware trial.

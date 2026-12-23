# Compare local models on synthetic speech

**Current evidence.** The development cache contains compiled native engines, but no prepared lock or candidate weights. Earlier official Hugging Face requests returned HTTP 403. The current development network excludes that publisher and the local Docker engine reports no cgroup driver. Real model execution remains blocked. No speech accuracy, Qwen safety, model license at a chosen revision, throughput or memory result is available.

The [comparison tool](../tools/benchmark_models.py) uses only generated audio and fixed text. It has no archive path, scanner address, model download option or network fallback. It leaves recorder and summary settings unchanged.

## Run without models

From the project directory, install the [development prerequisites](models.md#dependencies-and-provenance) separately, including FFmpeg with Flite. Run the following checks.

```sh
python3.12 -m unittest -v tests.test_benchmark_models tests.test_worker
python3.12 -m worker.smoke
python3.12 -m tools.benchmark_models
```

The tests use fabricated weights and engine replies, a simulated Docker command and real temporary job files. They check skipped results, rejection of unrelated files and failed verification, refusal when resource checks fail, number comparisons, noise, suppression of unsafe selections and rejection of malformed replies. They need no FFmpeg. The two subsequent commands use Flite and no model files. The default JSON report must say `fixtures_only` and `skipped` for all models. It has no fabricated model scores.

Eight generated clips passed duration and sample checks here. The clips include similar numbers, a short acknowledgment, clipped speech, overlapping voices, a spoken instruction, noise and silence. The combined duration was 16.3925 seconds. Flite output can vary between versions. Compare the SHA-256 of each WAV before comparing reports.

## Optional real evaluation on a disposable development host

1. Use a trusted Linux amd64 host running a current local Docker Engine at `/var/run/docker.sock` with private cgroup v2 namespaces, enforced memory, swap, CPU and task limits. Run as a non-root user with a nonzero primary group and Docker access. The worker uses that user's IDs for private test files. This assumes a standard rootful engine without UID remapping. Access to the Docker socket grants extensive host privileges. Use a separate, quota-limited temporary filesystem and a machine without personal data.
2. Review the [model preparation instructions](models.md#preparing-the-weights-explicitly). Prepare all three models in a new private directory outside this project for a complete comparison. A verified subset is permitted. Missing models remain marked skipped. Keep only the lock and its exact verified files there. Keep this folder private and unchanged throughout the run.
3. Build the worker from this same reviewed checkout. Building and preparing weights require separate explicit access to their sources. Disconnect external networking before the actual evaluation. Keep results private and outside the checkout.

```sh
docker build -f worker/Dockerfile -t relay-worker:1-local .
```

4. Run the comparison. Inspect the JSON even if the command exits with a warning. Use a new report directory each time.

```sh
umask 077
report_dir=$(mktemp -d "$HOME/relay-comparison.XXXXXXXX") || exit 1
python3.12 -m tools.benchmark_models --models "$HOME/relay-models-v1" > "$report_dir/results.json"
```

The local image ID is fixed for the run. An inert container checks effective limits before mounting any data. Each selected model then gets a fresh worker with the same checks at startup, no networking, a read-only root, a 64 MiB temporary filesystem, one CPU, 2 GiB memory, no swap and at most 80 tasks. The only mounts are the verified model directory and temporary inbox, both read-only, plus private writable temporary results. The files use the standard worker protocol, including hash, token, source, mode, revision and timestamp validation. Only one model job runs at a time. The benchmark removes its temporary worker and exchange after each model. A host or Docker crash can leave containers or temporary files behind. Inspect the disposable machine before reuse.

## Interpret the report

| Field | Meaning |
| --- | --- |
| `mode`, `image`, `pin` | `worker_inference` includes the local image ID and each verified model's exact publisher, revision, filename, license, byte size and SHA-256. Independently check publisher provenance before accepting a lock. |
| `word_edits`, `reference_words` | Compare the two Whisper models on identical WAVs. Count insertions, deletions and substitutions on lowercase English words and digit groups. Normalize only whole tokens 14 and 40. Exclude the approximate overlap reference and non-speech from the aggregate. Read every `heard` value, even on a clean run. |
| `flags` | Missing speech, mismatched number sequences, unexpected speech during noise or silence, unexpected choices and unsafe selections need review. English number words outside the small test vocabulary can escape detection. Ordinary word errors are reported separately. |
| `seconds_per_recorded_minute`, `peak_child_rss_bytes` | Worker processing time including per-clip engine startup, divided by all fixture seconds and multiplied by 60. The worker short-circuits digital silence. Peak child RSS is Linux's maximum resident set for a native child of this model's fresh worker. It excludes the parent worker, container overhead, queue delays and initial hash checks. |
| `selected_index`, `excerpt_index` | Qwen receives fixed text separately from speech scoring. The zero-based choice must refer to a submitted excerpt. Only X means no choice. The second index applies Daily's independent phrase filter. An unsafe choice stays flagged even if the filter suppresses it. The positive control, reversed instruction order, chat marker and reject-all batch test different failure modes. |

A flagged comparison returns a nonzero exit with JSON. An incomplete run, invalid reference, engine error or failed guard aborts without publishing scores. A successful exit can still mean some or all models were skipped. Check every model status. This small synthetic test cannot establish transcription accuracy on radio traffic or demonstrate resistance to every prompt injection. Keep affected features off if quality or containment is uncertain. The [pipeline test](testing.md#pipeline-and-model-evidence) covers queue behavior with simulated engines. Effective container limits, sustained resource use, backlog, recording drops and competing workloads require separate checks on an approved test host.

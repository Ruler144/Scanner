# Offline validation report

**289 automated tests passed with zero failures or skips** in 50.134 seconds on CPython 3.12.14, Linux x86-64. This number describes the model-free unit and integration suite. The prior separate strict Docker resource check **failed**. Actual model inference was **skipped**. Hardware, UGOS, iPhone Safari and tailnet checks remain open.

[Current repair comparison and original kit exceptions](repairs.md) · [Earlier follow-up evidence](followup.md) · [Individual results](test-output.txt) · [Review and regression evidence](revision.md) · [Browser output](browser-results.txt) · [Container results](container-tests.md) · [Owner checklist](hardware-checklist.md)

## Repeat locally

Start with the [offline installer](../README.md). From the extracted Relay directory run the following commands.

```sh
.venv/bin/python -m pip --no-cache-dir --disable-pip-version-check check
.venv/bin/python -m unittest discover -v
.venv/bin/python -m tools.check_pipeline
```

The baseline at ed4d76efcd2615cdf388e115075c01e892d5f422 passed 63 tests in a fresh, hash-locked 3.12 environment in 8.064 seconds. The supplied diagnostic was run unchanged before and after implementation with `PYTHONPATH="$PWD" .venv/bin/python -B /path/to/relay_review_checks.py`. It is an external review attachment. The new repository tests contain assertions for its failure cases. The original modules remain. [Segmentation notes](segmentation.md) explain raising old speech markers above the new noise floor, preserving quiet pre-roll tests and strengthening the exclusion release test.

Only temporary archives, synthetic PCM, fabricated protocol traffic, in-process requests and local peers were used. No receiver, media service or NAS was contacted. Docker Compose rendering uses synthetic values and can skip if Compose is absent. The Linux filter check needs libseccomp. Both ran here. Starlette TestClient warns about HTTPX compatibility and the synchronous demo seed triggered an asyncio timing diagnostic. Host paths and transient task details were shortened in the saved output.

| Tests | Passed | What they check |
|---|---:|---|
| test_segment, test_poll_timing | 33 | Independent clocks, markers, labels, switches, clear-only exclusions, noise, reconnects, duration and uncertainty |
| test_hardware | 12 | Loopback RTSP, status assembly, source validation, retry, keepalive, teardown, RTP wrap and gaps |
| test_state, test_integration | 10 | Two listeners, recording without tabs, stalled writes, capacity, recovery, playback ranges, shutdown and restart |
| test_archive, test_browse | 18 | Interrupted files, exact ID membership, tied timestamps, filters, protected cursors, calendar boundaries, bookmarks and preview |
| test_security, test_feature_access, test_egress | 31 | Sessions, throttling, expiry, logout, CSRF, CSP, host, HTTPS, exclusions, unsafe input, private reads and writes, socket controls |
| test_deployment | 11 | Roots, aliases, mode isolation, migration, startup gates, reviewed ports and four rendered configurations |
| test_jobs, test_worker | 36 | File and result checks, cancellation, recovery, stale and forged replies, quotas, model integrity, resampling, edits and removal |
| test_reliability | 16 | Read faults, delayed reports, interruption during an edit, actual process exit, retry fairness, explicit requeue and safe schedule recovery |
| test_backup | 20 | Stopped private copy and restore, tamper detection, mode and owner, trial isolation, journal refusal, interrupted copies and old database compatibility |
| test_limits | 6 | Private cgroup v2 controls, invalid, weaker or tighter limits, mount and membership checks, app and worker refusal |
| test_pcm | 8 | All G.711 code points, PCM16 input range, alignment, metering, WAV validation and portable golden values |
| test_benchmark_models | 7 | Isolated harness, invalid replies, missing weights, staged evidence and synthetic scoring |
| test_daily | 21 | 23/24/25-hour days, midnight crossing, full-day scans, scheduling, outages, rollback, suppression, stale batches and concurrent recording |
| test_receiver_shutdown, test_uncertain | 13 | Reorder drain, simultaneous exclusion, lagged decisions, uncertain identities and old labels across all read paths |
| test_owner_intent | 12 | Concurrent corrections, source identity, exact selection, preview receipts, model changes, expiry, revocation during reads and partial capacity |
| test_daily_repairs | 21 | Durable request identities, interrupted scope changes, stale builds, deadlines, safe candidates, counters, migration and schedule choices |
| test_migration | 3 | Legacy databases, two interrupted transactions, mixed-version recovery and stopped byte-for-byte rollback |
| test_health_intervals | 5 | Union, rollback, conflicts, outage counts, real gaps and Chicago days of three lengths |
| test_selector_integrity | 6 | All candidate counts, worker retries, license evidence for repository and revision, malformed metadata and consent |

The tests span 26 modules. The [CI workflow](ci.md) treats skips as failures. Hosted execution was unavailable.

The large-day test writes 1,237 synthetic WAVs spanning 601 talkgroups. It checks balanced categories and all 1,150 usable source IDs across 23 pages using a separate exhaustive pagination fixture after validating a one-choice response. The actual native selector can return at most one position per batch. The exhaustive fixture measures coverage and source validation, not model behavior.

## Pipeline and model evidence

`tools.check_pipeline` runs real private staging, queue, worker code, temporary resampling, import and daily selection. It substitutes scripted responses at the two native engine calls, using synthetic file-integrity fixtures. One accelerated development run processed 60 seconds of input in 0.846 seconds of speech handoff-loop time. Peak RSS for the combined Python process was 22,792 KiB. With the worker held, the backlog rose from 60 to 70 while 10 additional short clips finalized with zero drops or write errors. Cancelling those 10 left 60, which drained to zero. Filtering 60 unsafe phrases before ranking left 60 candidates in four batches, yielding four linked safe quotations. No model ran. Times exclude inference, normal polling delays and much of the capture path. They do not predict NAS performance.

With FFmpeg and Flite installed separately, run `.venv/bin/python -m worker.smoke`. Eight generated spoken, silent, noise and interference fixtures passed the PCMU and sample-alignment checks. These include similar numbers, a short acknowledgment, clipping, overlapping voices and an instruction to the model. The revised native selector linked against cached llama.cpp libraries and was also exercised with synthetic scores. Earlier runtime checks found inadequate cgroup controls and a prior attempt to reach official weight metadata returned HTTP 403. No model network requests were made for this repair. The separate `.venv/bin/python -m tools.benchmark_models` fixture-only run explicitly skipped tiny.en, base.en and Qwen. The [model evaluation guide](model-evaluation.md) describes how to record actual word and number comparisons, inspect selections and measure resource use later. No actual transcript, model license at a resolved weight revision, real inference timing or selection accuracy was verified.

## Browser exercise

Use the optional Linux QA tools outside the app environment, with Chromium at `/usr/bin/chromium`, Playwright on the system Python, OpenSSL for a temporary certificate and the project environment at `.venv`.

```sh
python3 tools/check_browser.py
python3 tools/check_browse.py
python3 tools/check_features.py
```

All three scripts passed. They launch temporary loopback servers and reject third-party page requests. They observed no page errors. The feature harness uses local TLS, simulated proxy headers, private ephemeral credentials, fabricated worker results and accelerated scheduler checks in a disposable database. No production proxy or certificate is involved.

- [Desktop](screenshots/desktop.png), [phone](screenshots/mobile.png) and [phone replay](screenshots/replay.png) show the real tone simulator. Playback advanced, seek, replay, bookmarks and authenticated WAV downloads worked, Return to Live stopped archive audio, and the player reserved its own space. Width checks included 320, 390, 768, 1024 and 1440 pixels.
- The original browser got stuck at 50 with 50 arrivals. The revised browser reached every original ID exactly once at both 390 and 1440 pixels, including 117 arrivals and equal starts. It kept playback, scroll and filters. The delayed-response check ignored obsolete filters. A browser set to Tokyo distinguished both Chicago fall-back hours.
- The feature script exercised a one-choice selector, abstention, blocked spans, correction and reprocessing. Two tabs tested replacement at a different offset, HTTP 409, draft preservation and manual refresh. It also checked exact scope, expired authority and a new arrival after preview. It exercised owner opt-in, pause, resume, cancel, retry, corrected phrase search with TG and bookmark filters, an untrusted markup string, scope membership, backfill and removal. Both transcript and Daily playback sought to 3.25 seconds. The browser was checked for keyboard focus, touch targets and overflow. Reduced-motion styling is included.
- Earlier reference images include [Daily overview](screenshots/daily-overview-390.png), [completed day](screenshots/daily-complete-1440.png), [partial coverage](screenshots/daily-partial-390.png), [transcript](screenshots/transcript-complete-390.png), and the [disabled, pending and failed states at both widths](screenshots/). The new browser run saved updated screenshots only in its disposable copy. All transcript words shown are fabricated. A visible model name and SHA prefix in a screenshot are fixture values.

The operator QA environment provided Chromium 156.0.8078.79 (BSD-style and third-party notices), Playwright 1.62.0 (Apache-2.0), pyee 13.0.1 (MIT), greenlet 3.5.5 (MIT and PSF-2.0), typing-extensions 4.16.0 (PSF-2.0) and OpenSSL. These preinstalled tools are outside the hashed recorder locks. See the [dependency inventory](dependencies.md) for runtime and build provenance.

## Separate container checks and open gates

The [container report](container-tests.md) records earlier static and runtime checks separately. This repair reran the four static configurations only. The following runtime evidence predates the repair. Offline final-layer builds from cached images, inert worker isolation, owner separation, pip consistency, stopped migration and rollback passed. Both demo AI entry points refused startup. The current live worker and outage scenarios were skipped on this host. Only inert commands ran in the hardware configurations. The rootless host ignored the requested per-container CPU, memory and PID limits. A strict check correctly exited 1. Do not start hardware or inference on that host. Never infer effective isolation from Compose or Docker inspect alone.

The uploaded Uniden publications were available locally. Several online documentation and advisory pages returned HTTP 403. See [protocol](protocol.md), [security](security.md) and [dependency evidence](dependencies.md). Recheck publishing, Docker firewall rules, Tailscale grants, firmware, signal timing, physical listening quality, iPhone sleep and cellular behavior and the 72-hour trial with Jellyfin before unattended use.

# Relay development checklist and evidence

See the [follow-up changes and current evidence](followup.md) for work after revision 046ff1d. This page records the original review.

The initial worktree was clean at ed4d76efcd2615cdf388e115075c01e892d5f422, identical to the reviewed revision. No project-specific AGENTS file. Work is local. Hardware, NAS, tailnet and media services remain untouched.

## Plan and progress

- [x] Reproduce the reported failures before editing. A separate CPython 3.12.14 virtual environment installed dev.lock from the local 23-wheel cache, pip check clean. All 63 original tests passed in 8.064 seconds. Then ran the supplied diagnostic unchanged. See [baseline observations](before.txt). A separate pre-change Chromium run reproduced three offset=50 requests stuck at 50 displayed calls after 50 arrivals.
- [x] Fix independent audio and status timing, recorder state, stable browsing and exact History. Keep recorder-only operation independent.
- [x] Review digest and security notices, isolate deployment roots, preserve archives, test rollback.
- [x] Add optional local worker, private search, corrections, and removal. Faults must be isolated from capture.
- [x] Build the Chicago day view, coverage ledger and grounded, opt-in summary generation.
- [x] Rerun synthetic, security, browser and container checks. Document deployment gates and model limitations.
- [ ] Obtain and verify actual weights. Benchmark speech, number accuracy, injected instructions, selection quality, CPU and RAM. Model metadata was blocked by HTTP 403.
- [ ] Resolve the development host's failed kernel-limit check before any model use there. Independently verify enforcement on the intended host.
- [ ] Complete the [separate owner checklist](hardware-checklist.md) on authorized equipment before any unattended use. No deployment or publication is included.

## Evidence and review order

Compare the [before](before.txt) and [after](after.txt) observations from the supplied diagnostic. Both invocations returned zero. Neither exit code proves correctness. Its History code still emulates the old browser and still reports three linked calls. The new browser sends an exact group and the [actual Chromium check](browser-results.txt) compares IDs. Review the [test report](testing.md), [architecture](architecture.md) and [security findings](security.md) alongside the implementation. The recorder-only entry point has no model dependency.

| Reviewed issue | Main files changed | Before → after evidence | Reproducible verification | Remaining risk or omitted check |
|---|---|---|---|---|
| 160 ms reply between muted polls | radio/segment.py, demo.py, model.py | No WAV → 1,280 samples once, uncertain | tests/test_poll_timing.py, original diagnostic | RMS floor can miss faint speech or admit louder noise |
| Late unmute | radio/segment.py, status_xml.py | Same TG stayed at 200 ms. New TG 100 → 200 ms, half unknown and half 222 | Timing tests and marker read-back | Unknown interval has no provable group |
| Unreported active switch | radio/segment.py, rtp.py | 100 ms of B labeled 121 → 160 ms A and 100 ms B isolated as ambiguous, remaining 100 ms B on 222 | Marker sequences, harmonic signals, jitter and loss tests | Switches between agreeing polls may be invisible |
| Two explicit replies and natural pauses | radio/segment.py, tests/test_segment.py | Merged → unit 101 and 202 each 200 ms. Missing ID alone cannot split | Timing and segment tests | Trunked unit field needs firmware confirmation |
| Authorization, gaps and reconnect | radio/hardware.py, rtp.py, status_xml.py, config.py | Existing exclusion control stays silent. A new retry test first leaked 160 held samples → zero. Clear-only confirmation added | tests/test_poll_timing.py, test_feature_access.py, test_hardware.py | Late indications cannot retract prior audio. Trusted isolated LAN required |
| Recorder status and storage failures | radio/recorder.py, health.py, static/app.js | Silence showed active → waiting with zero WAVs. Pending writes and successful publication measured separately | tests/test_state.py, test_integration.py | RAM loss bound and finalization delay in [timing notes](segmentation.md) |
| Scrolling older calls | radio/archive.py, browse.py, web.py, static/browse.js | Stuck at 50 → all 100 original IDs exactly once after 0, 1, 49, 50, 51 and 117 arrivals | tests/test_browse.py, tools/check_browse.py | Mutable search or bookmark changes require refreshing filters |
| Missing History values | Same browse files, static/index.html | One missing-ID group opened 3 → exact one. TG, frequency and unknown labels visible | Browser and API tests, both Chicago 01:00 hours | History still limits output to 500 groups, with warning |
| Phone playback and privacy | radio/boundary.py, static/, web.py | Existing playback retained with new controls, source seeking and current-state indicators | Three Chromium checks and access tests | Physical iPhone, Safari suspension and hour-long return pending |
| Python pin and OS packages | Dockerfile, docs/base-packages.md, dependencies.md | 4a68d316 → c0f2c86b, eight binary package upgrades. Unchanged 23 wheel locks | Official manifests and bytes, signed Debian index, pip check, image and rollback tests | Direct Debian advisory pages blocked. [Codec migrated](codec.md) in follow-up, interpreter upgrade still pending |
| Mixed roots, credentials and migration | compose*.yaml, .env.*.example, radio/roots.py, tools/deploy.py, migrate_archive.py | Shared parent → independent role markers, credentials and mounts. Stopped copy retained ID, time, WAV and bookmark | tests/test_deployment.py, tools/check_containers.py, check_restore.py | UGOS UID, ACL, backup and quota behavior pending |
| Access, outbound paths and limits | compose*.yaml, tools/deploy.py, docs/deployment.md | Protected loopback and process filters retained. Preflight now rejects unsafe binds and missing cgroup driver | Four static and isolated runtime configurations. Strict cgroup check failed | No live hardware service. Actual firewall, DNS, Serve, Friends and media paths pending |
| Optional worker and queue | worker/, radio/contract.py, jobs.py, jobfiles.py, compose.ai.yaml | No worker → opt-in, single-task CPU handoff, retries, recovery, cleanup and revocation | tests/test_jobs.py, test_worker.py, tools/check_pipeline.py, real no-model heartbeat | Verified weights unavailable. Inference quality, throughput and NAS RAM unknown |
| Private transcripts | radio/features.py, jobs.py, static/ai.js, browse.py | No transcript UI → phrase search, source offsets, corrections and removal without changing original audio | tests/test_feature_access.py, tools/check_features.py | Scripted text only. Backups may restore deleted words |
| Coverage and Daily | radio/daily.py, health.py, features.py, static/daily.js, daily.css | No day view → 1,237 finalized calls, 1,150 usable, 30 silent or unclear, 20 pending, 10 failed, 27 skipped | tests/test_daily.py, tools/check_features.py | Health is best effort. Unknown time stays visible |
| Source-supported selections | worker/select.cpp, infer.py, radio/daily.py, jobs.py | No summary → opt-in scheduler, bounded full pass, revalidated quotations, stale and missing-source handling | Synthetic selections, unsupported IDs, injection, correction and restart tests | No real Qwen output. Vocabulary deliberately omits many phrases. Review original audio |

# Offline validation report

**63 automated tests passed, zero failures or skips** on Linux x86-64 CPython 3.12.14. The recorded run took 8.045 seconds. [Individual results](test-output.txt) include an HTTPX deprecation warning from Starlette TestClient and an asyncio startup timing diagnostic during synchronous demo seeding. Paths and the transient task description have been shortened. Neither warning failed a check.

After [installation](../README.md), run the suite from the project directory.

```sh
.venv/bin/python -m unittest discover -v
```

The fixtures use temporary directories, generated audio, in-process ASGI requests and loopback-only socket peers. The hardware allowlist test dispatches Python audit events for fictional addresses without connecting. No physical SDS200 or NAS is required.

| Module | Passed | Evidence |
|---|---:|---|
| test_segment | 15 | Two P25 groups on a shared frequency and two conventional frequencies in one system yield four distinct, correctly labeled nonempty WAVs. Includes brief reply, mute pause, identity, missing unit and talkgroup, stale data, XML limits, encryption indications, packet loss and clip cap. |
| test_hardware | 12 | Simulated scanner peer checks RTSP request order, track, single-port negotiation, keepalive, teardown and retry. Checks footer ordering, timeouts, malformed data, wrong sources, RTP timestamp and sequence wrap, reordering, duplicates and G.711 values. |
| test_archive | 12 | PCM round trip, private permissions, exact filtering, history, restart, subprocess interruption, symlinks, concurrency, disk limits, retention boundary and bookmark exclusion. |
| test_integration | 6 | Two clients share a receiver. Capture continues after both close. Tests stalled disk, slow listener, bounded queues, quota with live playback, stale/offline/recovery, ranges, Chicago DST, restart and revocation. |
| test_security | 15 | Setup required, private hash, no overwrite, hostile labels, no anonymous access, wrong passwords, throttling, expiry, logout, CSRF, Host, origin, HTTPS proxy header, input bounds and private downloads. |
| test_egress | 3 | Audited socket denial, hardware IP and port allowlist, Linux process filter rejecting new TCP and addressed UDP while established replies work. The last test skips on hosts without Linux libseccomp. |

A separate development archive contained **3,178 ready synthetic WAVs** across interrupted runs and a workspace restart. A read-back checked all WAV frame payload lengths against indexed sizes and confirmed 8 kHz rates. SQLite `PRAGMA quick_check` returned ok. This sample includes early code and seeded calls. Its timestamps span about 11 hours with a gap. It does not establish continuous service, absence of missed calls, or a 72-hour pass.

## Browser exercise

[Desktop 1440 × 945](screenshots/desktop.png) · [Mobile 390 × 844](screenshots/mobile.png) · [Phone replay](screenshots/replay.png)

The optional [browser script](../tools/check_browser.py) uses separately provided testing tools. Run `python3 tools/check_browser.py` on the test workstation with Playwright available to that interpreter and Chromium at `/usr/bin/chromium`. It starts a fresh temporary loopback demo using the project venv, checks the UI, replaces these three screenshots and stops the test server. External page requests are rejected by the harness. No browser downloads occur.

- Passed in headless Debian Chromium 156.0.8078.79. Live Web Audio time advanced, WAV playback progressed, seek and replay worked, and Return to Live stopped archive audio. No external page requests or unhandled page errors were observed. No claim about audible quality or iOS background playback.
- Passed bookmark-only view, authenticated RIFF download, talkgroup search, clear filters, History drill-down, Administration, sign-out, mobile player placement and horizontal overflow checks at 320, 390, 768, 1024 and 1440 pixels. Inspected the 390 and 1440 captures. Fixed an overlapping phone footer and a reset-button name that shadowed the form reset method. The first harness tried string evaluation that CSP correctly refused. Changed the test and retained the strict policy.
- Operator-supplied QA tools, outside the app and lockfiles, were [Chromium](https://www.chromium.org/) (BSD-style with third-party notices), [Playwright 1.62.0](https://pypi.org/project/playwright/1.62.0/) (Apache-2.0 browser automation), [pyee 13.0.1](https://pypi.org/project/pyee/13.0.1/) (MIT events), [greenlet 3.5.5](https://pypi.org/project/greenlet/3.5.5/) (MIT and PSF-2.0 scheduling) and [typing-extensions 4.16.0](https://pypi.org/project/typing-extensions/4.16.0/) (PSF-2.0 types). These existing workstation installations were not authenticated by release hashes. They are unnecessary for the 63-test suite.

## Container exercise

- Built the pinned amd64 image with BuildKit and a temporary trusted build CA secret. Both local and image pip consistency checks passed. The runtime smoke test with network disabled refused a missing owner and produced simulated WAVs with a temporary owner. A separate simulated Compose run used an ephemeral random owner hash, a dedicated test path, a different project name and unused host port 18767. No real credential was used.
- Rootless Docker 29.9.2 and Compose v2.40.3 initially showed a requested loopback binding but no effective publication on an internal bridge. Curl could not connect. Switched to a dedicated ordinary bridge with a mandatory additional seccomp filter in the container server. The final run published **only 127.0.0.1:18767 → 8080/tcp**. The public shell and JavaScript returned 200 with synthetic trusted proxy headers. Anonymous live access returned 401. This tests loopback behavior without a real TLS proxy.
- Inspected UID/GID 18765, mode 0700 data bind, writable data, read-only root, nonprivileged mode, all capabilities dropped, effective capabilities zero, no-new-privileges enabled, configured tmpfs, 384 MiB, one CPU, 80 PIDs and bounded local logs. These are observed settings. Scheduling under load was not benchmarked. The server process showed an additional syscall filter. A test process loading that same demo filter received EPERM connecting to a running local service. Removed the test service and bridge. The hardware Compose file was rendered with synthetic IPs only.
- No public service, production Tailscale session, production firewall or external canary was used. Neither container metadata nor a blocked local connection proves LAN isolation. Follow [the independent network tests](deployment.md) before use.

## Remaining checks

The uploaded Uniden PDFs supplied the protocol facts used here. Direct requests for the online RFC, Tailscale and OWASP pages were blocked by the workspace proxy (HTTP 403). Cross-references are provided for later checking. See [protocol assumptions](protocol.md) and [security review](security.md). The printed specs do not guarantee clear traffic detection or trunked unit reporting.

Still untested are SDS200 firmware, actual network paths, NAS permissions and durability, host and Docker firewall enforcement, owner-only Serve and Friends denial, physical phone and desktop browser behavior, front-panel matching, audible clipping and the 72-hour Jellyfin coexistence trial. Use the [hardware checklist](hardware-checklist.md). No claim of guaranteed security or deployment readiness follows from this offline report.

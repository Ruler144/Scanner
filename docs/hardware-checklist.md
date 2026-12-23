# SDS200 acceptance log

**All checks pending.** No live scanner, NAS, Tailscale policy, Friends account, production firewall or phone has been tested. Synthetic peers test assumptions only. Check each box after direct observation and keep evidence privately. No testing requires changing scanner programming. If a signal is unavailable, leave that item pending.

Record the date in UTC, usable host RAM before the test, image ID, UGOS, Docker Engine and Compose versions, SDS200 firmware version, Tailscale version, client OS and browser versions. Keep addresses, credentials, callsigns, radio IDs and raw packets out of public bug reports.

## Before any connection

- [ ] Confirm you may receive, privately record, store and remotely listen to all programmed traffic. Use only an already authorized, clear-only setup. Never attempt decryption. The SDS remote commands v2.00 PSI/GSI Property table (page 19) describes Mute and P25Status but does not establish a reliable clear-audio indicator. Status can be late or missing and uncertain audio can be saved. If the scanner could output unauthorized traffic, stop here.
- [ ] Complete the [deployment guide](deployment.md) through the firewall gates using synthetic data first. Check backups, clock synchronization, NAS storage reserve and projected 72-hour growth. The default 2 GiB holds at most 37.3 hours of recorded PCM before overhead. Allow 3.86 GiB for 72 continuous hours plus room for indexes, files, snapshots and the reserve. A 30-day preview is no storage guarantee. Measure usable RAM and available disk before trial. Increase the budget only when safe for other services.
- [ ] Check [protocol assumptions](protocol.md) against the manufacturer's documents for your firmware. Verify Ethernet link and the reserved LAN IP locally. Check no existing bridge, media service or NAS process uses the selected ports.
- [ ] Release the single SDS200 network audio session. Close other scanner listeners, players, auto-reconnecting clients and scheduled recorders on all devices. Allow the existing session to time out. If occupied, inspect the known clients. Never force a remote reset or send control commands.
- [ ] Confirm UGOS Pro and the Docker firewall backend, a patched Engine 28 or newer and persistent firewall rules after a planned reboot. Validate the active root, mode marker and unique owner login. Inspect all mounts. The inactive owner hash and recordings must be absent from the container. Inspect web, scanner-only UDP, DNS, host services, inter-bridge and internet paths separately. Confirm hardware requires manual start.
- [ ] Confirm an active Docker cgroup driver, private cgroup v2, successful startup checks and kernel-enforced per-container limits, including after reboot. The [development engine](container-tests.md) accepted the Compose settings without enforcing the requested memory, CPU or PID limits. Verify the running process’s cgroup as described in the [deployment guide](deployment.md) before any hardware or model trial.
- [ ] Verify the existing Tailscale daemon can reach host loopback, the owner alone has access to the dedicated HTTPS port, Friends still reach Jellyfin 8899 and Seerr 5055 while the radio login page is unreachable, and direct LAN and tailnet web ports are denied. Check the UDP inbound and outbound firewall controls separately. Only then follow section 5 of the guide.

## Observe first contact

- [ ] Confirm one RTSP session to the configured scanner on TCP 554. Check the resource `/au:scanner.au`, PCMU payload 0 at 8 kHz, successful OPTIONS, DESCRIBE, SETUP and PLAY, GET_PARAMETER keepalives and the server-reported source port. Compare advertised RTP client port, container port, NAS LAN port and incoming packet destination. All four values must match the same single even port from SETUP. Confirm no unexpected egress using scoped firewall counters. If diagnostic traces are essential, limit them to the device, interface and shortest interval, store privately and remove them securely after review.
- [ ] Confirm UDP 50536 replies to status polls, XML framing (including Footer No and EOT for multipart replies per the Virtual Serial specification §3), names, MHz units and Mute/Unmute polarity. Treat any firmware-specific encryption indicators as unverified until documented. Check current timestamps and no unexplained invalid messages in Administration. Repeated stale status or silent audio means the integration has not passed. Stop and investigate using redacted, fabricated fixtures.
- [ ] Compare naturally received calls against the front panel. Match two different MOSWIN talkgroups that reuse one voice frequency by system and talkgroup ID. Verify display names, department, site and unit when shown. A voice-frequency change alone must not split a call. Confirm an absent unit stays unknown. Check two conventional channels in the same system by name, frequency and modulation. Verify transitions produce distinct WAVs.
- [ ] Observe quiet periods beyond the five-second media timeout. Check whether the scanner sends continuous silence or stops RTP. Record any repeated reconnects or missed leading audio when traffic resumes. Do not mark a silent interval as fully monitored without verifying packet behavior.
- [ ] Compare live and saved audio to the scanner at low listening volume. Check first and last syllables, short replies, pauses, distortion, background hiss, clipping and channel contamination. A long call may be divided at the safety cap. Listen for clipped replies entirely between polls, compare any uncertain label against the observed transition and make sure the old unit ID does not carry over. Check timestamps in Chicago time, durations and playback of downloaded WAVs. If necessary adjust only `PRE_ROLL_MS` or `END_DELAY_MS` between trials. Recreate the recorder alone after a graceful stop, then repeat.
- [ ] Open two authorized browsers and verify a single scanner session. Pause one and change its listening volume. Neither action may interrupt the other listener or change recordings. Close both browsers and leave the phone locked for an hour during known activity. Find a saved call by time or channel, seek, replay, bookmark, and return to live without overlapping audio. Confirm bookmarks after a graceful restart. Verify TEARDOWN on stop and release of the scanner session.
- [ ] Rehearse [verification and recovery](backups.md) on a stopped synthetic copy. Check owner login, WAV hashes, bookmark IDs, corrected text, suppression records and schedule settings. Preserve the independent digest and verify again after storage changes.
- [ ] Test graceful stop, session release, private backup and manual restart after firewall verification. Confirm pending files are reconciled and the last completed WAV, timestamp, bookmarks and IDs survive. Compare interrupted-write tests in an isolated synthetic copy. Never force power loss on a shared NAS.
- [ ] With approval, briefly interrupt only the dedicated scanner Ethernet path. Confirm offline indication, no simulated fallback, bounded reconnection after restoration, and a new correct identity. Check gaps and counters. Exercise isolated status loss only in a controlled lab. Unknown audio must not be assigned to a previous unit. Confirm recording can continue during a naturally occurring WAN outage or on an isolated local trial with no internet. Do not disrupt shared NAS networking.

## Mobile and access checks

- [ ] On the owner's iPhone with Wi-Fi off and Tailscale on, open the exact HTTPS URL in Safari, verify the certificate, sign in and tap to listen. Test a cellular handoff and a screen lock. Safari may suspend sound and require another tap. Confirm recording continues on the NAS. Repeat playback, download and sign-out on Windows and macOS.
- [ ] Confirm signed-out and expired sessions cannot retrieve call details, live audio or previously copied download URLs. Verify the browser requires a new login. A file already downloaded to the device remains private data that needs protection.
- [ ] Repeat the full access table in the deployment guide. Friends, non-owners, ordinary LAN clients and public clients must fail before login. Verify Friends' normal media paths still work and confirm no Funnel route or router exposure.

## 72-hour trial alongside Jellyfin

Keep the existing Jellyfin setup unchanged. Record a normal playback baseline first, then observe during ordinary use, including at least one busy period and times with no dashboard open. Use Administration, UGOS monitoring and `docker stats --no-stream` for the recorder. Time a sample from receiver activity to searchable, playable WAV. Note known dropped calls, free RAM and latency under peak load. Keep the log private.

| Elapsed | Uptime / restarts | Calls, drops, gaps, reconnects | Used / free disk | CPU / RAM | Jellyfin playback and sample WAV quality |
|---|---|---|---|---|---|
| Start | Pending | | | | |
| 1 hour | Pending | | | | |
| 24 hours | Pending | | | | |
| 48 hours | Pending | | | | |
| 72 hours | Pending | | | | |

- [ ] Sample calls and bookmarks across each day, check UTC ordering, compare growth with available space and verify no unexpected restart, truncation, sustained stale status, permission change, blocked recording or unexplained gap. Reconcile counters with observed traffic. Confirm no regression in normal Jellyfin service.
- [ ] Mark a pass only after 72 continuous hours and the preceding checks. On a privacy, isolation, disk or stability failure, stop just the recorder with `python3 tools/deploy.py hardware stop` (include `--ai` before stop if active), remove only its dedicated Serve listener, preserve private evidence and follow the rollback guide. Leave the integration pending until corrected and retested.

## Optional AI comparison after the recorder-only trial

Leave AI off until the owner approves processing of eligible traffic, independently reviews verified local weights and grants a separate disk budget. Repeat a comparable busy period with Jellyfin at similar load. Start with synthetic spoken phrases and controlled model failures. Do not start an unattended hardware trial on the owner's behalf.

- [ ] Complete the [synthetic model comparison](model-evaluation.md) first. Inspect word and number errors, hallucinations on silence or interference, unsupported selections, latency, peak memory and the exact model and image hashes.
- [ ] Confirm the worker sees no interfaces beyond loopback, no owner hash, archive, NAS services, media folders or ports, and has read-only model and inbox mounts. Confirm result quotas on disk, one CPU and effective RAM limits. Confirm background services still record after a worker stop, restart, missing model or timeout.
- [ ] Compare listening and clipping, actual available RAM, peak CPU, free disk, seconds per recorded minute, job delay, queue growth, drops and Jellyfin impact with and without processing. Include retries and a day refresh. If pressure increases or playback degrades, pause processing, then return to the base configuration.
- [ ] Confirm machine output is marked unverified. Check ambiguous speech, uncertain labels, search, timestamp links and removal. Compare numbers and excerpts directly to source audio. Confirm partial summaries disclose omissions, prior reports cannot reveal removed data and automatic jobs respect owner settings after reboot.
- [ ] Verify a separate production profile and both new owner confirmations before any further use. Check the same owner and Friends access tests for search and daily data, including logout and expiry.

| Compared workload | Free RAM / peak worker RAM | Free disk / working bytes | Seconds per recorded minute / queue growth | WAV delay / drops | Media impact |
|---|---|---|---|---|---|
| Recorder only | Pending | | | | |
| Transcription | Pending | | | | |
| Daily summary | Pending | | | | |

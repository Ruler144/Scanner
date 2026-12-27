# Relay follow-up review

All four findings were present on [main at a8e2ccdc282bbe80bf7d799cc03512e9d8600bb5](https://github.com/Ruler144/Scanner/commit/a8e2ccdc282bbe80bf7d799cc03512e9d8600bb5). The remote tip matched the [review reference](https://github.com/Ruler144/Scanner/pull/1#issuecomment-8082364103) at checkout and on recheck. Work used a separate checkout on `repair/relay-owner-storage-lifecycle`. All fixtures were synthetic. No production access, publication, push, merge or deployment took place.

**Decision** — Ready for independent code review. Host isolation, hardware behavior and long-term recording performance still need separate qualification.

## 1. Stale transcript commands — repaired

**Reproduction.** The original endpoint accepted an action alone. A tab that predated an edit received HTTP 200 on removal and erased the only correction. After another tab removed a failed job, stale Retry returned 200 and staged one WAV. The old enqueue rule treated a removal marker as sufficient permission for a manual retry.

**Change.** The client sends the state and 64-character revision it actually displayed. Under the jobs lock, Relay compares both against durable state before changing the job, edits or report notification. Effective revisions incorporate edits and job identity. Skipped, cancelled, never-requested and removed views carry versions. Each new removal stores a random marker. Identical reprocessing cannot recreate the earlier version. The existing pending view also represents running work.

Retry requires a current failed job. Only a fresh explicit per-call queue request can opt back in after removal. Existing eligibility, scope, automatic processing, backfill, session and CSRF rules still apply. An owner who already saw a current transcript can still deliberately remove it during an audio outage. Reads continue to check audio provenance.

**Verification.** Stale or repeated operations return 409. Missing preconditions return 422. The UI disables pending commands, reports conflicts, requires explicit refresh and preserves a conflicting correction draft. Two real Chromium tabs exercised both reported sequences. API tests also covered concurrent duplicate submissions, stale cancellation and queue after cancellation, identical recreation, fresh opt-in, restart and legacy removal markers. No WAV was staged by the refused retry.

## 2. Replacement of the live archive — repaired

**Reproduction.** The old missing-file check considered the parent directory, but a successful path lookup could read a substitute WAV. A different valid WAV of equal size under the same name caused the sweep to erase the correction and suppress the completed day even after the original directory returned.

**Change.** Relay compares the current directory's device, inode and private ownership with the locked directory descriptor. It checks around verification, at missing-file confirmation and immediately before permanent revocation. File opens for WAVs and index preparation are relative to the locked directory. Header validation and metadata use one open file. Linux deferred playback, hashing and staging paths go through the still-open directory descriptor in `/proc/self/fd`. SQLite continues to use its normal pathname and journal semantics.

Uncertain identity withholds derived text, leaves the stored result, edit history, bookmarks and report intact and permits later verification. Daily can still show factual counts. Confirmed deletion or verified altered audio in the original tree still revokes affected work. No original recording is automatically deleted. A running process cannot validate a new directory as an intentional restore. Restore only when stopped.

**Verification.** Extended `test_unreachable_directory_is_not_confirmation_of_unlink` covers absent, empty, byte-identical and changed same-size substitutes, restoration, unchanged report selections and genuine unlink. Other tests swap during digest verification, staging and the last step before revocation, and exercise changed bytes in place, permission errors, EIO, temporary read faults and stopped restore. The recorder integration test kept live playback going, counted one failed write and saved the next call after restoration with one receiver start.

**Related finding.** The admin endpoint could return 200 with space from a substitute filesystem. It now reports 503 during the outage, as does an attempted bookmark change. Capacity comes from the locked descriptor. Demo seeding checks the published archive tail without depending on free-space reporting. Recording status remains available. A call dropped while storage is unavailable cannot be recovered from that counter.

## 3. Recorder and worker shutdown — repaired

**Reproduction.** With both services running the old NAS command selected only the base configuration. With only a worker it issued no stop at all and printed success.

**Change.** The NAS helper inventories the local Compose project, checks the original working directory, ignores one-off runs and unrelated services, and selects live radio and worker containers by mode. Conflicting ownership, duplicate live roles or ambiguous modes block the operation. It uses the appropriate base file and AI overlay with explicit service names. If required settings are missing or unreadable, only the previously identified full container IDs are stopped. The helper retains configured stop timeouts, checks a fresh inventory before success and leaves containers, networks, models, configuration, databases and volumes in place. No pruning is involved.

Switching modes, dropping AI or restarting with an orphan now stops the previous services before changing the firewall. Demo requests closed rules for both scanner bridges. An ordinary stop does not change firewall rules. Existing recorder shutdown drains the receiver and writer in order. The lower-level deployment helper still requires the correct mode and `--ai` option for manual operations.

**Verification.** Unit tests cover both modes, both services together or singly, created/exited/restarting services, mixed modes, incomplete settings, collisions, mode switches, disabling AI, idempotence and a container that stays active. The isolated Compose test ran all six mode/service combinations with inert Python processes, required exit code zero, repeated stop and kept a bystander and one-off worker running. It used a random project, no network, mounts or published ports, and cleaned up only its own fixtures. This tests Docker signaling separately from the recorder's queue-drain tests.

## 4. Unconfigured hardware start — repaired

**Reproduction.** On the original build, validation parsed an empty IP before reaching the friendly message. The internal exception was `AddressValueError: Address cannot be empty`. The outer CLI already caught ValueError, so the reproduced problem was unusable guidance. An uncaught CLI traceback was not required to reproduce it.

**Change.** Check both fields before parsing, enforce distinct RFC1918 IPv4 hosts, keep the .0 and .255 exclusions and give the exact `tools/nas.py scanner` command. Missing files or keys include setup or repair guidance. Shared recorder configuration validation also catches invalid limits and origins. Missing or malformed hardware safety fields now fail before switching. Neither gate is granted by validation. The firewall proof and owner clear-only confirmation still precede hardware launch.

**Verification.** The settings tests exercised both address fields independently with missing, blank, whitespace, malformed, unspecified, public, link-local, loopback, shared, IPv6, .0, .255 and duplicate addresses. Mocks checked that invalid input could not contact the scanner, run Docker, alter firewall rules, invoke owner setup or start or stop a service. Separate tests cover missing configuration files, incompatible settings and withdrawal of both confirmations after address changes.

## Independent review additions

A second review of a525e12 reproduced all four original findings on a8e2ccd and confirmed the repairs. It found two problems in the repairs and corrected them.

- **A permission change stopped recording.** The new directory check also required mode 0700 before every write. If the archive folder's access was loosened while Relay ran, every later call was dropped. Recording, playback, bookmarks and capacity now require only the same directory. The console shows a warning until the folder is private again. Startup still refuses a folder that is not private. Verifying, showing or permanently revoking transcripts still requires the same directory with private access, so nothing is deleted on the evidence of a folder that others could alter.
- **Stop could refuse its own containers.** Compose records the folder path as typed. Starting Relay through a symlink made `nas.py stop` report a different owner and leave the services running. Folders are now compared by identity. Missing and different folders are still refused.
- **A refused request could still take effect.** With the first correction above in place, Transcribe or Retry in a loosened folder saved the change and then returned 503. After the folder was private again, removed or failed work ran without a new request. Both now fail before anything changes. Calls recorded meanwhile are picked up automatically later.
- **An old stopped container could block Stop.** A stopped container left by another folder made `nas.py stop` refuse to stop a live service of its own. Stop now ignores containers that are not running. It still refuses if another folder's container is active, and Start still refuses either way because it could replace the leftover.

### Third review, of 5424b65

Eight supplied checks failed on 5424b65 and were judged correct. All pass now, with revision fields added to their requests where the interface gained them.

- **Faint sound could be credited to the wrong channel.** After the end delay, sound below the recording threshold was assigned to the previous channel before the next report arrived. The next report could name another channel or an exclusion. Only exact digital silence now closes a recording early. This is in the recorder itself and predates this branch.
- **A saved request was reported as failed.** If only the Daily database was unavailable, Transcribe, Retry, Cancel, Remove, corrections and settings were saved but returned 503. They are now accepted, with a visible warning and a durable retry.
- **A failed Generate lifted a report removal.** The new request is now stored first and the block is lifted last. A failure or a crash between the two keeps the day blocked.
- **Old forms could override newer decisions.** Settings and schedule share one revision, and report removal and generation are bound to the report on screen. Missing revisions return 422 and old ones 409.
- **Optional work could delay the final recording.** Shutdown now tells Daily and the worker queue to stop without waiting, saves the last call, and only then waits for them.
- **Start did not recheck the NAS address.** `nas.py start hardware` now confirms that the saved address is still on this NAS and that UDP 41000 is free, or held by Relay itself, before it stops a service or changes the firewall.
- **The update guide ended in the demo.** It now explains how to return to real recording and confirm it.

### Fourth review, of 5880c2f

Seven supplied checks failed on 5880c2f and were judged correct. All pass now, unchanged.

- **A Daily fault prevented stopping transcription.** This came from the previous round, when settings began to share a revision with the schedule. The revision now has two halves. Pause and Off compare only the settings half, which needs just the Jobs database. The page keeps showing the true processing state. Two related gaps are closed as well. Removing a report had the same dependency, and Off also needed the recording index. A stop that cannot be saved halts processing in memory, until a restart.
- **Older forms could become valid again.** Each settings change, schedule change, removal and explicit report request now stores a fresh random token in a new `decisions` table. Older builds ignore the table. Transcription scope is separate, so this revokes no jobs.
- **Overlapping saves could restore a disabled schedule.** The reply to a save is now taken under the same lock as the write. An unchanged settings form must still match the schedule, so it cannot fetch a newer revision for an old schedule form.
- **A quiet reply could get the previous unit.** It now starts the announced unit's recording. Sound between two muted reports that cannot be placed hides the unit. This is in the recorder itself and predates this branch.
- **Another address could excuse a busy audio port.** `nas.py start hardware` now asks Docker which address and port the running recorder really holds.
- **Guides and tests.** The update guide now rebuilds the worker for transcription users. The channel filter browser check waits for its own request instead of any Daily response. A container startup test no longer races its own thread.

There is still no tested backup or restore without SSH. The Docker app guide says so.

## Files changed

| Area | Paths |
| --- | --- |
| API and UI | `radio/features.py`, `radio/jobs.py`, `radio/static/ai.js` |
| Storage and recording | `radio/__main__.py`, `radio/archive.py`, `radio/recorder.py`, `radio/web.py` |
| Configuration and lifecycle | `radio/config.py`, `tools/deploy.py`, `tools/nas.py` |
| Test support and regressions | `tests/actions.py`, `tests/test_backup.py`, `tests/test_daily_repairs.py`, `tests/test_feature_access.py`, `tests/test_integration.py`, `tests/test_jobs.py`, `tests/test_nas.py`, `tests/test_owner_intent.py`, `tests/test_reliability.py`, `tests/test_selector_integrity.py` |
| Verification | `tools/check_features.py`, `tools/check_lifecycle.py`, `tools/check_pipeline.py`, `.github/workflows/regression.yml` |
| Guidance | `docs/follow-up-review.md`, `docs/jobs.md`, `docs/ugreen.md` |

Existing test callers now send explicit preconditions. The shared test helper reads the current view for a fresh owner action. Stale-request tests deliberately retain the earlier view. No existing test was removed. No dependency, lockfile, Compose service definition, model, network publication or authentication change was required.

## Validation record

The original checkout passed 314 tests in 49.517 seconds. Before implementation, isolated reproductions demonstrated both stale commands, same-size directory substitution, incorrect NAS shutdown selection and the empty-address exception. A second comparison ran six regression methods on an archive of the original commit, adapting only the two action test helpers to send the original action-only format. All six exposed the old behavior, including the admin issue. The old run reported 11 failed assertions and 30 errors across parameterized subtests. All six methods passed on the repaired tree. These comparisons are separate from the suite totals.

| Check | Final result |
| --- | --- |
| Offline install and pip check | Passed with the existing hash-locked wheels on Linux x86-64, Python 3.12.14 |
| `python -m unittest discover -v` | **332 passed, 0 failed, 0 errors, 0 skipped** in 59.864 seconds. Matched all 314 original method names and added 18 |
| Recording and scanner simulation | Included in discovery. 13 hardware protocol tests including loopback status, RTSP and RTP, plus 11 receiver shutdown tests. No physical device |
| Backup and restore | 21 backup tests in discovery. Separate `tools/check_restore.py` passed synthetic snapshot save, upgrade and rollback using local prior and candidate images |
| `python -m tools.check_pipeline` | Passed. Simulated 60 seconds of speech, 1.226 seconds in the handoff loop, 23,212 KiB peak process RSS. Backlog 60 → 70 → 60 → 0. Ten additional calls saved with zero drops and zero write errors. Four batches and four linked excerpts |
| `python tools/check_browser.py` | Passed live audio UI, seek, replay, bookmark, download, filters, history, admin, mobile dock and sign-out |
| `python tools/check_browse.py` | Passed 390 and 1440 px layouts, pagination with arrivals, DST groups and stale responses |
| `python tools/check_features.py` | Passed authenticated local TLS, two-tab edit/removal/retry conflicts, draft retention, AI controls, scoped backfill and daily evidence at 390 and 1440 px. Browser scripts ran in disposable copies using Chromium 156 |
| Compose configuration | Passed rendering of both base configurations with and without AI and both UGREEN paste-in projects |
| `python -m tools.check_lifecycle` | Passed 6/6 using a local image override with Docker 29.9.2 and Compose 2.40.3. No production project names used for test services |
| `python tools/check_containers.py` | Passed the supported isolation and mount checks in all four configurations. Actual non-AI demo startup, authentication boundary and shutdown exercised. Both services refused AI startup when limits were unavailable. Live AI outage scenario skipped |
| CI and source integrity | [Upstream run 51691005529](https://github.com/Ruler144/Scanner/actions/runs/51691005529) succeeded on the base commit. Parsed the workflow and verified the sole change is the isolated lifecycle step after image builds. Local equivalent exercised with an image override. No hosted run on this branch. `git diff --check` passed |

The local test image copied the application and static assets at 36f2a96 (before the final Ctrl+C handler) over a cached recorder runtime with Python 3.12.16 using a network-disabled build. Worker diagnostics used an existing cached worker image. No clean registry rebuild or publication was attempted. The lifecycle fixture overrides the entrypoint and uses no actual scheduler or model. The real demo and simulated-engine pipeline are separate checks. Early test harness runs exposed an intentionally disabled Remove button during draft editing and old ready messages in restarted containers. The tests now exercise draft conflicts and removal separately and check readiness since the current start. Application protections stayed enabled.

**Additional shutdown check.** The initial bundle smoke test exposed a traceback when Uvicorn replayed Ctrl+C after shutdown. The new `DemoProcess` regression reproduced it on the original commit. The CLI now exits with conventional interrupt status 130 without printing the traceback. The test starts the actual loopback demo, waits for HTTP 200, sends SIGINT, inspects stderr and checks SQLite integrity, published rows and WAV membership after exit. SIGTERM handling is unchanged. The terminal test and loopback browser check were repeated after this change. The isolated container diagnostics predate this CLI-only change.

## Reliability and security review

- The recorder still owns the bounded writer queue. The original interrupted-write, saturated queue, restart, receiver teardown, authorization, encrypted/excluded traffic and source filtering tests passed. Recording does not wait for a model result. A forced kill or a disk stall longer than the shutdown grace period can still lose in-memory work.
- Existing SQLite transactions keep job changes and pending report notifications together. Changes are replayed after interruption. A jobs commit and daily refresh are separate operations. Restart, callback failure, backup transfer, revocation and stale result tests passed. No cross-database atomicity is assumed.
- No new telemetry, cloud processing, public ports, container capabilities or changes to the owner boundary were introduced. The Docker CLI and local administration account are trusted. Use one administrator at a time. A simultaneous external Compose operation can race with the final inventory. An ambiguous project requires manual inspection.
- Directory identity is a running-process guarantee. Use private local Linux storage with working locks, fsync and procfs. A later process cannot recognize a wrong but internally valid replacement mounted before startup. SQLite still uses path-based journals. Never replace a live archive deliberately or restore just one database. Hardware faults, live snapshot rollbacks and hostile privileged filesystem changes are outside the tests.
- The Docker host reports cgroup driver `none`. Strict `--require-limits`, running AI under enforced limits, the live worker outage check, privileged `check_nas.py --disposable-host` and `tools.check_docker_app --disposable-host` were not run here. Those rehearsals change host networking or require an isolated, cgroup-capable machine. No Tailscale sign-in, NAS access or scanner connection occurred. Repeat the hosted disposable checks before release. Then validate UGREEN permissions, firewall and ACLs, stopped restore, power/reboot behavior, sustained disk load and actual scanner timing on approved equipment. Model accuracy, native model resource needs and prolonged load are unverified.
- Separate maintenance note — the test client emits a Starlette deprecation warning about httpx. The existing locked dependency versions were preserved.

## Database compatibility, upgrade and rollback

There is no schema or database version change relative to a8e2ccd. Removal markers use the existing revision column. Older empty markers remain readable and stable across restart. No data rewrite is needed. Existing archive, job, daily, schedule and backup versions keep their earlier migration requirements. There is no recovery of corrections already purged by an older release without a suitable backup.

1. For review, extract the offline bundle in a fresh private Linux x86-64 directory with Python 3.12. From the Relay folder run `sh install-offline.sh`, then `.venv/bin/python -m radio demo`. Open `http://127.0.0.1:18765/` locally. End with Ctrl+C. This credential-free synthetic trial has no AI worker. Never expose it or point it at existing data.
2. Before any future installed upgrade, record the last known good source and image IDs, settings, owner permissions and verified model hashes. Stop in the original checkout. On the older version use the correct mode with `python3 tools/deploy.py demo --ai stop` if AI was configured, substituting the actual mode. For a plain service omit `--ai`. Check Docker for both recorder and orphan worker before copying. The UGREEN app projects must be stopped through their own controls.
3. Follow [stopped backup and verification](backups.md) for each mode, protect the private copies separately and rehearse restoration into new roots. Retain the original data unchanged. Keep demo and hardware, and the job exchange directories, separate.
4. After review and disposable-host qualification, build from the approved source and test against a restored demo copy first. Use [deployment guidance](deployment.md) and keep both hardware gates. Reload all tabs. Older clients without the new action preconditions receive 422. Review consent, pending work, saved edits, bookmarks and reports before resuming automated processing.
5. For rollback, stop and verify both services, preserve the newer data separately, then restore the prior release, matching settings and verified pre-upgrade snapshot into separate empty roots. Use fresh handoff directories. Recheck owner access and removal decisions before resuming. Restoring an older copy can revive previously removed text and omit later calls. The previous release also reintroduces the four defects, so keep it isolated until the cause is understood.

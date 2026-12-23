# Independent review of the Relay repairs

Reviewed on 2026-12-22 (Chicago). Baseline: the supplied source ZIP, described as `ce23584` plus 15 repairs. Six errors were reproduced, fixed and covered by tests. The [repair report](repairs.md) describes the earlier work and its counts are left as written.

## Errors found and changes made

| # | Severity | Error and evidence | Change | Test |
|---|---|---|---|---|
| 1 | High, privacy | The encryption filter matched only a few whole words. A status of `AES256`, `P25_ENC`, `Encryption`, `Encrypting`, `3DES`, `DES3` or `ADP` was treated as clear, so the audio would be played and recorded. | `radio/status_xml.py` matches any status word that begins with a known marker. Ordinary words such as Emergency and Silence stay clear. | `test_segment.py`: `test_encryption_wording_fails_closed` |
| 2 | Medium, data safety | One crash between the index write and the WAV write left a `damaged` entry. The backup tool then refused every later backup, including the one required before an upgrade. | `tools/backup.py` copies damaged entries unchanged after checking their exact size. Pending, missing, altered and unindexed files are still refused. | `test_backup.py`: `test_interrupted_writes_do_not_block_backup_or_restore` |
| 3 | Medium | whisper.cpp 1.9.6 limits a segment's end time to the audio but not its start time. One invented segment past the end caused the whole transcript to be rejected, twice, then marked failed. Found by reading the pinned engine source and replaying that output shape. Not observed with a real model. | `worker/infer.py` omits segments that start at or after the end of the audio. Other inconsistent times are still rejected. | `test_worker.py`: `test_segments_beyond_the_audio_do_not_discard_real_speech` |
| 4 | Medium | The file check included the volume's device number. Btrfs and LVM can change it on each mount, so a reboot could silently skip all waiting transcriptions. | `radio/jobs.py` no longer uses the device number. Inode, size and both timestamps are still required. Jobs from earlier releases stay valid. | `test_jobs.py`: `test_new_device_number_after_remount_keeps_pending_work` |
| 5 | Low | Each normal shutdown during a transcription used up one of its two attempts. Two restarts marked a healthy job as failed. | `radio/jobs.py` returns the active job to the queue on an orderly stop. Crashes and worker faults still count. | `test_jobs.py`: `test_orderly_restarts_do_not_use_up_attempts` |
| 6 | Low | A database error while confirming a backfill left the approval locked until it expired. Any recordings already queued were not reported. | `radio/jobs.py` releases the approval if nothing was queued, or reports the number that was. | `test_owner_intent.py`: `test_database_fault_during_confirmation_does_not_strand_the_approval` |

One maintenance change: the History query in `radio/archive.py` used a parameter style that Python 3.14 rejects. It now uses named parameters. Results are unchanged.

One existing test changed. `test_unpublished_or_damaged_recordings_and_databases` asserted that damaged entries block a backup, which is error 2. It now covers only pending entries, and the new test covers damaged ones.

## Checks

- Supplied source: 289 tests passed, matching the repair report. The supplied patch reverse-applies cleanly to the source ZIP. The source and offline ZIPs contain identical source.
- After these changes: 295 tests passed with no failures or skips. The simulated pipeline and all three browser checks passed.
- About 1.3 million malformed status, RTP, RTSP, SDP and worker messages caused no unexpected exception (supplied source).
- PyPI listed no known vulnerabilities for the 23 locked Python packages on the review date.
- No credentials or personal file paths were found in the source by pattern search.

## Still open

- **Not tested here:** the physical SDS200, the NAS, container builds and runtime limits, model downloads and real transcription. The [hardware checklist](hardware-checklist.md) still applies.
- **Encryption wording is a best guess.** Record what the scanner actually reports for encrypted traffic before unattended use. Exclude encrypted channels in the scanner's own programming as the primary control.
- A segment with zero length inside the audio still fails the whole transcript.
- Up to 32 Selected channels are allowed, but long names can reach the 4 KiB request limit first. The page explains this and refuses to save.
- **Rolling back:** an older build does not recognize the new file check for waiting jobs and will skip them. Queue those calls again, or restore the pre-upgrade backup.

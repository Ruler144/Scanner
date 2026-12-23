# Back up and restore a stopped Relay v2 data root

Use [the backup tool](../tools/backup.py) on a **trusted Linux maintenance host** with local storage and Python 3.12. It only needs the reviewed Relay source and Python's standard library. The tool runs offline, makes a separate copy and never starts a service. Start with a private, owner-protected **synthetic demo**. A credential-free trial and a legacy v1 directory have different layouts. See [deployment and v1 migration](deployment.md#7-backups-password-changes-and-rollback).

**Backups contain private plaintext.** Use encrypted local storage. Protect the key separately, disable sharing and indexing, check inherited ACLs and keep a verified copy offline. Keep the backup outside your repository, container mounts, model directory, media libraries, network shares and both Relay roots. A copy can retain removed text, old consent settings and an old password hash. Apply your retention policy to all copies and snapshots.

## What is saved

Each backup covers exactly one mode. It includes the mode marker, owner password hash, original WAV files and SQLite index with IDs, timestamps and bookmarks. It also includes health history if present and the paired jobs and daily databases if enabled previously. These contain job state, transcripts, corrections, suppression records, schedules and reports. The tool copies those files byte for byte. File identities and filesystem times change on restore. In-memory sessions and unsaved calls cannot be recovered.

The jobs database also preserves pending report updates and removals. If a notification was interrupted, the trusted app retries it when local processing next starts. Earlier v2 backups without that table remain compatible. A missed update from before the table existed cannot be recovered from a notification. Regenerate an affected day if needed after reviewing permissions.

Separately protect the corresponding reviewed source, image and ID, environment files, configuration, model checksums, permissions and network rules. See [rollback](deployment.md#routine-backup-and-rollback). Never copy old worker inbox or results files into a recovered service. Use fresh, empty handoff directories with the correct quotas and independently verified models.

## 1. Prepare the backup

1. Let queued jobs finish if possible and disable automatic schedules before stopping. An unstaged job may lack a saved WAV digest. Changed file identities can invalidate those jobs on restore. Check the queue and explicitly resubmit wanted work only after reviewing consent.
2. From the reviewed project directory, gracefully stop this project's demo with `python3 tools/deploy.py demo stop`. If it uses the worker, use `python3 tools/deploy.py demo --ai stop` instead. Confirm with the corresponding `ps` command and verify both processes are stopped. Keep every writer stopped throughout the copy. The archive lock only guards against cooperating processes. Disable automatic restarts during maintenance.
3. Verify disk space for a full copy plus overhead and for a separate recovery drill. Use local filesystems supporting file locks, private ownership and file and directory sync. Allow time for complete reads of the source and copy. The tool streams file contents and holds file names and checksums in memory.
4. Have the administrator prepare **new, empty parent directories** on protected storage, such as `/volume2/offline/relay-copies` for backups and `/volume1/private/relay-recovery` for restores. Use the service UID and GID and mode 0700. The tool creates the final named destination itself. Use absolute paths without links, bind aliases or `..`. Allow the service account to read the reviewed code and traverse only necessary directories. Keep other users out and inspect parent ownership and ACLs.

These examples assume a standard rootful mapping to UID and GID 18765. Adapt the paths and IDs for the actual host. Run as that service account. Keep demo and hardware separate. For hardware data use the explicit `hardware` mode and completely separate paths.

## 2. Create and verify

Choose a fresh name for every backup. In this example the existing demo root is `/volume1/private/relay-demo`.

```sh
sudo -u '#18765' -g '#18765' python3 -ISB tools/backup.py create demo \
  /volume1/private/relay-demo /volume2/offline/relay-copies/demo-001 --stopped
```

On success, copy the printed 64-character SHA-256 digest into a password manager or other trusted record **separate from the backup**, alongside the date, mode, release and backup name. The digest protects a full list of file names and hashes. Anyone who can replace both the backup and the trusted record can substitute data. Do not derive the expected digest from a suspect backup.

Paste the saved value in place of `PASTE_SAVED_SHA256_HERE` in this shell.

```sh
DIGEST='PASTE_SAVED_SHA256_HERE'
sudo -u '#18765' -g '#18765' python3 -ISB tools/backup.py verify demo \
  /volume2/offline/relay-copies/demo-001 --sha256 "$DIGEST"
```

Expect `Backup verified.` Repeat verification on the offline copy after any transfer, including the hidden files and preserving numeric ownership and modes. Verification and restore work with the original data directory unavailable. Keep the original intact.

## 3. Rehearse a restore

Keep Relay and the worker stopped. Use an isolated system, a matching reviewed release and a fresh destination. Never mount a backup as live data. The extra manifest deliberately prevents normal startup. The password-free trial requires an empty root or a trial root containing only the `demo` directory. Keep protected data, backups and recovery copies away from `.radio-demo` and leave all markers intact.

```sh
sudo -u '#18765' -g '#18765' python3 -ISB tools/backup.py restore demo \
  /volume2/offline/relay-copies/demo-001 /volume1/private/relay-recovery/demo-001 \
  --sha256 "$DIGEST" --stopped
```

Only after a successful exit, verify ownership and modes. Review credential changes since the backup and [rotate the password](deployment.md#routine-backup-and-rollback) if needed before exposing the service. Review the archive date, deletions, processing scope and schedules. A rollback can undo suppression decisions made after the backup. Keep newer data intact for separate reconciliation.

For a synthetic exercise, use the matching demo configuration with `DEMO_DATA_DIR` pointing to the restored directory. Repeat [deployment safety checks](deployment.md) with the worker disabled initially. Confirm owner login, call counts, playback, bookmarks, timestamps and coverage. Check corrections and reports only in an isolated demo using the optional worker setup with fresh handoff folders. Restoring hardware data grants no authorization to start hardware mode.

## Upgrade and rollback for the optional databases

The root layout remains Relay v2. Archive, owner hash and health formats are unchanged. Jobs and Daily each advance from SQLite schema 1 to 2 on first use with the optional feature enabled. There is no manual SQL step. The credential-free trial does not open these two databases.

1. Stop both processes and save a verified full backup as described above. Preserve your original reviewed source, both image IDs and configuration separately. Never upgrade your only copy. Rehearse on stopped synthetic demo data first.
2. Use matching app and worker builds, including selector revision `relay3`, with fresh handoff folders. Inspect stored settings before allowing automatic work. Older Selected lists go Off and paused. Enter exact identities and explicitly resume. An existing All setting starts future automatic scans at the upgrade boundary. Previously admitted work can remain in the queue. Legacy skipped work stays skipped. Old reports lack verifiable authorization and cannot be used. Review schedules, suppression and restored consent before requesting new reports.
3. A transaction covers each database independently. A failure can leave both at version 1 or Jobs at 2 and Daily at 1. The backup verifier understands both versions. Preserve the stopped files, resolve disk or permission problems and retry using this release. Never change version numbers by hand. If the databases cannot be opened, recording can continue with optional features unavailable. Recheck after restarting.
4. To roll back, stop both processes. Protect any post-upgrade data in a separate new backup. Verify the **pre-upgrade** backup against its separately recorded digest. Restore the complete tree to another fresh directory using the previous section. Use the matching older app, worker, configuration and empty exchange directories. Check IDs, times, WAV playback, bookmarks, transcript originals, edits and suppression decisions before resuming. An older program cannot be assumed to read the upgraded databases. Keep later recordings separate for reconciliation. No automatic merge is provided.

## Checks and failures

- The tool requires service ownership, 0700 directories and single-link 0600 regular files. It rejects active archive locks, unknown entries, missing required files, mixed modes, unexpected versions, journals, pending recordings, unindexed WAVs and incomplete copies. It checks SQLite integrity, canonical WAV headers and indexed sizes. An interrupted write that startup already marked `damaged` is copied unchanged if its file matches the recorded size, or is absent with a recorded size of zero. Relay never serves those entries. Check the damaged count in Administration before relying on a backup. Staged speech digests are compared with the actual audio. The tool reconstructs the manifest from the fixed directory layout and never uses saved manifest lines as paths.
- Creation and recovery read back the new copy before completing. Interrupted copies can leave a private directory with `.relay-incomplete`. Treat **any** failed destination as unusable. Keep it isolated and retry with a new destination. Never bypass the marker, remove a SQLite journal, alter the original, or loosen permissions to force a copy. For crash recovery preserve the entire stopped tree including journals in an encrypted filesystem snapshot and investigate a separate isolated copy using the matching release.
- A verified copy proves consistency with the saved digest. It cannot establish whether the source was already compromised or missing optional data, verify the owner's password, confirm every application-level relationship, or detect a previously altered PCM sample without a prior trusted hash. Keep earlier known-good copies. Trust the local administrator and service account and exclude other writers, including storage-management jobs that can replace paths.
- Run `.venv/bin/python -m unittest tests.test_backup tests.test_migration -v` for the synthetic recovery tests. These exercise development filesystems, real Relay data structures and scripted worker replies. They do not establish NAS ACL, encryption, power-loss, storage-controller or physical scanner behavior.

# Recording storage and recovery

## Finding a call

The owner can search the active mode by exact system, channel name, talkgroup, unit, frequency in integer Hz, source and bookmark state. IDs are text so leading zeroes survive. An empty filter includes missing values. The time window includes its start and excludes its end. Search returns the most recent calls first, ordered by UTC epoch seconds and opaque ID. A missing unit or talkgroup has no inferred value.

The archive stores UTC with fractional seconds. The console displays America/Chicago time. History covers the current UTC hour and 47 previous hours and returns up to 500 groups, newest hour first. A group uses hour, system, channel name, kind and talkgroup. Channels without a talkgroup also use frequency. A voice-frequency change on the same named talkgroup does not produce a separate history row. The recording shows the starting frequency. During the autumn clock change, two hours with the same local clock time have distinct UTC ranges. Use History to select the right occurrence. Unknown calls have their own group within each hour.

## Files and access

```text
RADIO_DATA/
    owner.hash                 deployed service only
    demo/archive/              synthetic calls only
    hardware/archive/          real calls only, after separate hardware enablement
        index.sqlite3          private metadata and bookmarks
        <32 lowercase hex digits>.wav
```

Both archives use the illustrated file layout. Each is initialized only when that mode runs. Use a dedicated, owner-controlled **local** filesystem with working POSIX locks and sync operations. The process holds an exclusive advisory lock on the open archive directory for its lifetime. A second recorder using that archive fails at startup. SQLite also checks the stored mode. Never run multiple ASGI workers.

Directories require mode 0700 and new files use 0600. SQLite may create a private rollback journal. The owner must also check inherited NAS permissions, ACLs, ancestor directories, indexing, backup and snapshot access. The database, audio and owner hash are private and **unencrypted by the app**. Use encrypted NAS storage and backups. Never share the data tree or put it inside a web directory.

Call IDs are random 128-bit values. Labels never become paths. A file must have a valid ID, a published database row, the expected WAV header and length, and pass file type, ownership, permission and link checks before the server returns its path. The HTTP server subsequently opens this path to stream the file. This assumes nobody else can replace files inside the private archive. These checks do not authenticate file contents against local attackers or detect bit rot.

## Capacity and retention

PCM uses 16,000 bytes per second plus a 44-byte header per call, about 55 MiB per continuous hour before index, filesystem and backup costs. The recorder splits long calls into bounded segments. Budget for both modes independently if you keep both archives.

- `RADIO_BUDGET_MIB` caps recording admission for the active mode. Usage includes database pages and indexed WAV bytes, including pending reservations and damaged payloads. This is a logical budget. It excludes filesystem block rounding, journals, snapshots, backups, other modes, unindexed files and credentials. Initial schema creation, recovery and bookmarks can still change database size. For a hard cap use a separately administered filesystem quota with headroom.
- `RADIO_RESERVE_MIB` is the amount of free space to leave on the volume. The recorder checks free bytes twice per save and adds a 256 KiB working margin for SQLite. Other processes can consume space between checks. Mounts with quotas may report more free space than this account can actually write.
- A call that does not fit raises `StorageLimit` in the writer. The service reports the drop, continues live listening and checks each new call independently. An I/O failure is reported separately. Missing audio cannot be backfilled.
- `RETENTION_DAYS` shows how many published, unbookmarked calls started strictly before the rolling cutoff and their total WAV bytes. A day is 86,400 seconds. There is **no automatic deletion, manual delete API or overwrite path**. Bookmarks are excluded even from the preview. To resume after reaching the limit, verify space and adjust the budget or migrate the stopped service to a larger private volume. Keep the reserve appropriate for other workloads.

## After interruption

1. The writer commits a pending SQLite row with the expected size. It exclusively creates the PCM WAV, syncs the file and directory, then publishes the row in a second transaction. Search and playback accept only published rows.
2. On startup, SQLite replays its own recovery as needed. The app verifies pending WAVs. Complete audio is published with an `interrupted` flag. For a recognizable short payload, it repairs only the unpublished length fields, discards any half-sample, and marks the clip `interrupted` and `truncated`. Published files are never rewritten.
3. Missing, empty and unrecognizable pending WAVs remain unavailable. The `damaged` count in the authenticated storage response records those rows. Unexpected permissions or I/O errors during recovery can prevent startup. Keep a copy and investigate privately. Avoid ad hoc database edits or renaming individual WAVs.

The in-progress segment and queued calls still in memory can be lost on abrupt termination. Filesystem or hardware failure can also defeat sync guarantees. Stop the service cleanly before making a consistent backup, restoring or migrating the whole private data directory. Include the database, all files and permissions. Follow the [deployment and rollback guide](deployment.md).

Run `.venv/bin/python -m unittest tests.test_archive -v` from the project directory to exercise the archive against temporary files. The interruption test exits a child process at three points in a write. It does not simulate a power loss, disk controller failure or NAS snapshot restore.

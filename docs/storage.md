# Recording storage and recovery

## Finding a call

The owner can search the active mode by exact system, channel name, talkgroup, unit, frequency in integer Hz, source and bookmark state. IDs are text so leading zeroes survive. An empty filter includes missing values. The time window includes its start and excludes its end. Search returns the most recent calls first, ordered by UTC epoch seconds and opaque ID. A missing unit or talkgroup has no inferred value.

The archive stores fractional UTC seconds. The console displays America/Chicago time. Enter exact channel fields in Filters. Enable **Uncertain only** to include unknown channels, incomplete identity, stale status and uncertain attribution. A missing unit alone does not make the channel unknown. If transcript processing is available, enter a phrase to search machine transcripts and owner corrections together with the other filters. The server receives all browser search terms in an authenticated, CSRF-protected POST body. A cursor contains no transcript or search text.

**Load earlier calls** adds up to 50 older results at a time. Recording continues without moving the open list. Select **Show new calls** to include arrivals. This starts a new window with the same filters. The arrival count includes late recordings even when their UTC starts are earlier than the currently displayed calls. Reapply a search to see changes to existing bookmarks and transcript results.

History covers this UTC hour and 47 previous hours. Each group uses hour, system, channel name, kind and talkgroup. A missing talkgroup also groups by frequency. Conventional groups include department and modulation. A voice-frequency change on the same named talkgroup keeps the same group. The recording shows the starting frequency. During the autumn clock change, two hours with the same local clock time have distinct UTC ranges. Use History to select the right occurrence. Each link carries the original group's exact fields, including empty strings and null frequency, and the saved-call boundary at the time History was displayed. If there are more than 500 groups, History shows a warning. Use Recordings filters or Daily for the rest.

### How browsing and daily scans stay consistent

- The authenticated browser uses `POST /api/browse`. A page cursor carries the oldest displayed pair of binary64 UTC start and 128-bit ID, plus the highest finalized SQLite row number at window creation. Rows must sort strictly below the pair and belong to that window. The archive only appends rows. A per-process HMAC-SHA256 key binds the cursor to this session and all filters. Changing filters starts over and late responses for previous filters are ignored. The original `GET /api/calls` is retained for compatibility. Its offsets are unsuitable for scrolling while new recordings arrive.
- Daily and backfill scans iterate finalized rows in the opposite direction with a fixed insertion boundary and at most 128 rows per batch. The archive lock is released between batches. Neither the browser page size nor the History limit caps the scan. Later inserts appear on the next scan, including calls with a backdated start. This gives a stable set of recording IDs. Mutable bookmark and transcript values can change during a scan.
- The row schema remains at version 1. On first open of a copied legacy archive, SQLite creates the additive `hourly_v2` expression index transactionally. It keeps any existing `hourly` index, call IDs, times, audio and bookmarks. Allow headroom for the index and its journal. A failed index build prevents startup. Preserve the stopped original until the copy has been verified.

## Files and access

Use independent, private, non-overlapping roots. A hardware root must never be mounted in the demo container. The following example shows two distinct deployments.

```text
relay-demo/                          relay-production/
    .relay-mode                          .relay-mode
    owner.hash                           owner.hash
    demo/                                hardware/
        archive/                             archive/
            index.sqlite3                        index.sqlite3
            <opaque ID>.wav                      <opaque ID>.wav
        health.sqlite3                      health.sqlite3
        daily.sqlite3 (optional)            daily.sqlite3 (optional)
        jobs.sqlite3 (optional)             jobs.sqlite3 (optional)
```

A local trial has synthetic calls and no owner hash. Health, daily and optional job databases in the mode directory may also have transaction journals. Include them in protected backups. Use a dedicated, owner-controlled **local** filesystem with working POSIX locks and sync operations. The process holds an exclusive advisory lock on the open archive directory for its lifetime. A second recorder using that archive fails at startup. SQLite also checks the stored mode. Never run multiple ASGI workers.

Directories require mode 0700 and new files use 0600. Relay refuses to start otherwise. If the archive folder's access is loosened while Relay runs, recording and playback continue, the console shows a warning, and transcripts are withheld without deleting anything until the folder is 0700 again. SQLite may create a private rollback journal. The owner must also check inherited NAS permissions, ACLs, ancestor directories, indexing, backup and snapshot access. The database, audio and owner hash are private and **unencrypted by the app**. Use encrypted NAS storage and backups. Never share the data tree or put it inside a web directory.

Call IDs are random 128-bit values. Labels never become paths. A file must have a valid ID, a published database row, the expected WAV header and length, and pass file type, ownership, permission and link checks before the server returns its path. The HTTP server subsequently opens this path to stream the file. This assumes nobody else can replace files inside the private archive. These checks do not authenticate file contents against local attackers or detect bit rot.

## Capacity and retention

PCM uses 16,000 bytes per second plus a 44-byte header per call, about 55 MiB per continuous hour before index, filesystem and backup costs. The recorder splits long calls into bounded segments. A 2 GiB recording budget holds at most 37.3 hours of continuous PCM before overhead. Continuous audio for 72 hours consumes about 3.86 GiB before overhead. The 30-day retention preview cannot guarantee 30 days of available recordings. Budget separately for both deployments, backups and any local processing.

**Remaining capacity** is the smaller of unused recording budget and free space above the configured reserve and SQLite margin, floored at zero. It is an estimate. Header, database and filesystem growth can prevent the next clip from fitting.

- `RADIO_BUDGET_MIB` caps recording admission for the active mode. Usage includes database pages and indexed WAV bytes, including pending reservations and damaged payloads. This is a logical budget. It excludes filesystem block rounding, journals, snapshots, backups, unindexed files, credentials, auxiliary databases and model or worker storage. Initial schema creation, recovery and bookmarks can still change database size. For a hard cap use a separately administered filesystem quota with headroom.
- `RADIO_RESERVE_MIB` is the amount of free space to leave on the volume. The recorder checks free bytes twice per save and adds a 256 KiB working margin for SQLite. Other processes can consume space between checks. Mounts with quotas may report more free space than this account can actually write.
- A call that does not fit raises `StorageLimit` in the writer. The service reports the drop, continues live listening and checks each new call independently. An I/O failure is reported separately. Missing audio cannot be backfilled.
- `RETENTION_DAYS` shows how many published, unbookmarked calls started strictly before the rolling cutoff and their total WAV bytes. A day is 86,400 seconds. There is **no automatic deletion, manual WAV delete API or overwrite path**. Bookmarks are excluded even from the preview. To resume after reaching the limit, verify space and adjust the budget or migrate the stopped service to a larger private volume. Keep the reserve appropriate for other workloads.

## After interruption

1. The writer commits a pending SQLite row with the expected size. It exclusively creates the PCM WAV, syncs the file and directory, then publishes the row in a second transaction. Search and playback accept only published rows.
2. On startup, SQLite replays its own recovery as needed. The app verifies pending WAVs. Complete audio is published with an `interrupted` flag. For a recognizable short payload, it repairs only the unpublished length fields, discards any half-sample, and marks the clip `interrupted` and `truncated`. Published files are never rewritten.
3. Missing, empty and unrecognizable pending WAVs remain unavailable. The `damaged` count in the authenticated storage response records those rows. Unexpected permissions or I/O errors during recovery can prevent startup. Keep a copy and investigate privately. Avoid ad hoc database edits or renaming individual WAVs.

The in-progress segment and queued calls still in memory can be lost on abrupt termination. Filesystem or hardware failure can also defeat sync guarantees. Stop the service cleanly before making a consistent backup, restoring or migrating the whole private data directory. Include the database, all files and permissions. Follow the [deployment and rollback guide](deployment.md).

Run `.venv/bin/python -m unittest tests.test_archive -v` from the project directory to exercise the archive against temporary files. The interruption test exits a child process at three points in a write. It does not simulate a power loss, disk controller failure or NAS snapshot restore.

### Browse regression checks

Run `.venv/bin/python -m unittest tests.test_browse -v` for in-process API checks. For the separate browser run, use Python 3.12 with Playwright available and Chromium installed at `/usr/bin/chromium`. Run `python3 tools/check_browse.py` from the project directory. The helper reads the locked app packages from `.venv` or a directory specified by `RELAY_QA_VENV`. It starts a temporary loopback-only service with a synthetic archive, disables automatic demo input and injects fabricated calls. It checks both 390 px and 1440 px views, two occurrences of the Chicago fall-back hour with the browser in Tokyo, delayed responses, active WAV playback, and lists that receive 0, 1, 49, 50, 51 and 117 additional matching calls. No real scanner or model is involved.

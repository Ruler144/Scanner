# Reviewing a Chicago day

Open **Daily** in Relay. Choose **Today**, **Yesterday** or a calendar date. The date comes from the service in America/Chicago even on a phone set to another time zone. Start with **All channels**, then choose a system, talkgroup, conventional channel or unknown group. **Open recordings** lists every matching recording, including calls that were never transcribed. Use **Load earlier calls** to continue. An hour or channel row opens the corresponding recordings. Selecting an excerpt starts the original WAV at its source offset. **Return to Live** ends recorded playback. Daily keeps the selected day and scope when visiting other sections.

## What is counted

- Activity works without the optional profile. It reads the active mode's finalized records in ascending batches of at most 128, up to a fixed insertion boundary, independent of Monitor filters, the 50-result browser page and the 500-group History limit. Each appearance of a clip counts once by its unique ID. Counts are clips. They cannot establish incident counts, occupancy or total traffic on a radio system.
- A clip belongs to the local date of its UTC start. The next midnight is exclusive. The complete stored sample duration belongs to that start day, including any silence, loss padding or portion across midnight. The crossing count identifies such clips. A split at the recording safety cap creates separate clips. Duration is derived from PCM bytes at 8,000 samples per second, rounded for display.
- Relay constructs both Chicago midnights before converting to UTC. The 8 March 2026 day spans 06:00 UTC on March 8 through 05:00 UTC on March 9. November 1 lasts 25 hours. The two 01:00 rows have different UTC keys and zone labels. The busy-hour list includes ties. Only hours with recordings have drill-downs.
- Talkgroups use exact system and group IDs across voice-frequency hops. A group's first recorded label may differ from a later label. Conventional channels use system, department, name, integer Hz and modulation. Missing values are explicit in a channel selection. Unknown identity is distinct from permission to collect audio.
- **Clips with gaps** counts matching saved clips with a packet-gap flag. Receiver-wide metrics include observed connection periods, offline periods, logged audio gaps and dropped recordings, including unsuccessful writes. Events use the Chicago date of observation. A gap can span clips or occur with no saved clip. Current capture and writer backlog are displayed separately on Today. **Update view** rescans finalized records. New clips can be in flight.
- Health recording is best effort. The receiver submits bounded events without waiting for SQLite. A separate thread writes minute-level counts, connection transitions and approximately 15-second checkpoints. Time across restarts or a scheduling gap over 35 seconds remains unknown. The latest interval can be unconfirmed. Relay clips connection intervals to the elapsed window and counts each instant once. Repeated observations of the same state mark the result degraded. Disagreement counts as unknown. Consecutive offline spans form one outage. A clock rollback preserves older evidence. Event or storage failure can degrade coverage. Health files are limited to 8,192 SQLite pages. Investigate an incomplete indicator instead of relying on zeros. Seeded demo calls and older imported archives have no matching health log. The single receiver may miss simultaneous calls even when online.

## Optional listening summary

See [model preparation](models.md) and [transcription settings](jobs.md). These controls require the protected owner service and optional local worker. Begin with one permitted call on demand. In Administration choose the verified speech model and transcription mode. Save, open a recording's details and choose **Transcribe**. Replay each segment before relying on its wording. **Edit** appends a dated owner correction. Search uses the current text. A previous machine result and version history remain visible until removal.

Enable **Allow local summaries** separately. **Generate now** uses already available transcripts for the selected day. **Refresh today** incorporates new material. A one-day backfill first shows the number and estimated work space for eligible recordings. It respects owner selections, existing jobs, prior removals and exclusions. Confirmation applies only to the reviewed set. If the preview has expired or the selection has changed, review a fresh preview. Check the number admitted and repeat after the queue drains if needed. Manual and scheduled summary processing apply to the whole date within the authorized settings.

### Reading coverage

The transcript breakdown follows the channel filter. A transcript can be usable, silent, unintelligible, pending, failed or skipped. Pending includes running attempts. Skipped includes disabled, never requested, excluded, cancelled, removed and out-of-scope inputs. An uncertain channel and a packet gap are separate flags. **Partial** reflects the full day's missing coverage, even when a filter hides the affected recordings. A complete summary can still miss activity due to monitoring gaps or transcription errors.

The processing totals describe the most recent pass across the full day. A pending refresh can show earlier counts while waiting for the next pass.

- **Sources fully processed** counts distinct usable recordings whose every span was checked. A span can finish with a privacy or evidence omission, a valid model selection or an explicit abstention.
- **Sources partly processed** have at least one checked span and at least one span still waiting or in a failed batch. Sources awaiting all their results are in neither completed count.
- **Sources ranked** counts distinct recordings in at least one successful model batch, including abstentions. A recording can be both partly processed and ranked. A recording with only withheld text can finish without ranking.
- **Failed batches** counts failures separately from **Batches with no selection**, where the selector explicitly abstained. **Excerpts withheld for privacy or evidence** counts rejected spans before ranking.
- **Highlights** counts currently displayable excerpts across the day and in the selected view. One recording may supply multiple excerpts. During a refresh, older valid excerpts can remain visible with a stale warning. Each page has at most 50 highlights.

### Grounding and limits

The output is a chronological selection of short, whole source quotations. Relay never asks a model to invent a narrative, join calls, identify a speaker or count incidents. Before ranking, Relay checks each span's start and end against the recording and applies a restricted radio vocabulary. The entire phrase must pass. It may have up to 20 words and 144 characters. Numbers, free-form names, addresses, links, unsupported words and long spans are withheld. A blocked phrase cannot crowd out an eligible one. An unavailable model leaves work pending and the factual overview accessible.

The selector receives at most 16 eligible excerpts at a time, grouped by UTC hour. It can choose one existing position or abstain. Invalid or multiple positions fail validation. The trusted service checks the date, permitted source, transcript revision, input membership, ordinal and offset. The Daily ledger stores references, revisions and counters. On display, Relay reloads permitted spans, rechecks privacy and timing, and uses trusted metadata for labels, times and audio URLs. Channel uncertainty stays visible. Source calls expand below each timeline page.

The restricted vocabulary omits many valid phrases and cannot guarantee redaction or truth. Labels and transcript details can still contain private information. An instruction within speech can bias a selection even when it cannot run a tool or generate a link. Check the audio. These unverified listening aids are unsuitable for dispatch or identifying anyone.

### Scheduling

The optional schedule starts disabled at 00:15 Chicago. It runs independently of open tabs. On first enable, today's trigger can request yesterday if the configured time has already passed. Re-enabling after deliberate disablement or changing the clock arms the next future local trigger. At 00:05 on February 22 after several days disabled, February 20 stays idle. At 00:15 Relay requests February 21 once. If scheduling stayed enabled during service downtime, Relay catches up only the most recent missed trigger. A skipped spring clock time runs at the first check after the gap. A repeated autumn time counts once, even across restart.

A change of transcription mode, exact channel selection or summary permission invalidates earlier requests, including empty, failed and pending reports. Saved transcripts remain available to the owner. Generate a fresh report to process earlier dates. If scheduling stays enabled, the scheduler arms the next future trigger when it sees the new authorization. Turning off summaries disables scheduling. Jobs honor pause, worker readiness, budgets and the dispatch window.

### Recovery and removal

Each manual or scheduled request has a new persistent random identifier. The queue and Daily check the identifier and authorization before accepting a batch, sending it to the worker, importing a reply, publishing and reading selections. Replacing a report retires outstanding jobs. Valid completed batches can be reused only under the same authorization, model, engine and matching evidence.

A stored insertion cursor reconciles late clips. Transcription results and corrections mark the affected day in the same durable jobs transaction. Interrupted notifications are [replayed](jobs.md#recovering-from-interrupted-work) even during pause. While a notification is outstanding, Relay withholds the selection and shows a pending state. A transient read error defers the affected date and leaves the factual view available.

The first outstanding change sets a one-second refresh deadline or keeps an earlier due time. More completions cannot keep moving the deadline later. Actual completion depends on the backlog, storage and worker. While ranking is underway, a snapshot of source IDs and revisions keeps each batch stable across polls and restarts. New arrivals request a follow-up pass. A lost or changed source invalidates that snapshot. Relay verifies the current request before publishing and rechecks references on display.

**Remove summary** clears its batches and prevents scheduled recreation until an explicit generation request. **Remove transcript** also clears edits and invalidates that day's report. An explicit per-call request is needed to opt that call back in. Original recordings and bookmarks remain in both cases.

### Upgrade and rollback

Stop both services and take a private [backup](backups.md) of the complete mode directory before upgrading. Jobs and Daily each use schema version 2. Health remains at version 1. The Daily upgrade adds request identities, authorization, snapshots and counters in a single SQLite transaction. An interruption rolls the transaction back so startup can retry. Version 1 reports lack an authorization identifier and stay hidden. Generate fresh reports as needed. Unknown versions fail closed for that feature. If an optional database fails, Daily can fall back to the recording index alone with a warning.

For [rollback](deployment.md#routine-backup-and-rollback), stop both services and restore the prior release with its entire matching stopped backup. Keep the archive, jobs and report databases together. Discard old worker transfers. Restoring earlier state can undo later removals, edits and settings. Review them before resuming processing.

# How a call becomes a recording

A receiver submits complete status XML and decoded mono PCM to one thread. Arrival times use a monotonic clock. UTC epoch seconds label the first frame of each clip, adjusted for buffered pre-roll. They approximate reception time, as scanner latency, UDP jitter, relative drift and the host clock can all affect that label. The code does not interpret RTP timestamps as UTC.

## Published fields and compatibility limits

The user-provided [Uniden SDS Series Remote Command Specification v2.00](https://info.uniden.com/twiki/pub/UnidenMan4/SDS100FirmwareUpdate/SDS_Series_RemoteCommand_Specification_V2_00.pdf) informed these decisions. Page references use the printed PSI/GSI sheet numbers. See [transport notes](protocol.md) for separate UDP and RTSP handling.

| Reference | Decision |
| --- | --- |
| PSI/GSI command summary p. 17, elements p. 18 | Parse UTF-8 XML with a single `ScannerInfo` root. Read direct child elements for ordinary conventional and trunk scan. Use the actual channel element to classify a snapshot. The summary example's screen and channel types differ. |
| PSI/GSI attributes p. 19 | Read `Property.Mute` as quiet for `Mute` and receiving for `Unmute`. Unknown or missing mute is uncertain. `P25Status` alone cannot establish encryption or authorization. |
| PSI/GSI attributes pp. 19–20 | Read `Name` from `System`, `Department`, `Site` and `TGID` or `ConvFrequency`. Read `TGID.TGID` as `TGID:xxxx`, `SiteFrequency.Freq` for trunk voice frequency and `Site.Mod` for site modulation. For conventional calls read `ConvFrequency.Freq`, `Mod` and `U_Id` (UID followed by decimal digits, or None). Use the conventional frequency for identity even if a conventional digital group is present. |
| PSI/GSI basic rule p. 27 | Limit labels to 64 characters. Database IDs and indexes are unsuitable as on-air identifiers. Never infer a unit or talkgroup from them, names or previous calls. |

**Trunk scan unit IDs may remain empty.** Page 20 lists no unit field for the trunked `TGID` element. Page 22 describes `TrunkingDiscovery` separately. This program does not enable discovery or request additional control data. To exercise the UI, some fabricated P25 calls include an explicitly labeled `TGID.U_Id` extension. Other calls omit it. The simulator also tests documented conventional unit fields.

Compatibility assumptions need front-panel verification.

- Accept explicitly labeled `U_Id` or `UID` on the active channel and `UnitID.UID` or `UnitID.UnitID` in the same report. Accept decimal digits, an optional UID or TGID prefix, or an i prefix on a unit. Preserve leading zeroes. Zero-only, non-decimal and absent IDs stay empty.
- Documented frequencies have an MHz suffix. Also accept kHz, Hz, bare decimal MHz and bare integer Hz. Require an exact integer result within 100 kHz through 2 GHz. Unknown frequency stays null.
- Permit root-level mute and alternate spellings (on, 1, true, muted, close, closed or off, 0, false, unmuted, open). These aliases require hardware verification.
- The defusedxml parser disallows DTDs, entities and external references. The input limit is 32 KiB before parsing. Reject duplicate identity nodes, more than 128 elements, depth over 8, more than 64 attributes per element or values longer than 512 characters. Strip control characters and bound display labels to 64 characters. Malformed input cannot refresh the last valid status. The receiver counts rejected snapshots.

## Authorization and exclusion

**Only operate on a receiver already limited to authorized, unencrypted traffic.** This is an external prerequisite, independent of channel certainty. Page 19 lists no reliable encryption flag. Neither audio energy nor missing status establishes permission or proves that speech is clear. If eligibility is uncertain, keep hardware off.

The optional indicators below are secondary guards, subject to firmware verification.

- Affirmative or unfamiliar `Encrypted`, `Encryption`, `Enc` or `Scrambled` attributes and ENC, encrypted, scrambled, AES or DES words in selected status fields trigger exclusion. The most restrictive indication wins.
- On recognition, discard the undecided interval and pre-roll, close any previously decided clip and clear recent live audio. The decoder drops held packets at both exclusion boundaries while preserving replay order. During exclusion it substitutes PCMU silence, and the segmenter independently returns silence without opening a recording. No excluded clip exists for a downstream job.
- Exclusion survives missed status and receiver reconnects within the process. To reopen automatically requires a parsed snapshot with recognized mute and explicit `Encrypted`, `Encryption` or `Enc` set to off, false, 0, no or clear on the root or direct `Property` element. A normal unmute alone cannot release the block. If firmware cannot provide this, stop and independently reverify the clear-only setup before any manual restart. This in-memory latch does not persist across process restarts.
- Each new RTP session inherits the exclusion before processing its first datagram. An offline regression recreated a retry with one reordered packet held until clearance. Without this initialization the decoder released all 160 excluded samples after clearance. The corrected test checks both live output and the writer queue and finds only the subsequent 160 permitted samples.
- A late indicator cannot recall audio already heard, already decided or previously written. The unauthenticated LAN cannot prove a packet's provenance, and unseen, very late or reordered indications and unsupported fields can evade detection. Conversely, discarding an ambiguous interval can lose otherwise eligible samples. Use an isolated LAN.

## How a decision is made

1. The RTP decoder returns ordered signed 16-bit samples, with bounded zero padding for lost packets. The segmenter tracks sample count at 8 kHz separately from UTC. It anchors this clock to monotonic arrival and re-anchors after a discrepancy over 250 ms. The first frame's UTC label is corrected for the sample offset and pre-roll. Wall-clock jumps do not control splits.
2. Live audio bypasses the decision wait. For recording, hold at most 750 ms of PCM, corresponding to one poll interval plus one status timeout. The queue is capped at 12,000 bytes and 128 blocks, whichever comes first. Blocks cover at most 20 ms. Older audio leaves the queue as unidentified audio when reports are missing. After 1.5 seconds the scanner status itself is stale. Stream shutdown drains pending permitted audio and clears pre-roll.
3. Compare the reports surrounding each interval. A delayed unmute on the same channel supports the onset under that channel. Sound entirely between muted reports gets a separate unknown identity. Different channels on either side of a polling interval cannot locate the switch. Isolate the ambiguous audio as `uncertain_channel` without system, group, frequency or unit. A block released by RTP reordering whose sample clock precedes the new report by more than 2 ms is also uncertain. The idealized case of a single block bracketed by sample-aligned snapshots at most 20 ms apart supports the opening snapshot. The physical polling schedule is slower.
4. Detect energy using PCM16 root mean square over each block, at least 64 with an active report and 96 without that support. This rejects digital silence, loss padding and faint noise as triggers. It cannot identify speech. Loud noise or tones can open a clip. Very soft speech can be missed. Quiet samples may occur within the user pre-roll or tail. Default pre-roll adds up to 240 ms of context, independently of the decision queue. It cannot transfer an earlier known channel's buffered context across a change.
5. Trunked identity uses system and talkgroup. A voice hop flags the opening frequency as changed and keeps the call together. Conventional identity uses system, department, channel name, integer frequency and modulation. Missing identifiers can leave only partial fields and `incomplete_identity`. Unknown outage audio carries `stale_status`. A packet gap can mark `packet_gap`. No lost samples can be reconstructed.
6. Keep short pauses together within the end delay, normally 650 ms. After confirmed mute, different explicit active units split the replies. Missing or conflicting units without that evidence clear the stored unit and set `unit_uncertain`. A muted report cannot assign the speaker. If sound below the recording threshold precedes a report that names a different unit, that unit's recording starts at the first such sound. Between two muted reports nothing shows who spoke. Sound at 64 or more there stays in the open recording, marked `unit_uncertain`, which hides its unit. A channel change, disconnect, shutdown or 90-second limit ends the current clip.
7. Capture means an open segment or meaningful audio awaiting decision. Silent packets alone do not count. Uncertainty can remain visible for one second after an ambiguous boundary. Saving and successful persistence are separate writer states.

The end delay can close a recording between reports only when everything since the last report is exact digital silence. Fainter sound than the recording threshold is still sound. It may belong to the next channel or come just before an exclusion, so it waits for the next report, normally within 250 ms, or for the 750 ms window. An exclusion discards it. A different channel leaves it unidentified.

### Stopping and reconnecting

An orderly stop, control disconnect or media error releases permitted packets already accepted by the RTP reorder buffer before closing the recording. This uses the same ordering, duplicate rejection, bounded gap padding and packet flags as a normal timeout. The receiver sends these final samples only to the recording path. It then flushes the segment and clears live audio. On shutdown the writer stays open until the receiver has finished. A ready status exclusion takes priority even if control disconnects at the same time. Excluded packets stay discarded. Each retry gets a fresh decoder and inherits the exclusion latch.

At disconnect, shutdown or status expiry, the last report alone cannot establish the identity of subsequent sound. Keep any corroborated prefix. Store the remaining sound with blank identity fields and the flags `uncertain_channel` and `unconfirmed_tail`. Digital silence can finish an open recording without starting a new clip. The last active report can still support the quieter energy threshold. A stable channel can therefore produce a separate unidentified ending. Audio already classified as stale stays unidentified. If the decision window overflows, the last active squelch can still support quiet recording until expiry. The 51-block regression saves all 2,080 corroborated and 6,080 unidentified samples. No amplitude comparison assigns a channel.

For existing archives, an identity marked uncertain or incomplete is masked on read before search, grouping, processing or presentation. Unit-only uncertainty masks just the unit. This preserves the original SQLite evidence. Earlier labels with no uncertainty marker cannot be repaired automatically.

The synthetic 250 ms polling case resolves the 13 blocks received before the second report to TG 121. The next 10 blocks, including all 960 samples after the unseen change at 340 ms, are unidentified. Decisions use received blocks, with up to 20 ms granularity. No waveform comparison determines identity. An unseen switch away and back between agreeing reports, scanner-side delay, or an unread datagram at disconnect can still defeat correlation or cause loss. Verify timing and thresholds against authorized hardware before relying on them.

### Memory, delay and crash window

The open PCM segment holds at most 1,440,000 bytes. User pre-roll adds 3,840 bytes at the default and up to 16,000 bytes through deployment settings. The decision queue adds up to 12,000 bytes plus Python object overhead. These bounds exclude the transient clip copy, live ring, socket buffers, RTP reorder buffer and writer. In a saturated process with 12 queued 90-second clips plus one in the writer and one open, as much as 21 minutes of unconfirmed audio, plus undecided audio and pre-roll, may be at risk until made durable. Interrupted WAV recovery cannot restore RAM after abrupt power loss. A full queue also drops clips and reports the loss.

While frames flow, a fresh status normally resolves samples on the next poll, about 250 ms. Missing reports can add up to the 750 ms window before classification, alongside the configured end delay and block rounding. An idle transport with neither reports nor PCM may require the receiver timeout before flush. Disk queue and write time are additional. A virtual-clock measurement with 200 ms of signal followed by silence handed the clip to the writer at 860 ms with 250 ms and 500 ms status spacing, and at 960 ms with no reports. The observed peak held PCM in the no-status run was 11,840 bytes. These are offline timings, not NAS performance predictions.

## Reproducible exercise

`radio/demo.py` interleaves original tones and fabricated XML on independent 20 ms RTP and 250 ms GSI deadlines. No event fires solely because the simulated squelch changed. Each 120-second cycle starts near RTP sequence and timestamp wrap. Ten initial sample calls use a virtual clock. The live cycle withholds status during Transit Control. No recorded speech or external source is required.

Run the following from the project root.

```sh
.venv/bin/python -m unittest tests.test_receiver_shutdown tests.test_poll_timing tests.test_segment tests.test_hardware tests.test_integration tests.test_state -v
```

The independent fixture in `tests/test_poll_timing.py` uses synthetic PCMU, real RTP decoding, status XML, segmentation, the archive writer, SQLite and WAV read-back. The before run of the first eight checks failed seven test methods, including six subcases of the brief reply. These results combine the earlier external diagnostic and the current shutdown regressions.

| Case | Saved marker durations and identity |
| --- | --- |
| Late same group | 200 ms on TG 121 |
| Entirely between muted reports | 160 ms unknown, 1,280 samples |
| Late change to TG 222 | 100 ms unknown and 100 ms on TG 222 |
| Active switch | 160 ms of A plus 100 ms of B isolated together as unknown, final 100 ms of B on TG 222 |
| Confirmed mute, different units | Separate 200 ms clips on TG 121, units 101 and 202 |
| Excluded throughout | Live silence and no WAV |
| Loss before stop at 65 or 101 ms | 320 received voice samples once at either stop, zero during exclusion |
| Disconnect at 460 ms after matching polls at 0 and 250 ms | 2,080 samples on TG 121, then 1,600 unidentified samples, at both zero and default pre-roll |

The tests also compare full nonzero sample sequences using other markers and varying harmonic signals, exercise dropped polls, reordering across a status boundary, loss, unknown labels, conventional switches, UTC jumps, disconnection and exclusions. The original four-channel test remains as a check of the ideal aligned case. Old synthetic speech inputs at amplitudes 17 and 34 were raised above the new floor, while pre-roll tests deliberately retain quiet noise. The exclusion test now requires explicit clearance and verifies that absent indicators and reconnects do not resume capture. The demo tones and these timing tests make no claim about speech recognition accuracy.

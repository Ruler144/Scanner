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
- Page 19 lists no reliable encryption flag. As a precaution, on a recognized optional indicator, stop the clear clip, drop pre-roll, send silence for live and suppress recording. The blocked state survives missed reports until a valid snapshot with recognized mute and no detected encryption arrives. Recognized indicators include affirmative or unfamiliar `Encrypted`, `Encryption`, `Enc` or `Scrambled` attributes and ENC, encrypted, scrambled, AES or DES words on selected status fields. This is a secondary guard only. **Use a receiver already restricted to authorized, clear traffic.** Late status, unsupported metadata, stale audio retention and unauthenticated LAN packets prevent any software guarantee here. Do not enable capture if that prerequisite is uncertain.

## Boundaries

- A trunked call is keyed by system and talkgroup. Keep the opening frequency and flag a change, even when the call continues on another voice channel. A missing talkgroup degrades to comparison of the available fields, with an incomplete identity flag. Conventional identity uses system, department, name, frequency and modulation. Indistinguishable unidentified channels cannot reliably be separated.
- A fresh snapshot supplies all current labels. If an active call's unit disappears, appears partway through or changes, clear its stored unit and flag the ambiguity. A quiet tail has no authority to replace the previous transmission's unit.
- Buffer up to the configured pre-roll while quiet. Clear that buffer when the known channel changes. Leave a clip open during short mute intervals. A different channel, end delay, disconnect or shutdown closes it. A muted tail can include silence. At 90 seconds split and flag the segment to bound memory. An abrupt process failure can lose uncommitted audio still in memory.
- After 1.5 seconds without a fresh report, close the identified clip and capture available non-silent audio under an empty identity with `stale_status`. Digital zero counts as silence during an outage. Background noise may keep producing clips and consume storage. A fresh report starts a new identity. Transport discontinuities set `packet_gap`. Stale boundaries can set `status_gap`. A missing packet cannot be reconstructed.

## Reproducible exercise

`radio/demo.py` generates original tones and fabricated XML. Each 120-second cycle starts near RTP sequence and timestamp wrap, includes brief pauses and sends 20 ms PCMU frames through the same RTP decoder and segmenter as hardware. The initial ten sample calls run with a virtual clock. The live cycle also withholds status during Transit Control to exercise uncertain recording. No network packets, stored speech or external samples are used.

Run `.venv/bin/python -m unittest tests.test_segment -v`. The four-call fixture reads all four saved WAVs back and checks frame counts, nonzero samples, sample format, exact systems, frequencies, names and talkgroups. It includes a one-frame reply, a short pause and immediate channel changes. Other cases cover missing IDs, stale and malformed status, unsafe XML, encryption, pre-roll, clock boundaries and long calls. Compare actual metadata with the scanner display before trusting any hardware labels.

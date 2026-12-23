# Relay architecture and design decisions

## Repair decisions

- Resolve packet order before closing the segment and the writer. Teardown data goes to the archive only. A later status is needed to corroborate a final interval. Keep the unresolved audio unidentified even if the last label looked stable. Project uncertain historical labels consistently before searches and grouping. Never rewrite recorded data to infer a past switch.
- The single trusted Jobs service serializes edits and admissions. Each new transcription receives a new identity. Backfill uses bounded, short-lived approvals over the reviewed list and commits per source so slow ranges do not monopolize the queue. The separate receiver never waits on approval or model decisions.
- A durable authorization token in Jobs controls what Daily may process. Changing it invalidates older work even if cleanup in the second database is interrupted. A separate request token protects each generation of a day. Reuse a completed batch only with matching scope, engine, weights and source evidence. Keep pending membership stable across worker polls and coalesce new arrivals for another pass.
- Filter whole spans before ranking, then verify evidence again on display. Show work completed, omissions, abstentions and visible excerpts independently. Compute monitoring coverage from disjoint elapsed intervals even when several processes observed the same clock times. See [the review evidence](repairs.md).

## Constraints and decisions

- The original recorder uses Python 3.12 with an original [G.711 and PCM implementation](codec.md), FastAPI, SQLite, defusedxml and Argon2id. No third-party scanner software. Use one process, one receiver and one archive writer. Multiple ASGI workers would contend for the radio. Later receivers may implement the same input contract. SDR, extra receivers, controls and alerts remain deferred. The revised design adds independently removable offline inference.
- Neither UDP nor RTSP authenticates the radio. Restrict addresses, commands, sizes and timeouts and require LAN isolation. The reference PDFs were initially unavailable. Later uploads allowed reconciliation against the [protocol tables](protocol.md). Treat undocumented wire details as hypotheses for synthetic tests. No hardware connection during development. Hardware must fail visibly. Never fall back to simulation.
- Authorized clear traffic is an operator prerequisite. The receiver cannot prove authorization or encryption from PCM. Exclude indicated encrypted audio. Preserving unknown-status audio per request carries residual risk if status is delayed or absent. Use only with a scanner already limited to permitted traffic. Never change scanner programming.
- Local credential-free trial and authenticated private service need separate boundaries. Use a dedicated loopback-only demo launcher with an explicit same-origin session start, synthetic data only. All container and hardware use requires local owner setup and an exact HTTPS origin behind a trusted TLS terminator. Reject requests before setup. Keep demo and hardware data separate. Reject hostile hosts, mutations without origin and token, and non-local radio targets. The browser never sends radio commands.
- Keep web, receiver and disk work independent. A bounded shared PCM ring and authenticated cursor reads give live listeners no backpressure over capture. A bounded write queue and capped segments limit memory. Signal overload and disk errors. No automatic deletion. Interrupted writes must reconcile on restart. Local disk is trusted and must be dedicated. Avoid network filesystems and shared writable paths.
- Restrict outbound networking separately from inbound publishing. Compose port mapping alone cannot constrain LAN traffic or prove isolation. Document and test app-level restrictions, require operator firewall verification and a dedicated bridge before enabling hardware. Preserve other services. No deployment, access changes or publishing.
- iOS requires a user gesture and may suspend playback. Server capture must not use browser lifecycle. Time filters must be unambiguous through repeated local hours. Store UTC and show Chicago offsets.

## Review of the revised requirements

The new work starts at the clean reviewed revision ed4d76e. The [revision evidence](revision.md) records reproduction and acceptance checks. Four design conflicts shaped the implementation.

1. A status poll cannot identify the sample at which a channel changes. A separate bounded decision interval preserves ambiguous audio in an explicitly unidentified clip. Energy gating and timing can still miss weak speech or an unreported switch. The live ring stays immediate. Authorization remains an independent clear-only prerequisite. A recognized exclusion clears undecided material and remains latched across reconnects. See [segmentation](segmentation.md).
2. Browsing needs a stable list while the writer appends calls. Binary UTC/ID cursors and a committed-row ceiling avoid offsets and prevent list movement. History carries exact missing values through a shared grouping definition. Immutable audio and the original archive remain authoritative. See [storage](storage.md).
3. Model faults must never block ingest. Neither a browser nor a worker is part of the capture path. The trusted app reconciles finalized files from SQLite in small batches. The optional worker receives one handoff and runs one native child at a time. No AI packages or network endpoint are needed by the recorder. The credential-free trial always excludes the worker.
4. Free-form text and plausible hallucinations are unsafe sources of radio facts. The selector can choose an existing span. The app rechecks eligibility and renders limited quotations from current source revisions. Coverage, dates, counts and links remain independent of inference. No text is accepted as scanner metadata. See [Daily](daily.md), [job safeguards](jobs.md) and [threat model](security.md).

## Reliability decisions after the first review

- A WAV read has three outcomes. Verified content can support private text. A confirmed deletion, revoked eligibility or a changed content digest invalidates affected results. An uncertain read withholds the text, preserves corrections and retries. The existing archive directory descriptor distinguishes an unlink from a lost mount.
- A jobs commit and a Daily update use separate SQLite files. To survive process loss, the jobs transaction also records the date and whether the report must be removed. The trusted scheduler acknowledges it only after Daily commits. Replay is bounded and safe to repeat. A pending notification prevents a report from appearing current. See [recovery semantics](jobs.md).
- An [offline backup](backups.md) copies a stopped, validated root into a fresh protected directory. A separate digest binds all file names and bytes. Restore checks the new copy before making it usable. The password-free trial rejects a service root and incomplete copies.
- Docker's requested quotas can differ from the kernel's effective controls. Both the launcher and the service entry points require a matching [private cgroup v2](container-tests.md) before optional inference or hardware access. The recorder-only simulator remains usable for checks on unsupported hosts.

## Flow and trust boundaries

```text
fabricated XML + RTP   OR   one fixed, untrusted SDS200 on an isolated LAN
         |                    RTSP TCP 554, GSI UDP 50536, RTP return UDP 41000
         +-------------------+
              parse, decode and enforce recognized exclusions
                   |                 |                 |
            shared live ring    decision buffer     event queue
                   |                 |                 |
                   |            bounded writer     health.sqlite3
                   |                 |                 |
                   |            mode archive           |
                   |           WAV + SQLite            |
                   |                 |                 |
                   +---- authenticated app + Daily ----+
                                |             |
                         web loopback     optional trusted scheduler
                                |          jobs.sqlite3 -> report_changes -> daily.sqlite3
                    Serve HTTPS to owner     |                ^
                     or local trial       inbox RO         results RW
                                             |                |
                                        networkless CPU worker
                                          verified models RO
```

The diagram shows process boundaries. Each deployed mode gets its own owner hash, database tree and two optional handoff directories. The worker cannot see the authentication or archive tree. All scheduling and search decisions stay in the trusted service. The queue, health and daily files are separate versioned sidecars. Daily can fall back to a full archive scan if a sidecar breaks. Shutdown stops optional tasks and drains the recorder. A hard process loss can still discard RAM buffers.

## Refinements after testing

1. The two uploaded network PDFs matched byte-for-byte. The three distinct Uniden documents established single-port SETUP, GET_PARAMETER keepalive, Footer sequencing and mute spelling. See [segmentation](segmentation.md) for the remaining unit ID and authorization limits. GSI polling avoids leaving a push subscription behind.
2. An internal-only network on the development engine discarded the loopback publication. The tested Compose demo uses its own normal bridge plus an additional process-level libseccomp filter, keeping the host bind on 127.0.0.1. Independent firewall requirements still apply. See the [security review](security.md).
3. The client schedules short signed PCM blocks with Web Audio. Three seconds of shared samples suffice for the level display. Clients more than a second behind jump to the newest 300 ms. This bounds memory at the expense of live continuity on poor links. WAV byte ranges provide authenticated archived playback. Desktop and narrow-screen controls reserve their own space outside the scrolling view.

## Work checklist

- [x] Review requirements, limitations and boundaries before implementation.
- [x] Lock dependencies and pin container. Implement receiver, simulator, archive and tests.
- [x] Integrate authentication, playback, console and deployment safeguards.
- [x] Exercise offline flows and failure modes, review both viewport sizes.
- [x] Record results, risks, installation and separate hardware gates.

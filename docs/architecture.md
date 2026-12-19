# Relay architecture and design decisions

## Constraints and decisions

- The original recorder uses Python 3.12 (includes the audioop G.711 codec, removed in 3.13, plan a codec transition before upgrading), FastAPI, SQLite, defusedxml and Argon2id. No third-party scanner software. Use one process, one receiver and one archive writer. Multiple ASGI workers would contend for the radio. Later receivers may implement the same input contract. SDR, extra receivers, controls and alerts remain deferred. The revised design adds independently removable offline inference.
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
                                |          jobs.sqlite3, daily.sqlite3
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

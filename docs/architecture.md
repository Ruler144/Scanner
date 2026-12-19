# Pre-implementation review and plan

## Constraints and decisions

- The starting checkout is empty. Build original code using Python 3.12 (includes the audioop G.711 codec, removed in 3.13, plan a codec transition before upgrading), FastAPI, SQLite, defusedxml and Argon2id. No third-party scanner software. Use one process, one receiver and one archive writer. Multiple ASGI workers would contend for the radio. Later receivers may implement the same input contract. Defer SDR, transcription and alerts pending RF, licensing, CPU and USB review.
- Neither UDP nor RTSP authenticates the radio. Restrict addresses, commands, sizes and timeouts and require LAN isolation. The reference PDFs were initially unavailable. Later uploads allowed reconciliation against the [protocol tables](protocol.md). Treat undocumented wire details as hypotheses for synthetic tests. No hardware connection during development. Hardware must fail visibly. Never fall back to simulation.
- Authorized clear traffic is an operator prerequisite. The receiver cannot prove authorization or encryption from PCM. Exclude indicated encrypted audio. Preserving unknown-status audio per request carries residual risk if status is delayed or absent. Use only with a scanner already limited to permitted traffic. Never change scanner programming.
- Local credential-free trial and authenticated private service need separate boundaries. Use a dedicated loopback-only demo launcher with an explicit same-origin session start, synthetic data only. All container and hardware use requires local owner setup and an exact HTTPS origin behind a trusted TLS terminator. Reject requests before setup. Keep demo and hardware data separate. Reject hostile hosts, mutations without origin and token, and non-local radio targets. The browser never sends radio commands.
- Keep web, receiver and disk work independent. A bounded shared PCM ring and authenticated cursor reads give live listeners no backpressure over capture. A bounded write queue and capped segments limit memory. Signal overload and disk errors. No automatic deletion. Interrupted writes must reconcile on restart. Local disk is trusted and must be dedicated. Avoid network filesystems and shared writable paths.
- Restrict outbound networking separately from inbound publishing. Compose port mapping alone cannot constrain LAN traffic or prove isolation. Document and test app-level restrictions, require operator firewall verification and a dedicated bridge before enabling hardware. Preserve other services. No deployment, access changes or publishing.
- iOS requires a user gesture and may suspend playback. Server capture must not use browser lifecycle. Time filters must be unambiguous through repeated local hours. Store UTC and show Chicago offsets.

## Flow and trust boundaries

```
fabricated XML + RTP    OR    fixed SDS200 (untrusted LAN)
        |                         RTSP TCP 554, UDP status 50536 + fixed RTP return
        +------------------------+
              bounded parsing, PCMU decode, monotonic correlation
                  |                              |
           shared live ring             segmenter -> bounded queue
                  |                              |
                  |                         private WAV + SQLite
                  +------ authenticated ASGI service -----+
                                    |
                         host loopback publication
                                    |
                 owner-only Tailscale Serve HTTPS -> browser
                  (local demo uses direct loopback instead)
```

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

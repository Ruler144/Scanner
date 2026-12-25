# NAS readiness review

Reviewed 2026-12-22 (Chicago) for a UGREEN DXP4800 Plus, starting from `a43e135`. The [earlier review](review.md) covers the previous six fixes.

## Changes

| Change | Why | Test |
|---|---|---|
| `radio/hardware.py` waits up to half a second for the scanner's answer to TEARDOWN before closing | The scanner allows one audio session. Closing while a reply is on its way resets the connection, which can hide the release from the scanner and block the next session. Found by reading the code. Other SDS200 software reports that a leaked session needs a power cycle. Not observed on a real scanner. | `test_hardware.py`: `test_close_waits_for_teardown_answer` |
| New `tools/nas.py` checks the NAS, creates private folders and settings, builds, sets the owner passphrase and starts one mode | The manual guide needed dozens of commands and a hand-written firewall. | `test_nas.py`, `tools/check_nas.py` |
| `tools/nas.py` installs the firewall rules the guide asked an administrator to write, then proves one of them before each start | Without them, compromised recorder code could reach the NAS and home network, and any LAN device could send fake audio. | `test_nas.py`: `FirewallTests`, `tools/check_nas.py` |
| `tools/deploy.py` shares its Compose launcher with the new tool. Behavior is unchanged. | One reviewed way to start containers. | `test_deployment.py` |
| New `tools/sim_scanner.py`, `tools/check_nas.py` and a `containers` job in GitHub Actions | Containers, enforced limits, Docker port mapping and the firewall were previously untested. | [Automated checks](ci.md) |

The firewall tool only rewrites its own chains, `RELAY-FORWARD` and `RELAY-INPUT`, and inserts jumps for Relay's two bridges. Traffic of other containers never enters them. A changed scanner address withdraws both hardware confirmations.

## Verified with simulated traffic

- All unit and integration tests, the pipeline check and all three browser check programs.
- Both images build from pinned sources. The real speech program ran in its container with whisper.cpp's tiny test file, which contains no usable model.
- Installing, updating, signing in, recording and playback through `tools/nas.py`.
- Hardware mode recording from a simulated scanner that follows Uniden's published RTSP and UDP examples, through Docker's port mapping and the firewall.
- PyPI listed no known vulnerabilities for the locked recorder packages.

## Checked against published specifications

- UGREEN lists the DXP4800 Plus with an Intel 8505, which matches the x86-64 images. UGOS Pro 1.19.1 was reported to include Docker Engine 29.6.2, above the required 28.
- Uniden's RTSP example matches the addresses, track, transport and session handling in the adapter.
- Uniden's GSI table lists `P25Status` values without any encrypted state. The encryption filter may therefore never trigger. Avoiding encrypted channels on the scanner is the real protection.

## Still needs your NAS and scanner

- Whether UGOS uses cgroup v2, includes `python3` and keeps Docker's usual firewall chain. `tools/nas.py check` answers all three without changing anything.
- Tailscale Serve and who can reach port 8443.
- The physical SDS200, its timing, and whether it sends audio while quiet.
- Real speech models and their accuracy, and load beside Jellyfin.
- Firewall rules are not restored by a restart. Run the start command again.

## Installing without SSH, 2026-12-24

| Change | Why | Test |
|---|---|---|
| New `nas/relay-demo.yaml` and `nas/relay-scanner.yaml`, with a [guide](ugreen-docker-app.md) | The Docker app can deploy a pasted project but cannot prepare folders or firewall rules. | `test_docker_app.py`, `tools/check_docker_app.py` |
| A `gate` container owns the scanner network and its firewall. The recorder joins that network without permission to change it. | Replaces the host rules and returns after a restart. | `tools/check_docker_app.py` |
| `radio/egress.py` tests the gate before the scanner is contacted. `RADIO_FIREWALL_CONFIRMED=gate` selects this test. | A setting alone cannot show that the rules exist. | `StartupGuards` |
| `RADIO_WAIT_FOR_OWNER=1` makes the recorder wait, with no open port, until setup has run in its container | The passphrase never appears in the pasted file. Without this setting, a missing owner still stops startup. | `StartupGuards`, `tools/check_docker_app.py` |
| The image contains an empty private `/data` | New Docker volumes copy its owner and permissions. | `tools/check_docker_app.py` |
| The `publish` job in GitHub Actions | A build on the NAS would need Git and Docker's build plugin, which UGOS may lack. | Runs only on `main` |

**Checked by hand, 2026-12-24.** With a stand-in Tailscale server, the login link appeared in the log, the device joined and stayed joined after a restart, and a second device reached Relay by name through it. Relay refused that request because it was not HTTPS, as intended. All three containers of a shared-network project returned after three restarts of the Docker service.

**Not tested.** The UGREEN Docker app itself, including its terminal and how it shows logs. A real Tailscale certificate and sign-in over HTTPS. A full NAS restart. The real scanner.

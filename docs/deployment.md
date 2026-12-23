# Running on UGOS Pro after the offline trial

**For a UGREEN DXP4800 Plus, start with the [short guide](ugreen.md).** Its tool performs the checks, folders, settings, firewall rules and firewall test of sections 1 to 5 below. This page is the detailed reference and the manual alternative.

These are **future operator steps**. No access policy or firewall here has been tested on your NAS. Start with the local demo in the [README](../README.md). Leave the radio disconnected until the [hardware checks](hardware-checklist.md) and the gates below are ready. If any check fails, keep using the local demo.

## 1. Check the host and reserve resources

Use a private administrator terminal on the NAS. In App Center, verify that UGOS Pro's Docker app is installed. Use Compose v2 and host Python 3.10 or newer in a terminal so setup can prompt for the owner passphrase. The deployment helper uses the standard library and the local Unix Docker socket. Run in the reviewed project folder with a trusted administrator account. On a host without Python, arrange a supported installation first. Never bypass root checks. Use only the Compose service for deployment. Only Compose should set `RADIO_CONTAINER=1`. Never run `python -m radio serve` directly on a NAS host with this flag. Its web server binds all interfaces inside the container and depends on the loopback-only port mapping. A command beginning with `docker` can effectively control the NAS. Use an existing authorized admin account, avoid granting Docker access to the app user, and review the files before building.

```sh
python3 --version
docker context show
docker version --format '{{.Server.Version}}'
docker info --format '{{.CgroupDriver}} {{.CgroupVersion}}'
docker compose version
docker compose ls
docker image ls sds-private
ip link show
docker ps --format '{{.Names}} {{.Ports}}'
docker network ls
ss -lntu
getent passwd 18765
getent group 18765
```

- Confirm Docker points at this NAS. Use a supported, patched Engine **28 or newer**. Earlier versions could expose localhost-published ports to peers on the same layer-2 network. Upgrade with the NAS vendor before proceeding on an older engine. Run the LAN denial test even on newer engines.
- Check the cgroup driver. Our [isolated development engine](container-tests.md) reported `none` and accepted requested limits while exposing only the parent environment’s limits. This blocks hardware and optional processing. The launcher tests the required containers with unpublished one-shot checks before starting services. Each service checks again at every startup. The recorder-only demo remains available. A driver such as systemd or cgroupfs still needs independent enforcement checks below. Use a host with working limits before running a model or any hardware trial.
- Check the project name `sds-private`, bridges `br-sds-radio` and `br-sds-demo`, image tag `sds-private:1-local`, TCP port 18765, UDP port 41000, and Tailscale HTTPS port 8443 are unused. Also check UGOS and Tailscale service settings, since listeners can be implemented without a socket visible in `ss`. Leave existing ports, mounts and networks untouched. A collision with the project or image name is a stop condition. Port numbers can be changed consistently in the examples.
- Reserve numeric UID and GID 18765 exclusively for this recorder. No output from both `getent` checks normally indicates unallocated IDs. Also check UGOS users, groups, directory services and existing container owners. If tools are missing or an ID belongs to someone else, resolve the reservation first. The fixed container account needs no login or media access.
- Choose a new **local** volume directory outside media, web, indexer and SMB shares. Use encrypted storage with restricted snapshots and backups. Do not point SQLite at NFS or SMB. Verify free space and quotas on that volume. Allow roughly 55 MiB per hour of continuous 8 kHz mono PCM plus filesystem, index and backup overhead. The default 2 GiB holds at most 37.3 hours of PCM before overhead. Seventy-two continuous hours require 3.86 GiB of PCM alone. Budget for the database, WAV headers, snapshots and any AI storage on top. The 30-day preview guarantees no retention period.

## 2. Prepare one private project

Copy the reviewed source into a new private project folder, for example `/volume1/private/sds-project`. Keep data and backups outside that folder. Paths vary by NAS. Replace the example parent with an existing, administrator-controlled directory on the intended volume. The build requires Linux x86-64 with BuildKit enabled. See [dependencies and reproducible builds](dependencies.md). Check for inherited ACLs and symlinks. The following is **only for a new data directory** on standard rootful Docker without user namespace remapping.

```sh
cd /volume1/private/sds-project
umask 077
sudo mkdir -m 700 /volume1/private/relay-demo &&
  sudo chown 18765:18765 /volume1/private/relay-demo
sudo mkdir -m 700 /volume1/private/relay-production &&
  sudo chown 18765:18765 /volume1/private/relay-production
sudo ls -ldn /volume1/private/relay-demo /volume1/private/relay-production
df -h /volume1/private
test ! -e .env.demo && cp .env.demo.example .env.demo
test ! -e .env.hardware && cp .env.hardware.example .env.hardware
```

Expect owner and group 18765 with mode 700. On a remapped or rootless engine, have the administrator determine the mapped host IDs first and verify the effective container user can write. Never loosen permissions recursively. Both directories must exist, starting empty. Only the selected one is mounted. Each has its own owner hash, mode marker, settings, archive and backups. The credential-free local trial is separate from either container and should never be exposed through a proxy. **An old combined data directory cannot be used directly.** See [copying a legacy archive](#copying-a-legacy-archive).

Use a local text editor to set `DEMO_DATA_DIR` in `.env.demo` and `HARDWARE_DATA_DIR` in `.env.hardware`. Keep hardware IPs blank and both confirmations at `no`. For each mode, set `RADIO_PORT=18765` and the exact `RADIO_ORIGIN`, for example `https://your-nas.your-tailnet.ts.net:8443`. Use the lowercase MagicDNS name for this NAS with no trailing slash or path. Tune budget and reserve in MiB with room for UGOS and Jellyfin. Only unbookmarked old clips appear in the retention preview. Automatic deletion is off. Playback can continue during a storage limit. New calls skipped during a limit cannot be recovered.

Always launch with `tools/deploy.py`. It reads both mode configurations, uses separate required paths, checks canonical names and directory permissions, and rejects overlaps and symlinks before launching a container. Use one literal setting per line without quotes, spaces or shell expressions. Do not put passwords or tokens in these files. The app checks private ownership and a mode-specific `.relay-mode` marker before service. Never edit markers to reuse a directory. Protect parent directories against other writers and nested mounts. No preflight can defend against a malicious host administrator. Avoid bind aliases, sharing a parent as a mount, or changing mount paths while Relay is running. Use exactly one base file, selected by the helper. Raw Compose commands below are limited to inspection and explicitly inert diagnostics.

### Configure the owner boundary first

Use the existing Tailscale service. Run these checks in the environment where that daemon runs.

```sh
tailscale version
tailscale status
tailscale ip -4
tailscale ip -6
tailscale serve status
tailscale funnel status
tailscale serve --help
```

Check that MagicDNS and HTTPS certificates are available. Certificate transparency can disclose your machine and tailnet DNS names publicly. Use a non-sensitive name and understand this before enabling HTTPS. Serve is tailnet-only. Do not enable Funnel, router forwarding, UPnP or NAT-PMP. Confirm nothing else proxies to these ports. A separate HTTPS port is necessary when Friends use the same NAS for media. Every HTTP path on a permitted port has the same network access policy. Cookies are shared across ports on a hostname. Only proceed if **all** HTTPS services on this name and privileged local processes are trusted, and clients cannot reach an alternative proxy to the recorder.

Save a private copy of your current tailnet policy. In the Tailscale access control editor, merge the following **example entries** into existing sections, substituting the actual owner, NAS Tailscale addresses and a real Friends test identity. Never replace a whole working policy with this fragment.

```json
{
  "hosts": {
    "radio4": "100.90.80.70",
    "radio6": "fd7a:115c:a1e0::1234"
  },
  "grants": [
    {"src": ["owner@example.com"], "dst": ["radio4", "radio6"], "ip": ["tcp:8443"]}
  ],
  "tests": [
    {"src": "owner@example.com", "accept": ["radio4:8443", "radio6:8443"]},
    {"src": "friend@example.com", "accept": ["radio4:8899", "radio4:5055"], "deny": ["radio4:8443", "radio6:8443", "radio4:18765", "radio6:18765"]}
  ]
}
```

The tests assert the effective policy. A `deny` test does **not** create a block. Grants and legacy ACLs are additive. Inspect all rules including default allow-all, wildcards, CIDRs, groups, shared devices, tags, subnet routes and autogroups such as members and self. Check both IP families, NAS LAN addresses, direct service ports and SSH access that could tunnel to localhost. Ensure only the owner's user-authenticated devices have the HTTPS permission. Restrict overlapping rules in consultation with the network owner. Review any owner-wide NAS rule separately. It may permit extra ports, so direct isolation still needs host firewall tests. Preserve Friends access to Jellyfin 8899 and Seerr 5055. Adjust the example positive tests to their actual existing media destinations and repeat over IPv6 where available. Validate changes in the editor and verify media access before continuing. If rules cannot be narrowed safely, stop. Recheck whenever device addresses or memberships change.

## 3. Build and test the protected simulated service

Use the default Compose file only. Verify the resolved configuration locally. In particular, inspect the bind path, exact image, non-root user, loopback web mapping, dedicated demo network and absence of a radio UDP publication. Do not share resolved configuration publicly.

**Before starting any container**, have the administrator apply the [firewall controls below](#have-the-firewall-administrator-enforce-these-rules-before-startup) to `br-sds-demo` with **no** scanner or outbound exceptions, only trusted loopback web requests and replies. The test Engine omitted port publication on an internal-only network. This release therefore uses a dedicated bridge and a libseccomp process filter. A process started separately in that network still needs host firewall controls. Check that UGOS supports the filter and inspect Seccomp and Seccomp_filters in the Python process's /proc status. Never work around a startup failure by switching to privileged mode.

```sh
python3 tools/deploy.py demo check
python3 tools/deploy.py demo build
python3 tools/deploy.py demo setup
# If migrating, copy the stopped demo archive now, before first startup.
python3 tools/deploy.py demo up
python3 tools/deploy.py demo ps
```

Check each command before continuing. Both Compose files use `pull_policy: never` so the application image must be built locally or loaded from a verified archive. Building requires access to the pinned base image and declared package sources. The running recorder needs neither. At setup, enter a long unique passphrase from a password manager (at least 15 characters, up to 512 UTF-8 bytes). Setup writes the owner hash inside the private mount as `/data/owner.hash`. Keep that file private even in backups. Run setup once per mode with different passphrases. Each selected mode maps only its own directory to `/data`. The helper validates the app root inside a one-shot container before launching. Setup refuses to overwrite an existing credential. If setup fails, stop and check volume ownership and the error. Do not add a default password.

For hardware repeat the inspection below with `FILE=compose.hardware.yaml` and `ENVFILE=.env.hardware`. Confirm the inactive directory and owner hash are absent from every mount.

```sh
FILE=compose.yaml
ENVFILE=.env.demo
CID=$(docker compose --env-file "$ENVFILE" -f "$FILE" ps -q radio)
docker inspect --format '{{.Config.User}} {{.HostConfig.ReadonlyRootfs}} {{.HostConfig.Privileged}} {{.HostConfig.CapDrop}} {{.HostConfig.SecurityOpt}}' "$CID"
docker inspect --format '{{json .Mounts}} {{json .HostConfig.Tmpfs}} {{json .NetworkSettings.Ports}}' "$CID"
docker inspect --format '{{.HostConfig.Memory}} {{.HostConfig.NanoCpus}} {{.HostConfig.PidsLimit}} {{json .HostConfig.LogConfig}}' "$CID"
docker inspect --format '{{json .NetworkSettings.Networks}}' "$CID"
docker exec "$CID" id
docker exec "$CID" sh -c 'grep -E "CapEff|NoNewPrivs" /proc/1/status && ls -ldn /data && test -w /data && ! test -w /'
docker port "$CID"
docker exec "$CID" sh -c 'cat /proc/self/cgroup && cd /sys/fs/cgroup && grep -H . cpu.max memory.max memory.swap.max pids.max'
```

Expect one CPU, 384 MiB, 80 processes or threads, an 8 MiB temporary mount and the local log driver with 3 files of 2 MiB each. Verify 18765:18765, read-only root, no privileged mode, all capabilities dropped (effective zero), no-new-privileges set to 1, bounded resources and logs, just the intended private data bind plus temporary storage, and one dedicated bridge. Run `docker network inspect` with the exact network name shown and confirm no other service shares it. The demo bridge must be dedicated to this service. The only web publication must be `127.0.0.1:18765`. A bind on `0.0.0.0`, LAN, tailnet or IPv6 wildcard is a failure. If loopback publishing fails on the installed Engine, stop and continue with the local demo. **Never widen the web bind.**

In a private cgroup v2 namespace, expect a one-core CPU quota (two equal numeric fields in cpu.max), 402653184 bytes in memory.max and 80 in pids.max. For the optional worker, check its own container ID and expect one core, 2147483648 bytes, zero in memory.swap.max and 80 tasks. Hardware and AI require the private v2 view. Missing files, cgroup v1, a shared host namespace or even tighter limits prevent startup. Have the administrator correct the host configuration and repeat the checks. Manual inspection cannot bypass the startup guard. A mismatch or unconstrained `max` on a required control is a failure. Stop the affected services and resolve it before proceeding. Docker inspect shows the requested configuration even when the kernel does not apply it.

Perform the [outbound canary test](#verify-outbound-filtering-independently) with the demo file now.

### Verify proxy placement before enabling Serve

From the NAS and again from the existing Tailscale daemon's own network namespace, request the local public page with the configured host and scheme. Substitute the correct name.

```sh
curl --noproxy '*' -sS --max-time 5 -o /dev/null -w '%{http_code}\n' \
  -H 'Host: your-nas.your-tailnet.ts.net:8443' -H 'X-Forwarded-Proto: https' \
  http://127.0.0.1:18765/
```

Expect the public login page. This diagnostic tests local reachability only. It does not verify encrypted transport. Never send credentials over HTTP. If Tailscale runs in an isolated container, its localhost normally refers to itself. Use an existing approved diagnostic in that namespace, or have the NAS administrator confirm the path. A successful request in the host shell alone cannot prove a containerized Tailscale service works. Stop if the daemon cannot reach host loopback as installed. Do not attach the recorder to another container, change Tailscale networking or expose the web service on the LAN.

### Enable only the dedicated HTTPS listener after policy validation

On a current Tailscale CLI whose help shows these options, use the existing daemon. Check the status before and after to confirm other services are unchanged.

```sh
tailscale serve --bg --https=8443 http://127.0.0.1:18765
tailscale serve status
tailscale funnel status
```

Verify HTTPS with a valid certificate and no redirects to HTTP. Serve must preserve the public Host including its non-default port and send `X-Forwarded-Proto: https`. If requests fail, check the exact origin, port, proxy headers and namespace. Do not disable header validation or weaken secure cookies. TLS terminates at the trusted proxy. Any trusted process with local socket access could supply those headers, so the password and local host security still matter.

| Where to test | Expected result |
|---|---|
| Owner's phone on cellular with Tailscale on | Exact HTTPS URL loads the login page. Sign in, start playback with a tap, find a saved demo clip, sign out. |
| Fresh private window as owner | Visiting `/api/status`, `/api/live` and a known download URL on this origin returns HTTP 401 without a valid login. No call names in page source. |
| Authorized tester using a Friends identity and a separate non-owner identity | HTTPS on 8443 denied before login, direct 18765 denied over IPv4 and IPv6. Verify existing Jellyfin and Seerr access still works for Friends. |
| Ordinary LAN device with Tailscale off, preferably on the same switch | Direct web access to NAS LAN addresses on 18765, 8443 and any routed container address on 8080 fails. Test both IP families where available. |
| Phone on cellular with Tailscale off | No public access. No Funnel route. |

For each direct denial use, for example, `curl --noproxy '*' -v --connect-timeout 4 http://NAS_LAN_IP:18765/` with the actual IP. An HTTP 400, login page or TLS handshake on a supposedly blocked endpoint proves reachability and fails the network test. A DNS failure alone proves nothing. Use known addresses and compare with a positive connection on the intended owner path. Test all gates on synthetic data first.

## 4. Plan the separate hardware network

This section is for a later, authorized hardware trial. First disable **only** the new dedicated Serve listener if enabled (`tailscale serve --https=8443 off`, after verifying syntax for your CLI), verify the other services still work, and stop the demo with `python3 tools/deploy.py demo down`. Never use a global Serve reset or Docker prune. The two Compose files are **alternatives**. Use one at a time with `-f`. Combining them can leave unintended bindings or network memberships.

Reserve fixed, different RFC 1918 IPv4 addresses for the NAS LAN interface and scanner. Check subnet masks and exclude network, broadcast, gateway, VPN, other container and unused addresses. The software rejects addresses ending in .0 and .255. Confirm the device identities locally with the owner. Use an isolated trusted scanner LAN or VLAN, with anti-spoofing and no guest access. A fixed IP alone cannot authenticate the source. Audio, status and control are unencrypted on this path.

Set `NAS_LAN_IP` and `SCANNER_IP` in `.env.hardware` to these addresses. Keep `RTP_PORT=41000`. If busy, stop and resolve the conflict. The launcher rejects changes to the reviewed host ports and rejects invalid or identical private addresses before requesting publication. Keep `RADIO_FIREWALL_CONFIRMED=no`. This prevents the recorder from opening a hardware session. Docker can still create a bridge and publish ports before the process refuses startup, so do not run `up` yet. Check the resolved mapping without starting the service.

```sh
python3 tools/deploy.py hardware check
```

The desired port map is TCP `127.0.0.1:18765 → container:8080` and UDP `NAS_LAN_IP:41000 → container:41000`. Uniden's RTSP method table shows one UDP client port in SETUP. Here that is `client_port=41000`. Keep adjacent ports closed. If firmware requires RTCP or a different port, stop and review the receiver implementation. Do not forward a range. UDP 50536 status uses an outgoing connected socket with stateful replies. Leave that port unpublished.

### Have the firewall administrator enforce these rules before startup

A Compose mapping only selects a destination. It cannot limit UDP senders. A Python guard constrains intended socket use but cannot contain compromised code. Protect this recorder's dedicated hardware bridge `br-sds-radio` (Compose network `sds-private_hardware`) and host port independently. On UGOS, verify the active Docker firewall backend with the NAS administrator. Record the existing rules and use persistent, narrowly scoped rules that apply **before** Docker's accepts. Avoid editing Docker-managed chains or changing global forwarding defaults. Hardware mode deliberately leaves automatic restart off. After a Docker or NAS restart, verify rules and addresses again and manually resume with section 5. Demo uses `unless-stopped`. Any rules keyed to dynamically assigned bridge or container addresses must be safely regenerated before each start.

| Path | Allow only | Default for this recorder |
|---|---|---|
| Host web | Trusted local loopback proxy to TCP 18765 and its replies | Deny direct LAN, other bridges, tailnet direct, IPv6 and direct routes to container TCP 8080. |
| Inbound audio | Actual scanner IPv4 on the scanner interface to the precise NAS LAN IPv4 and UDP 41000, translated to that container and port | Drop all other sources and interfaces before any broad established-state accept. The app also checks the source port negotiated over RTSP. |
| New outbound flows from the radio bridge | Configured scanner IPv4 on TCP 554 and UDP 50536 only | Drop all other new flows, including DNS, WAN, host, metadata services, other NAS ports, other bridges and IPv6. No new radio flows in demo. |
| Replies | Return traffic for permitted flows only | No general forwarding, discovery or multicast. No automatic helper opening additional ports. |

On Docker's iptables backend the forwarding policy commonly belongs in `DOCKER-USER`. Docker may already have translated the destination there. Match the post-DNAT bridge, address and port and verify the original host destination via conntrack where needed. On the nftables backend use an independent forward hook before Docker's accept path. Cover host INPUT/OUTPUT and any userland proxy too. Inspect both IP families and any direct routing. A LAN router alone cannot protect same-subnet devices. Host INPUT rules alone can miss forwarded Docker traffic. Scope outbound rules before masquerading, since upstream observers may see only the NAS address. Check Docker's embedded DNS forwarding from the host separately. Do not add a broad allowance for the whole Docker subnet. If UGOS cannot reliably enforce these controls, **do not start hardware mode**.

### Verify outbound filtering independently

Use a test host and closed lab network you control, without sensitive data. Have the administrator confirm a canary TCP listener is reachable from an allowed control host and observe the recorder-specific firewall counters. A failed connection to an absent listener proves nothing. For example, replace both uppercase placeholders with the numeric address and open port of your own authorized, non-scanner test listener. This diagnostic substitutes a tiny Python process for the recorder, does not load the app, and does not publish ports. It uses the local image from section 3. Test the demo bridge separately before stopping the demo in section 4 by substituting `.env.demo` and `compose.yaml` in the same command while that service is running.

```sh
docker compose --env-file .env.hardware -f compose.hardware.yaml run --rm --no-deps --entrypoint python radio \
  -I -c 'import socket,sys,ipaddress
ip = str(ipaddress.IPv4Address(sys.argv[1]))
s = socket.socket()
s.settimeout(3)
result = s.connect_ex((ip,int(sys.argv[2])))
print("connect_ex =", result)
raise SystemExit(1 if result == 0 else 0)' CANARY_IPV4 CANARY_TCP_PORT
```

Any successful connection is a failure. Require a matching deny counter plus no traffic on the far side. Verify the one-off uses the same dedicated bridge and firewall policy. If rules match a specific container address, repeat from the actual container as well using `docker exec "$CID" python` in place of the Compose invocation. Check forbidden host, adjacent LAN, cross-bridge and simulated off-LAN paths in your own lab, with no probes to public services. Verify the other denied protocol combinations with firewall tracing or a controlled UDP sink. A successful UDP send does not establish receipt. Both files specify a loopback DNS server, but Docker can insert its own embedded resolver. Check that no forwarded DNS packets leave the host for a controlled test lookup. Check IPv6 has no usable egress. Keep packet payloads and personal labels out of diagnostics.

### Verify inbound filtering on the hardware bridge with no scanner session

After applying the firewall, check `RADIO_FIREWALL_CONFIRMED=no` and the exact numeric bind addresses in the resolved hardware file once more. The following 30-second diagnostic temporarily publishes the specified ports, starts only a UDP listener, and prints no packet content. It uses the configured RTP port. Keep the scanner disconnected. During the test have an approved lab peer on the LAN, with a different IP from the scanner, send a single harmless test datagram to the exact NAS LAN address and RTP port.

```sh
docker compose --env-file .env.hardware -f compose.hardware.yaml run --rm --no-deps --service-ports --entrypoint python radio \
  -I -c 'import os,socket
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
    s.bind(("0.0.0.0", int(os.environ["RTP_PORT"])))
    s.settimeout(30)
    print("Ready for one denial test", flush=True)
    try:
        s.recv(1)
    except TimeoutError:
        print("No packet received. Verify the firewall drop counter.")
    else:
        raise SystemExit("Unexpected UDP delivery. Stop here.")'
```

Require both a recorded firewall drop and no delivered packet. An idle timeout alone is inconclusive. Confirm the temporary container is gone. Verify positive receipt from the actual scanner only in the authorized hardware trial.

### Create a separate hardware owner

While both confirmations still say `no`, run `python3 tools/deploy.py hardware setup` and choose a different passphrase. This command performs only local setup. To preserve legacy data, make the stopped copy below before starting this mode.

## 5. Authorize the hardware trial only after all gates pass

Review the [hardware checklist](hardware-checklist.md), especially traffic authorization and releasing the single audio session. Confirm the owner hash exists, the mode is explicit, and the administrator has verified firewall protection. The supplied `.env.hardware.example` has `RADIO_FIREWALL_CONFIRMED=no` and `RADIO_CLEAR_ONLY_CONFIRMED=no`. **Only the owner** should change each value to yes in the private `.env.hardware`, after independently verifying the effective firewall and authorized clear-only source. Neither setting proves those conditions. A missing encryption indicator cannot authorize recording. **These commands initiate real scanner traffic.**

```sh
python3 tools/deploy.py hardware up
python3 tools/deploy.py hardware ps
```

Repeat section 3's inspection with the hardware file and re-enable only the dedicated Serve listener after the proxy and grant checks, including local reachability, Serve, policy and all denial tests. Confirm the new UDP mapping and exact interfaces. Observe the permitted TCP and UDP flows, deny counters and host egress separately. Review the first calls on the scanner front panel and continue only after the checklist passes. If the host restarts, the network changes or an update changes firewall behavior, repeat the gates. Closing the browser leaves the background recorder running. A process failure or a reboot requires a manual hardware restart after the safety checks. Recording can run offline once the image, owner and configuration are present. Remote playback depends on Tailscale and a working HTTPS path.

After a reboot or outage, keep the dedicated Serve listener disabled while confirming the firewall loaded for the correct bridge, the reserved IP addresses still match, the UDP mapping is safe, the storage mount is healthy and the audio session is free. Restore both confirmations to no while repeating section 4. Repeat the owner gates above and the two hardware commands to resume. Recheck access and the first calls before restoring the listener.

## 6. Optional local worker

The recorder-only command never loads `compose.ai.yaml`. No AI mount or model is required. The deployed demo with its own owner login is the safe place to try the worker. The credential-free loopback trial stays recorder-only.

1. Complete the protected demo first. Stop just this project with `python3 tools/deploy.py demo down`. The following folders must be new, independent and outside the project, backups and both archives. Prepare separate job folders with hard filesystem quotas, for example 32 MiB each, and mode 0700 for the mapped UID 18765. The untrusted worker has write access to results, so the application budget alone cannot enforce a hard disk ceiling. Use separate filesystem or project quotas for the handoff directories, never a UID-wide limit that could starve the recorder. Leave AI off if quotas or RAM headroom are unavailable.
2. Create a private configuration and prepare reviewed weights. The model tool requires CPython 3.12 and a network only during explicit preparation on a trusted development computer. Review the model license, revision, size and checksum before accepting. Use a new destination for each preparation. The example below requests transcription alone. To include the optional summary model, request `tiny.en qwen` together after reviewing both licenses. Do not type a model path into a browser.
3. For the examples below, use the same administrator-controlled locations as in section 2 and adapt the new paths to your volume. Transfer the completed models directory securely if using a separate build host. Set only this directory and its individually verified regular files to mapped owner 18765, directories 0700 and files 0600. The administrator running the launcher must also be able to inspect these names. An empty dedicated model directory is acceptable for a no-model startup check.

```sh
umask 077
test ! -e .env.demo.ai && cp .env.demo.ai.example .env.demo.ai
sudo mkdir -m 700 /volume1/private/relay-demo-inbox &&
  sudo chown 18765:18765 /volume1/private/relay-demo-inbox
sudo mkdir -m 700 /volume1/private/relay-demo-results &&
  sudo chown 18765:18765 /volume1/private/relay-demo-results
# On the trusted preparation host, choose a new absolute destination
python3.12 -m worker.prepare /volume1/private/relay-demo-models tiny.en
```

Inspect `.env.demo.ai`. Check paths, mode and the separate `AI_BUDGET_MIB` allocation. Confirm quotas, file ownership and permissions before proceeding. Compose requests one CPU, 2 GiB memory, 80 tasks, 64 MiB temporary storage and bounded logs for a single low-priority worker. Verify enforcement as in section 3 before enabling jobs. Models are separate from the application budget. Reserve enough real disk and memory for UGOS, Jellyfin and the recorder first. Recheck after reboot. If an image build is blocked, restore recorder-only operation.

```sh
python3 tools/deploy.py demo --ai check
python3 tools/deploy.py demo --ai build
python3 tools/deploy.py demo --ai up
python3 tools/deploy.py demo --ai ps
```

The overlay adds the `ai` profile and two private handoff mounts to the app. The worker must have network mode `none`, no ports, no archive, credentials or NAS shares, read-only `/models` and `/inbox`, read-write `/results` and temporary storage only. Inspect the worker container ID from `docker ps` with the section 3 commands. Check its limits, effective UID, capabilities and mounts. Verify no proxy, registry or other secret variables were injected by local Docker client configuration. Remove any injector for this dedicated build account before running. The worker starts with no automatic transcription. Opt in from the console after the verified models appear. A missing or altered model should leave that capability unavailable. Stop and verify files against the trusted sources again before restarting the worker.

To return to recorder-only operation, first pause processing and cancel active work in the app. Let it finish cleanup. Disable any automatic schedules to prevent future processing if re-enabled. Then run the commands below. The stopped bind mounts remain on disk. Existing recordings and bookmarks are retained. Removing the overlay does not erase private derivatives, future scheduling state or backups. Use the app's removal controls first if you intend to remove generated content. Protect any unprocessed working files after an unexpected shutdown. Never restore an old inbox, results directory or stale exchange from backup.

```sh
python3 tools/deploy.py demo --ai down
python3 tools/deploy.py demo up
```

Hardware opt-in is a separate later owner decision. Use `.env.hardware.ai.example` copied to `.env.hardware.ai`, separate production handoff folders, separately verified production models and the hardware mode argument in place of demo. Do not enable automatic processing until checking rights, idle availability, model accuracy and storage. Repeat all hardware gates before every manual start. For recovery after a worker fault, stop and remove the overlay as above with the hardware argument, then resume the base recorder only after those checks.

## 7. Backups, password changes and rollback

### Upgrading an existing protected service

Follow the [stopped upgrade and rollback procedure](backups.md#upgrade-and-rollback-for-the-optional-databases) before changing builds. The optional Jobs and Daily databases now use schema 2. Rebuild the recorder and worker together for selector revision `relay3`. Review exact channel selections, the schedule and any outstanding speech jobs. Do not feed upgraded data to an older image. The separate v1 archive copier below is only for the earlier mixed root layout.

### Copying a legacy archive

Stop **all** old processes using the mixed directory, check their status and make a verified, encrypted backup of the complete stopped tree and old image. Keep that directory untouched. Work from a private restored copy under the original numeric ownership. Use the new version's owner setup for each destination first, with different passphrases. Neither destination may have been started. Do not copy an old owner hash. If a legacy mode has no archive, skip it.

On a trusted Linux maintenance host with local access to these copies, run as the service UID, with read and traversal permissions on just the required paths. Use the corresponding mapped UID and GID where applicable. Substitute the real absolute local paths. The launcher and archive tools must be accessible from the reviewed code directory. Avoid making the rest of the NAS readable to this UID.

```sh
sudo -u '#18765' -g '#18765' python3 -B tools/migrate_archive.py --stopped-and-backed-up demo /volume1/private/legacy-copy /volume1/private/relay-demo
sudo -u '#18765' -g '#18765' python3 -B tools/migrate_archive.py --stopped-and-backed-up hardware /volume1/private/legacy-copy /volume1/private/relay-production
```

The v2 root layout keeps the v1 WAV and SQLite format. The copier locks the selected archive, copies only its private WAVs and index, checks hashes, SQLite integrity, version, source and each ready file's size. It refuses links, mixed sources, journals requiring recovery or unexpected files. The old data stays in place. Never remove a journal by hand. If necessary, reconcile a separate copy using the trusted old version in an isolated maintenance environment. An interrupted copy leaves a marker that blocks serving. Keep the failed copy for inspection, use a fresh destination with a new owner, and retry from the verified backup. Check call counts, IDs, fractional timestamps, playback, bookmarks and permissions after starting the selected mode. Use only synthetic fixtures until the hardware gates pass.

### Routine backup and rollback

For a cleanly stopped v2 installation, follow [Create, verify and restore](backups.md) before updating. Use a new private destination, store its digest separately and practice recovery with a synthetic copy. The tool refuses a live archive, journal files and incomplete copies. Preserve a full stopped snapshot with any journals for investigation if validation fails. Keep the last verified release and matching data together. Never delete a journal or remove a quarantine marker to bypass a failure.

- Before any update, save the reviewed source, lockfiles, image ID, private configuration, tailnet policy and scoped firewall rules. Use `docker image inspect sds-private:1-local --format '{{.Id}}'` and `docker image save -o /PRIVATE_BACKUP/previous-image.tar sds-private:1-local` with a fresh file on an encrypted, access-controlled backup volume. Check space first.
- Stop gracefully with `python3 tools/deploy.py demo stop`, replacing demo with hardware if applicable. Add `--ai` before stop if enabled. Confirm it has stopped. Take a consistent snapshot or verified backup of the **entire** private data directory, including SQLite side files, mode marker, owner hash, bookmarks, WAVs, derived databases, edits and reports, preserving numeric ownership and modes. A copy of the database alone is incomplete. Keep an encrypted offline copy. Test restore on an isolated system with synthetic data before trusting the process.
- To rotate a forgotten or compromised password, first disable just the recorder's Serve listener and stop the service. Back up the data. Have the local administrator move only `owner.hash` into a secure recovery location outside the mount. Repeat the interactive setup with the active Compose file. Restarting invalidates in-memory sessions. Protect or retire the old hash and change any reused password. A restored backup may contain the old credential.
- Review updates to code, image digest and dependencies. Re-run offline tests and a container demo with **separate test data**. Check for data-format changes. Use a distinct image tag or preserve the previous image before rebuilding. Verify the deployed image ID, effective ports, streaming, archive search, bookmarks, denial tests and resource use after every change.
- To roll back, remove only the new Serve listener, stop this project and set both hardware confirmations back to no. Restore the previous reviewed source and settings. Restore a matching, verified snapshot into a **new** private directory, preserve the newer data intact, and update only that mode’s data-directory variable. Load the previously saved image using `docker image load -i /PRIVATE_BACKUP/previous-image.tar` and verify its ID. Do not run an older schema against the only current archive. Keep newer calls for a separate reconciliation. Repeat the safety gates and start only the verified version using the matching reviewed launcher and mode. When reverting to v1, restore only that version’s stopped backup in an isolated location. Do not share an old mixed mount across processes. If isolation cannot be maintained, keep v1 offline. If no safe release is available, leave it stopped.
- For retirement, remove only the dedicated Serve listener and radio-specific grant after reviewing overlaps, then `python3 tools/deploy.py demo down` with the correct mode and optional `--ai` before down. Have the administrator retire only the matching firewall entries once the ports are gone. Verify Friends media access. Handle archives, downloaded WAVs, snapshots and backups under your privacy and retention rules. Playback downloads are independent copies outside app access control.

### Reference points to check on the installed versions

- [Docker port publishing](https://docs.docker.com/engine/network/port-publishing/) covers binding to localhost, the pre-28 same-L2 caveat and direct routing.
- [Profiles](https://docs.docker.com/compose/how-tos/profiles/), [network isolation](https://docs.docker.com/engine/network/drivers/none/) and [resource limits](https://docs.docker.com/engine/containers/resource_constraints/) are relevant to worker deployment.
- [Compose trust model](https://docs.docker.com/compose/trust-model/) explains why to inspect resolved configuration, file mounts, image and build context.
- [Docker firewall filtering](https://docs.docker.com/engine/network/packet-filtering-firewalls/) covers firewall backends and port publication.
- [Private Docker access with Tailscale](https://tailscale.com/docs/solutions/host-private-server-docker), [grants](https://tailscale.com/docs/features/access-control/grants/grants-explained) and [Serve CLI](https://tailscale.com/kb/1242/tailscale-serve) describe the reverse proxy and HTTPS. [Policy syntax](https://tailscale.com/kb/1337/acl-syntax) covers grants and tests.

These are operator references. This guide assumes current CLI syntax and standard bridge networking. The official documentation requests were blocked by the development proxy. The actual UGOS firewall backend, Tailscale version and deployment are unverified.

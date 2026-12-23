# Synthetic container checks

**Resource enforcement failed in the development environment.** The rootless Docker Engine 29.9.2 reported cgroup v2 with driver `none`. Compose v2.40.3 and Docker inspect reflected the requested limits. The kernel exposed the parent limits below. This host is unsuitable for running models or hardware. No changes were made to its Docker configuration or firewall.

| Control | Requested recorder | Requested worker | Visible inside each service |
|---|---|---|---|
| CPU quota | 1 CPU | 1 CPU | 400000 / 100000, equivalent to 4 CPUs |
| Memory cap | 384 MiB | 2 GiB | 34359738368 bytes, equivalent to 32 GiB |
| Swap cap | Engine default | zero | max |
| Task count | 80 | 80 | max |

## What blocks startup

For hardware or optional processing the [launcher](../tools/deploy.py) rejects a missing or disabled cgroup driver. It then runs an inert [kernel check](../radio/limits.py) for each required service with no published ports. A failed probe stops the launch before queue initialization or either service starts. The actual recorder and worker independently repeat their own checks at startup, including after restarts. The recorder checks before opening its archive or creating the service, and the worker checks before touching job files or weights. Recorder-only demo and shutdown remain available.

Relay requires a private cgroup v2 view. The process must report `0::/`, see a cgroup2 mount rooted at `/sys/fs/cgroup` and appear in its `cgroup.procs`. CPU quota must equal the period, memory and task controls must match the table, and worker swap must be zero. Unreadable or absent files, cgroup v1 and mismatched values block startup. Smaller limits can also starve recording. There is no override.

These checks describe the current cgroup at launch. They cannot establish available headroom, detect tighter hidden ancestor limits, continuously monitor subsequent host changes or defend against a compromised host. Verify runtime limits independently on the intended host as described in [deployment](deployment.md), including after reboot. The safety of running production workloads and the successful startup path on a correctly constrained Docker host remain unverified here.

## Evidence

Only the isolated diagnostic harness used temporary containers, generated owner credentials, an empty models directory, synthetic data and a randomly chosen loopback port. The normal deployment commands were never used to start hardware. Both hardware confirmations stayed off. The hardware configuration used one-shot Python diagnostics with service ports unpublished and the receiver entrypoint replaced. No scanner, NAS, media service, LAN peer or Tailscale access was attempted.

| Check | Result |
|---|---|
| Static Compose and file checks | All 11 deployment tests passed. Compose rendered demo and hardware, each with and without the overlay. The base files mapped web to 127.0.0.1:18765. Only hardware configured the matching UDP 41000 NAS-address mapping. The tests also covered root aliases, mode markers, literal configuration, backup migration and refusal after an interrupted copy. |
| Synthetic limits | Six guard tests passed. Synthetic kernel files exercised matching values, unlimited and malformed controls, tighter and weaker limits, missing files, v1, wrong group membership and overlaid mounts. Mocked launch tests covered disabled and active drivers, refusal by either role and startup ordering. |
| Offline builds | Rebuilt the final application layers from local development images `a8e1d7f8d3e8` and `9c0518eb103b` with the source allowlists and build networking disabled. The test images started with `536dd9ebc41d` and `89c4d3a7fb6e`. All 35 recorder and nine worker files under /app matched the source snapshot at test time by SHA-256. The recorder passed pip check. These runs reused installed dependencies and native binaries. Fresh dependency downloads and native compilation were outside this exercise. |
| Runtime isolation | All four modes passed owner and mount assertions. UID/GID 18765 saw only its mode and a distinct owner hash. The base app had no AI mounts or worker code. The overlay exposed inbox and results to the app. Demo ran with a read-only root, no effective capabilities, no-new-privileges, seccomp and no Docker socket. |
| Inbound and outbound | Demo had one TCP mapping to a temporary 127.0.0.1 port. An anonymous request to /api/live with simulated proxy headers returned 401. A separate interpreter in the container installed the app’s demo seccomp filter and verified EPERM on TCP connect and UDP sendto against local loopback endpoints. These checks do not establish firewall behavior or protected HTTPS transport. |
| Worker | The built worker ran with network mode none, only loopback, no host ports and no archive. It had read-only inbox and models plus writable results. Both native binaries resolved their shared libraries. whisper-cli displayed help and the selector rejected missing arguments. The isolated diagnostics used a replacement command. Both actual demo AI entry points refused startup at the CPU check. No models ran. |
| Worker outage | Skipped in this revision because the startup checks failed. An earlier release demonstrated a zero-model heartbeat and finalized a demo WAV with the worker stopped. Repeat the outage scenario with this release on a conforming host. The separate synthetic Python pipeline still saved ten additional clips during a stall. |
| Rollback | The synthetic v1 → candidate → restored v1 rehearsal passed, preserving the original bookmark, ID, fractional UTC start and WAV hash. See [dependency and rollback evidence](dependencies.md). |
| Resource enforcement | The strict cgroup check failed. Docker configuration values alone are insufficient. Leave hardware and inference disabled on this host. |

## Repeat on a disposable development host

Use a trusted local Linux amd64 Docker environment, empty of private data, with the local socket at /var/run/docker.sock. Use fresh local tags. Both builds require previously verified inputs or access to the declared dependency sources. The development build used the temporary CA mount described in the [dependency guide](dependencies.md). BuildKit reused prior native compilation and a cached hash-verified pip layer. A separate build with build-time networking disabled could not populate an uncached pip layer. The native ZIP uses local wheels for offline installation. No weight files are required.

```sh
.venv/bin/python -m unittest tests.test_deployment tests.test_limits -v
docker build -t relay-isolation:checked .
docker build -t relay-isolation:worker-final -f worker/Dockerfile .
docker run --rm --pull=never --read-only --network=none --cap-drop ALL relay-isolation:checked python -B -m pip --no-cache-dir --disable-pip-version-check check
python3 tools/check_containers.py --app relay-isolation:checked --worker relay-isolation:worker-final --require-limits
```

The [diagnostic](../tools/check_containers.py) uses its own temporary Compose project. It needs write access to the parent of the project to create a private temporary fixture. It cleans up its test services, networks and files after the checks. When the engine or kernel checks fail, the harness skips live AI service and outage tests. For a failed demo kernel check it also tests the corresponding entry point's refusal in an unpublished one-shot container. The strict option returns failure after collecting the other evidence. The non-strict form reports a warning for development diagnosis. Neither is authorization to start a service.

For the [rollback check](../tools/check_restore.py), first prepare the original reviewed image as explained in the dependency guide.

```sh
python3 tools/check_restore.py relay-rehearsal:prior relay-isolation:checked
```

[Owner checks](hardware-checklist.md) remain open for UGOS permissions and cgroups, quotas, actual LAN and DNS firewall denial, Tailscale identity and Friends policy, scanner behavior, mobile playback, RAM, sustained storage and concurrent Jellyfin load. Real weight verification and performance remain open separately in [model preparation](models.md).

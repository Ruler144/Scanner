# What ships and how to rebuild it

## Distribution boundary

The recorder uses the official [Docker Python image](https://hub.docker.com/_/python), the 20 distributions in [requirements.lock](../requirements.lock), and original code under `radio/`. [dev.lock](../dev.lock) adds three HTTP testing packages. The ASGI server starts one process. There is no scanner library, browser framework, package installer on startup, analytics service or telemetry exporter. OpenTelemetry's interface is a mandatory import of this FastAPI release. No telemetry SDK, provider or network exporter is installed.

The recovery tools use the standard library and existing project modules. The [benchmark](model-evaluation.md) uses development-only FFmpeg/Flite and optionally the existing isolated worker. [CI](ci.md) identifies the two official GitHub Actions and exact commit pins. None changes the 23 locked runtime and test wheels.

Local inference is a [separate optional image](models.md). The recorder image contains no weights, inference engines or model installer. Its [build allowlist](../.dockerignore) admits the Python source, named web assets and runtime lock. BuildKit uses a [different allowlist](../worker/Dockerfile.dockerignore) for the worker. Keep all private material outside both contexts. An isolated BuildKit test with both ignore files and synthetic canary filenames excluded environment files, password hashes, WAV, JSON, database files, binary weights and unlisted web assets from a broad test copy.

The browser receives original HTML, CSS, JavaScript and original SVG artwork from this release. Their source is [radio/static](../radio/static), with the same version and rights as the application. No third-party web assets are bundled. Fonts, date formatting, Web Audio and media playback are provided by your browser and OS. Docker, the host OS, Tailscale and clients are separately maintained operator tools. Compose requests the engine's minimal init for signal forwarding and child reaping. In the test engine (29.9.2) this was [Tini](https://github.com/krallin/tini) 0.19.0, git.de40ad0, MIT. Its version depends on your Docker installation.

### Base

- Target Linux x86-64 on the DXP4800. The [Dockerfile](../Dockerfile) pins the platform-specific manifest of `python:3.12.16-slim-trixie` to `sha256:c0f2c86bffc717a7b42cb53ff6022ff5f51f25f355ef496fca4b06b316e78fcd`. Its Docker Hub index at inspection was `sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14`. Upstream image annotations identify Debian trixie-slim `sha256:110eb7328fd5fe79e6ffe98b9049db1d444f645f6978f5b3575aefdf998d4dea`. The Python manifest covers all of its base layers. No OS packages are added.
- [CPython 3.12.16](https://www.python.org/downloads/) uses PSF and bundled third-party licenses. Standard library modules handle sockets, RTP binary framing, WAV, SQLite, UTC and local time, secure randomness, file locks and tests. Relay implements [G.711 μ-law, PCM levels and interpolation](codec.md) in project code. No runtime import of `audioop` or replacement package is required. Keep 3.12 patched and review the interpreter and wheel pins before changing minor versions. Other Python minors are unsupported. Workstation tests used CPython 3.12.14.
- [pip 25.0.1](https://pypi.org/project/pip/25.0.1/) (MIT) is the base's build installer. Its internal vendored components are recorded in `/usr/local/lib/python3.12/site-packages/pip/_vendor/vendor.txt`. The app never invokes pip. The image includes SQLite 3.46.1 (public domain) and OpenSSL 3.5.10 (Apache-2.0). See [all 87 Debian packages](base-packages.md) for exact revisions, purposes, sources and license labels.
- This inventory covers installed packages and the Python dependency graph. Native code bundled within wheels and files vendored by other packages inherit their parent artifact's hash. Component-level source provenance inside those archives and full license compliance have not been independently audited. Before redistribution, review each archive's notices, including native libraries, trust roots and time-zone data.

The container directly uses [libseccomp2 2.6.0-2](https://sources.debian.org/src/libseccomp/2.6.0-2/) (LGPL-2.1), already pinned in the base. Its Linux syscall filter adds outbound protection and needs no extra Python package. [Test results](testing.md) list the optional external browser test tools.

### Direct Python dependencies

Links point to PyPI release metadata and downloadable artifacts. Licenses come from the installed wheel metadata.

Package | License | Why include it
--- | --- | ---
[fastapi 0.168.3](https://pypi.org/project/fastapi/0.168.3/) | MIT | ASGI API, route handling and input validation
[uvicorn 0.58.0](https://pypi.org/project/uvicorn/0.58.0/) | BSD-3-Clause | HTTP server and application lifecycle
[argon2-cffi 25.1.0](https://pypi.org/project/argon2-cffi/25.1.0/) | MIT | Argon2id password hashing and verification
[defusedxml 0.7.1](https://pypi.org/project/defusedxml/0.7.1/) | PSF | Restricts dangerous XML constructs in untrusted status messages
[tzdata 2026.6](https://pypi.org/project/tzdata/2026.6/) | Apache-2.0 | America/Chicago IANA time-zone fallback where `zoneinfo` cannot find system files
[httpx 0.29.0](https://pypi.org/project/httpx/0.29.0/) | BSD-3-Clause | **Tests only**, in-process HTTP client for exercising the web interface

### Transitive Python dependencies

Package | License | Consumer and purpose
--- | --- | ---
[annotated-doc 0.0.7](https://pypi.org/project/annotated-doc/0.0.7/) | MIT | FastAPI parameter documentation
[annotated-types 0.8.0](https://pypi.org/project/annotated-types/0.8.0/) | MIT | Pydantic constraints
[anyio 4.16.0](https://pypi.org/project/anyio/4.16.0/) | MIT | FastAPI and Starlette async tasks and thread offloading
[argon2-cffi-bindings 26.2.0](https://pypi.org/project/argon2-cffi-bindings/26.2.0/) | MIT | Native Argon2 bindings
[cffi 2.1.1](https://pypi.org/project/cffi/2.1.1/) | MIT-0 | Foreign function interface for native bindings
[click 8.5.1](https://pypi.org/project/click/8.5.1/) | BSD-3-Clause | Uvicorn CLI infrastructure
[h11 0.16.0](https://pypi.org/project/h11/0.16.0/) | MIT | Uvicorn HTTP/1.1 parser
[idna 3.22](https://pypi.org/project/idna/3.22/) | BSD-3-Clause | AnyIO domain-name handling
[opentelemetry-api 1.46.2](https://pypi.org/project/opentelemetry-api/1.46.2/) | Apache-2.0 | FastAPI instrumentation interfaces only
[pycparser 3.12](https://pypi.org/project/pycparser/3.12/) | BSD-3-Clause | C declaration parser required by CFFI
[pydantic 2.14.4](https://pypi.org/project/pydantic/2.14.4/) | MIT | FastAPI validation
[pydantic-core 2.50.5](https://pypi.org/project/pydantic-core/2.50.5/) | MIT | Native validation engine
[starlette 1.11.0](https://pypi.org/project/starlette/1.11.0/) | BSD-3-Clause | FastAPI request and response machinery
[typing-extensions 4.16.0](https://pypi.org/project/typing-extensions/4.16.0/) | PSF-2.0 | Type-hint compatibility for FastAPI, AnyIO and others
[typing-inspection 0.4.5](https://pypi.org/project/typing-inspection/0.4.5/) | MIT | FastAPI and Pydantic type analysis
[certifi 2026.11.20](https://pypi.org/project/certifi/2026.11.20/) | MPL-2.0 | **Tests only**, HTTPX standard CA bundle
[httpcore 1.0.9](https://pypi.org/project/httpcore/1.0.9/) | BSD-3-Clause | **Tests only**, HTTPX transports

## Verification and reproducibility

### Review on 19 December 2026

Both official `python:3.12-slim-trixie` and `python:3.12.16-slim-trixie` tags returned the same index. We hashed the raw index JSON, selected its single Linux/amd64 descriptor and hashed the raw platform manifest. Its SHA-256 matched the descriptor. Docker pulled all four layers by digest. The resulting image ID matched the manifest config digest. The previous pin began `4a68d316`. Rerunning the inventory script found eight changed binary package versions across four source packages.

Debian source and installed binaries | Previous | Verified version | Debian advisory references from the review
--- | --- | --- | ---
openssl, libssl3t64, openssl-provider-legacy | 3.5.9-1~deb13u1 | 3.5.10-1~deb13u1 | [DSA-6682-1](https://security-tracker.debian.org/tracker/DSA-6682-1)
libzstd (libzstd1) | 1.5.7+dfsg-1 | 1.5.7+dfsg-1+deb13u1 | [DSA-6657-1](https://security-tracker.debian.org/tracker/DSA-6657-1)
shadow (passwd, login.defs) | 1:4.17.4-2 | 1:4.17.5-0+deb13u1 | [DSA-6714-1](https://security-tracker.debian.org/tracker/DSA-6714-1)
glibc (libc6, libc-bin) | 2.41-12+deb13u5 | 2.41-12+deb13u6 | Security archive changelog

The network policy returned HTTP 403 for the requested Debian announcements, tracker, Docker and Tailscale pages. Direct confirmation of those advisory numbers and current guidance is pending. We independently checked Debian's [trixie-security InRelease](https://deb.debian.org/debian-security/dists/trixie-security/InRelease) dated 19 December 2026 at 14:12 UTC. Both signatures verified with `sqv` and Debian's archive keyring. Its signed main amd64 Packages.xz SHA-256 was `8239a8f862b79cc034eeae947d39b69c2de51f44492df5b976b98e4979cde439`. Of 87 installed packages, 23 occurred in this security index. None of those 23 compared older using Debian version ordering. We verified hashes and read Debian changelogs for the matching openssl, libzstd1, passwd and libc6 packages. Each changelog documented a security update. This check does not cover unresolved or undisclosed issues.

Both recorder locks remain unchanged. All listed wheel hashes were compared against each corresponding `https://pypi.org/pypi/NAME/VERSION/json` response. None of the selected wheels were yanked. None of the 23 releases listed non-withdrawn vulnerabilities at inspection. This is a point-in-time PyPI metadata check only. It does not establish absence of vulnerabilities in Python packages, native libraries, the base OS or build tools. A digest confirms identity with reviewed bytes, without authenticating the original publisher.

### Verify and build

Use a fresh copy of this release and a current Docker Engine with BuildKit. Review [Docker's guidance on pinning base images](https://docs.docker.com/build/building/best-practices/). Use a new local tag so that an existing service keeps its previous image. To repeat the index check, inspect the recorded index digest even if upstream tags have moved. Stop if any hash differs, the manifest is absent or the package inventory differs.

```sh
INDEX=python@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14
docker buildx imagetools inspect "$INDEX" --raw | sha256sum
docker buildx imagetools inspect "$INDEX"
BASE=$(awk '/^FROM / {print $2}' Dockerfile)
docker buildx imagetools inspect "$BASE" --raw | sha256sum
docker pull "$BASE"
docker run -i --rm --network=none --cap-drop ALL --read-only --user=18765:18765 "$BASE" python < tools/base_inventory.py | diff -u docs/base-packages.md -
docker build --pull --no-cache -t relay-rehearsal:candidate .
docker run --rm --read-only --network=none --cap-drop ALL relay-rehearsal:candidate python -B -m pip --no-cache-dir --disable-pip-version-check check
```

The isolated development workspace required a trusted proxy certificate for pip during build. Only when your administrator has verified an equivalent need and bundle, substitute this build command. The read-only BuildKit secret applies only to the install step. It does not replace the runtime trust store. Do not disable certificate checks.

```sh
docker build --no-cache --secret id=ca,src=/etc/ssl/certs/ca-certificates.crt -t relay-rehearsal:candidate .
```

The input pins make dependency selection repeatable. Build metadata and filesystem timestamps can still change the final image identifier. Record that ID with the release and use the [deployment guide](deployment.md) to retain a rollback copy. Avoid mutable tags as a source of trust.

For native development, use CPython 3.12 on Linux x86-64 with glibc 2.28 or later. The three compiled packages also have reviewed wheel hashes for Apple Silicon macOS 11+ for development, untested. Browser clients need no Python. For disconnected tests, prepare the wheels on a matching trusted development machine and transfer the directory along with the reviewed release.

```sh
python3.12 -m pip download -r dev.lock -d wheels
# On the matching disconnected development host
python3.12 -m venv .venv
.venv/bin/python -m pip install --no-index --find-links=wheels -r dev.lock
.venv/bin/python -m pip check
.venv/bin/python -m unittest discover
```

## Isolated rollback rehearsal

On Linux amd64, Docker 29.9.2, we built a separate copy of commit `ed4d76efcd2615cdf388e115075c01e892d5f422` from `git archive`. We saved its image, rebuilt the recorder with the refreshed pin and no layer cache, and exercised the archive with private temporary storage, networking disabled, UID/GID 18765, no capabilities and a read-only root. After loading the saved image again, the image ID matched. All three runs passed `pip check`.

A separate offline test started the new recorder in demo mode with no optional mounts, worker or models. Before owner setup it failed closed. After ephemeral owner setup it denied anonymous live access with HTTP 401 and wrote ten playable synthetic WAVs with no browser. The archive passed SQLite integrity checks.

The old recorder wrote a bookmarked 200 ms clip from synthetic PCMU. We closed the database before taking a snapshot, restored one copy into a new demo root and wrote another clip with the updated archive. For rollback we restored the **original snapshot** into another fresh directory under the reloaded old image. All three reads passed SQLite integrity checks and retained the first clip's opaque ID, fractional UTC start, talkgroup, bookmark, 8 kHz samples, WAV SHA-256 and private file modes. The second clip stayed exclusive to the upgraded copy. This tests recorder storage and image rollback in development. UGOS recovery and transferring later calls remain operator checks.

To repeat the storage check, use a trusted local Docker daemon on the default Linux socket. The test creates three network-disabled containers with private temporary storage. It reads no host data directories. Prepare the old image from a trusted checkout containing the reviewed commit, with both tags reserved for this exercise. The older image is for this offline regression only. Build the candidate as shown above.

```sh
git archive ed4d76efcd2615cdf388e115075c01e892d5f422 | docker build -t relay-rehearsal:prior -
python3 tools/check_restore.py relay-rehearsal:prior relay-rehearsal:candidate
```

The image part can be repeated after building a trusted previous release as `relay-rehearsal:prior`. Work in a **new**, private backup directory. Verify the checksum and ID before using the matching restored data. Preserve both sets of files and follow the [deployment rollback procedure](deployment.md) for mode separation, credentials, downtime and authorization.

```sh
umask 077
docker image inspect relay-rehearsal:prior --format '{{.Id}}' > prior.id
docker image save -o prior.tar relay-rehearsal:prior
sha256sum prior.tar > prior.sha256
# After testing the candidate on a separate copy
sha256sum -c prior.sha256 &&
  docker image load -i prior.tar &&
  docker image inspect relay-rehearsal:prior --format '{{.Id}}' | diff -u prior.id -
```

## Maintenance

Review release notes, Debian security notices, PyPI advisories and upstream licensing before each upgrade, monthly and promptly after security announcements. On a dedicated build machine, verify the new platform manifest independently, pin it, regenerate the package inventory and review changes. For Python changes, resolve the direct requirements in a fresh environment with `pip download --only-binary=:all:`. Inspect the full dependency changes, publishers, release provenance and license notices. Use `python -m pip hash wheels/*.whl` and check against release metadata before updating every affected pin. Keep hash verification enforced, preserve the runtime/test boundary and review Starlette's migration away from HTTPX for future test upgrades. Rebuild under a new local tag, rerun tests, verify effective permissions and network isolation, and trial on synthetic data before any hardware use. Preserve the pre-upgrade image and private consistent backup through the rollback window. Nothing checks for or installs updates during service operation.

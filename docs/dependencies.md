# What ships and how to rebuild it

## Distribution boundary

The runtime uses the official [Docker Python image](https://hub.docker.com/_/python), the 20 distributions in [requirements.lock](../requirements.lock), and original code under `radio/`. [dev.lock](../dev.lock) adds three HTTP testing packages. The ASGI server starts one process. There is no scanner library, browser framework, package installer on startup, analytics service or telemetry exporter. OpenTelemetry's interface is a mandatory import of this FastAPI release. No telemetry SDK, provider or network exporter is installed.

The browser receives original HTML, CSS, JavaScript and original SVG artwork from this release. Their source is [radio/static](../radio/static), with the same version and rights as the application. No third-party web assets are bundled. Fonts, date formatting, Web Audio and media playback are provided by your browser and OS. Docker, the host OS, Tailscale and clients are separately maintained operator tools. Compose requests the engine's minimal init for signal forwarding and child reaping. In the test engine (29.9.2) this was [Tini](https://github.com/krallin/tini) 0.19.0, git.de40ad0, MIT. Its version depends on your Docker installation.

### Base

- Target Linux x86-64 on the DXP4800. The [Dockerfile](../Dockerfile) pins the platform-specific manifest of `python:3.12.16-slim-trixie` to `sha256:4a68d3169325c47e1bafbb86425220f03fbdff6f079a419e8d39407183288217`. Its Docker Hub index at inspection was `sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016`. Upstream image annotations identify Debian trixie-slim `sha256:ab3b3c8c5159eebfca4376430132d53c4d425f869c765ecbe47177a030da575d`. The Python manifest covers all of its base layers. No OS packages are added.
- [CPython 3.12.16](https://www.python.org/downloads/) uses PSF and bundled third-party licenses. Standard library modules handle sockets, RTP binary framing, WAV, G.711 μ-law decoding, SQLite, UTC and local time, secure randomness, file locks and tests. `audioop` is deprecated and removed from 3.13. Keep 3.12 patched and migrate the codec before Python 3.12 security support ends. Other Python minors are unsupported. Workstation tests used CPython 3.12.14.
- [pip 25.0.1](https://pypi.org/project/pip/25.0.1/) (MIT) is the base's build installer. Its internal vendored components are recorded in `/usr/local/lib/python3.12/site-packages/pip/_vendor/vendor.txt`. The app never invokes pip. The image includes SQLite 3.46.1 (public domain) and OpenSSL 3.5.9 (Apache-2.0). See [all 87 Debian packages](base-packages.md) for exact revisions, purposes, sources and license labels.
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

The raw manifest SHA-256 was recalculated and the digest pull succeeded. For both lockfiles, downloaded wheel hashes were compared against each corresponding `https://pypi.org/pypi/NAME/VERSION/json` response. None of the selected wheels were yanked. None of the 23 releases listed non-withdrawn vulnerabilities at inspection. This is a point-in-time PyPI metadata check only. It does not establish absence of vulnerabilities in Python packages, native libraries, the base OS or build tools. A digest confirms identity with reviewed bytes, without authenticating the original publisher.

Use a fresh copy of this release and a current Docker Engine with BuildKit. Review the base and verify that the following hash equals the pinned platform digest.

```sh
BASE=$(awk '/^FROM / {print $2}' Dockerfile)
docker buildx imagetools inspect "$BASE" --raw | sha256sum
docker pull "$BASE"
docker run -i --rm --network=none --cap-drop ALL --read-only --user=18765:18765 "$BASE" python < tools/base_inventory.py | diff -u docs/base-packages.md -
docker build --pull -t sds-private:1-local .
docker run --rm --read-only --network=none --cap-drop ALL sds-private:1-local python -B -m pip --disable-pip-version-check check
```

The isolated development workspace required a trusted proxy certificate for pip during build. Only when your administrator has verified an equivalent need and bundle, substitute this build command. The read-only BuildKit secret applies only to the install step. It does not replace the runtime trust store. Do not disable certificate checks.

```sh
docker build --secret id=ca,src=/etc/ssl/certs/ca-certificates.crt -t sds-private:1-local .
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

## Maintenance

Review release notes, Debian security notices, PyPI advisories and upstream licensing before each upgrade, monthly and promptly after security announcements. On a dedicated build machine, verify the new platform manifest independently, pin it, regenerate the package inventory and review changes. For Python changes, resolve the direct requirements in a fresh environment with `pip download --only-binary=:all:`. Inspect the full dependency changes, publishers, release provenance and license notices. Use `python -m pip hash wheels/*.whl` and check against release metadata before updating every affected pin. Keep hash verification enforced, preserve the runtime/test boundary and review Starlette's migration away from HTTPX for future test upgrades. Rebuild under a new local tag, rerun tests, verify effective permissions and network isolation, and trial on synthetic data before any hardware use. Preserve the pre-upgrade image and private consistent backup through the rollback window. Nothing checks for or installs updates during service operation.

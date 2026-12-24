# Relay · private SDS200 recorder

Relay is a single-owner browser console and background recorder. **Start with the local demo.** It uses fabricated dispatch names and soft musical tones, takes no scanner address, and requires no account, NAS or internet connection. The separate SDS200 adapter is implemented and tested with a simulated peer. Real scanner and NAS behavior is still unverified.

![Desktop monitor displaying fabricated traffic](docs/screenshots/desktop.png)

[390 px phone monitor](docs/screenshots/mobile.png) · [Phone replay](docs/screenshots/replay.png) · [Daily on a phone](docs/screenshots/daily-overview-390.png) · [15-item repair report](docs/repairs.md) · [Independent review](docs/review.md) · [Test report](docs/testing.md) · [Reliability changes](docs/followup.md) · [Original review](docs/revision.md)

**Installing on a UGREEN DXP4800 Plus?** Follow the [UGREEN guide](docs/ugreen.md). One command checks the NAS, installs the simulated demo and closes its network. The real scanner stays off until you turn it on. To avoid SSH, [install from the UGREEN Docker app](docs/ugreen-docker-app.md) instead.

## Try it on a computer

The offline ZIP includes the source and all 23 locked Python wheels for **64-bit x86 Linux**, glibc 2.28 or newer. Use a trusted local machine with Python **3.12**, its venv module and SQLite support. The [audio codec](docs/codec.md) uses portable Python. The installer and dependency locks still target Python 3.12. No Python installation is needed on phones or other browser clients. The recorder host must support POSIX permissions and locking.

1. Extract the ZIP into a new private folder. Open a terminal inside its `Relay` directory. Do not use a cloud-synced folder or network share. On Ubuntu 24.04, `python3.12 --version` should report 3.12.x. If needed, install `python3.12` and `python3.12-venv` from your OS before going offline.
2. For the offline bundle, run the installer once. It creates a project-local environment and verifies wheel hashes. It refuses to overwrite an existing environment.

   ```sh
   sh install-offline.sh
   ```

   The offline installer needs no network. A source-only checkout omits the wheels. To prepare it on a matching, connected computer, first run `python3.12 -m pip download --require-hashes --only-binary=:all: -r dev.lock -d wheels`. Then transfer the complete folder to the intended demo machine. See [dependencies](docs/dependencies.md) for other targets.
3. Start the demo with one command, also used for every subsequent launch.

   ```sh
   .venv/bin/python -m radio demo
   ```

4. Leave that terminal open and visit **http://127.0.0.1:18765/** in a browser on the same computer. Use that exact address. If the port is busy, append `--port 18766` to the launch command and use the new port. Never forward this credential-free trial. Other local users may be able to listen.
5. Start at low volume and press **Listen live**. Closing all tabs stops listening. The process continues making recordings until you press **Ctrl+C** in its terminal. Restarting keeps existing recordings and bookmarks. You can repeat the tests with `.venv/bin/python -m unittest discover -v`.

**Keep trial data separate.** Relay creates `.radio-demo` in the current folder. Use an empty directory or an existing trial on this computer. If Relay refuses a directory, leave its contents intact. Never place a protected root or backup there. For an installed service, follow the [stopped backup and rollback steps](docs/backups.md#upgrade-and-rollback-for-the-optional-databases) before upgrading. Jobs and Daily change database versions. Legacy Selected settings require review and stay paused.

**Windows** users can try the x86-64 Linux bundle inside a local Ubuntu 24.04 WSL2 environment. Extract into the Linux home directory, not a Windows-mounted drive. If Windows localhost forwarding is unavailable, use a browser in the same Linux environment. For **Apple Silicon Macs**, prepare matching wheels on that Mac with the source-checkout command above. These host options are untested. For everyday Windows, macOS or iPhone browser use, the intended host is the protected Linux service, after independent deployment checks.

## A listening exercise

- Look for **Simulated traffic**. A new archive starts with ten synthetic calls. The two-minute loop includes two talkgroups sharing 851.2125 MHz, distinct local channels, silence and an interval of missing status. The cyan display measures received audio. Listening never adjusts recording levels or scanner settings.
- Close the browser for a few minutes. Come back and pick **History**, then an hour and channel. Tap a play icon, seek, replay and use **Return to Live**. The archive and live feed take turns. On Safari the screen lock can suspend playback. Tap again when you return.
- **Filters** uses exact values. Try talkgroup `3401`, system `MOSWIN` or frequency `154.4300` MHz. Time filters use Chicago local time and exclude the end. During the repeated fall hour, use History to distinguish CDT and CST. Each mode can access only its own archive.
- Select the bookmark icon and use **Bookmarked**. The three dots show labels, quality flags, precise duration and a WAV download. Protect downloaded copies separately. The warning icon means the clip has quality flags.
- **Administration** shows packet times, losses, storage and the read-only retention preview. Each mode defaults to a 2 GiB recording budget, 1 GiB free-space reserve, 30-day preview, 240 ms pre-roll and 650 ms end delay. No automatic deletion. A clip that will not fit is skipped with a warning. Live listening can continue. Local trial files stay under `.radio-demo/demo/archive/` in the launch directory. To start fresh, stop the service and move the entire trial folder to a private backup location.

- Leave a list open while calls arrive. **Show new calls** displays the count separately. **Load earlier calls** continues into the original list. **Uncertain only** finds unlabeled or incompletely identified clips. Capture, saving, connection, fresh status and playback are separate indicators.
- Open **Daily** for the Chicago date. Activity counts, recording links, bookmarks and coverage gaps work with all AI disabled. A gap in monitoring is different from observed silence. This single receiver can miss simultaneous calls.
- The 2 GiB budget allows at most 37.3 hours of continuous PCM before overhead. Allow 3.86 GiB for 72 hours of continuous PCM alone. The 30-day preview does not promise 30 days of capacity.

## Optional private transcription and Daily selections

**Off by default.** The loopback trial deliberately stays recorder-only. A protected demo can opt in to local processing. The ZIP includes the original worker source and build pins. It excludes weights and built engines. The development network denied the official model metadata requests. Actual recognition, number accuracy, selection quality and resource needs remain unverified. Browser examples of transcripts and summaries use scripted responses. The musical demo cannot establish speech recognition accuracy.

1. Review the [security findings](docs/security.md) and [container results](docs/container-tests.md). On the development Docker host, CPU, memory and PID limits were ignored. Hardware and optional processing require a functioning cgroup driver and verified per-process limits in a private cgroup v2 namespace. Confirm real kernel enforcement, disk quotas and available RAM first.
2. Follow [protected demo setup and isolation](docs/deployment.md) on a suitable development host. Use distinct private roots, separate owner setup and a trusted HTTPS origin. Leave both hardware confirmations at `no`. Stop the base demo with `python3 tools/deploy.py demo down` before changing mounts.
3. Prepare the separate mode-specific job directories, model directory and `.env.demo.ai` as described in [the worker guide](docs/models.md). Verify every model's license, exact revision, size and SHA-256 before accepting it. There are no startup downloads. For an explicit preparation on a connected development machine, use `python3.12 -m worker.prepare "$HOME/relay-models-v1" tiny.en`. Add `base.en qwen` to that command for both speech candidates and the optional summary selector. Run the separate [synthetic speech and model checks](docs/model-evaluation.md) before use.
4. After the prerequisites, use the demo overlay.

   ```sh
   python3 tools/deploy.py demo --ai check
   python3 tools/deploy.py demo --ai build
   python3 tools/deploy.py demo --ai up
   python3 tools/deploy.py demo --ai ps
   ```

5. In **Administration**, check readiness, choose **On demand**, save, then open a recording's details and press **Transcribe**. Search by phrase in Filters. Check the audio before making a correction. Enable summaries separately. Daily shows only selected short source excerpts with playback links. See [how coverage works](docs/daily.md) and [queue and removal behavior](docs/jobs.md).
6. To return to recorder-only operation, remove any derived data you no longer want, pause outstanding work and turn off summaries and transcription. Then use the following commands. Keep your existing private data root. The original audio and bookmarks stay in place. Stopping the worker alone leaves derived files on disk.

   ```sh
   python3 tools/deploy.py demo --ai down
   python3 tools/deploy.py demo up
   ```

## Validate or maintain an installation

- [Synthetic test commands and results](docs/testing.md) · [Automated GitHub checks](docs/ci.md)
- [Back up, verify and restore a stopped protected service](docs/backups.md) · [Recording and derived data recovery](docs/jobs.md#capacity-failures-and-recovery)

## Before using any real equipment

**Do not enable hardware based on the demo alone.** This release never reprograms a scanner. Only already authorized, unencrypted traffic may be recorded. The Uniden status specification does not guarantee a reliable encryption indicator or trunked unit ID. Only after the operator has verified clear-only programming can permitted audio with uncertain identity be preserved. Missing status cannot establish encryption state. Recognized encrypted frames are suppressed. Stop if clear-only operation cannot be assured.

- [Architecture and data flow](docs/architecture.md) · [Protocol references and unresolved assumptions](docs/protocol.md) · [Segmentation](docs/segmentation.md) · [Storage and recovery](docs/storage.md)
- [Security review](docs/security.md) · [Dependency inventory, hashes, builds and updates](docs/dependencies.md) · [Base image packages](docs/base-packages.md)
- [Beginner UGOS deployment, Tailscale, isolation checks, backups and rollback](docs/deployment.md) · [Separate hardware checklist and 72-hour log](docs/hardware-checklist.md)

The legacy mixed root and single `.env` have been replaced. Use the [stopped backup and migration procedure](docs/deployment.md) before trying an existing archive. The deployment files require a dedicated account, explicit interactive owner setup and a trusted HTTPS proxy. Never run the container service as a substitute for the local trial. No production credentials, actual recordings, network settings from the owner or cloud service keys are included.

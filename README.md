# Relay · private SDS200 recorder

Relay is a single-owner browser console and background recorder. **Start with the local demo.** It uses fabricated dispatch names and soft musical tones, takes no scanner address, and requires no account, NAS or internet connection. The separate SDS200 adapter is implemented and tested with a simulated peer. Real scanner and NAS behavior is still unverified.

![Desktop monitor displaying fabricated traffic](docs/screenshots/desktop.png)

[390 px phone monitor](docs/screenshots/mobile.png) · [Phone replay](docs/screenshots/replay.png) · [Test report](docs/testing.md)

## Try it on a computer

The offline ZIP includes the source and all 23 locked Python wheels for **64-bit x86 Linux**, glibc 2.28 or newer. Use a trusted local machine with Python **3.12**, its venv module and SQLite support. Python 3.13 removed the audio codec used here. No Python installation is needed on phones or other browser clients. The recorder host must support POSIX permissions and locking.

1. Extract the ZIP into a new private folder. Open a terminal inside its `Relay` directory. Do not use a cloud-synced folder or network share. On Ubuntu 24.04, `python3.12 --version` should report 3.12.x. If needed, install `python3.12` and `python3.12-venv` from your OS before going offline.
2. For the offline bundle, run the installer once. It creates a project-local environment and verifies wheel hashes. It refuses to overwrite an existing environment.

   ```sh
   sh install-offline.sh
   ```

   A source-only checkout omits the wheels. To prepare it on a matching, connected computer, first run `python3.12 -m pip download -r dev.lock -d wheels`. Then transfer the complete folder to the intended demo machine. See [dependencies](docs/dependencies.md) for other targets.
3. Start the demo with one command, also used for every subsequent launch.

   ```sh
   .venv/bin/python -m radio demo
   ```

4. Leave that terminal open and visit **http://127.0.0.1:18765/** in a browser on the same computer. Use that exact address. If the port is busy, append `--port 18766` to the launch command and use the new port. Never forward this credential-free trial. Other local users may be able to listen.
5. Start at low volume and press **Listen live**. Closing all tabs stops listening. The process continues making recordings until you press **Ctrl+C** in its terminal. Restarting keeps existing recordings and bookmarks. You can repeat the tests with `.venv/bin/python -m unittest discover -v`.

**Windows** users can try the x86-64 Linux bundle inside a local Ubuntu 24.04 WSL2 environment. Extract into the Linux home directory, not a Windows-mounted drive. If Windows localhost forwarding is unavailable, use a browser in the same Linux environment. For **Apple Silicon Macs**, prepare matching wheels on that Mac with the source-checkout command above. These host options are untested. For everyday Windows, macOS or iPhone browser use, the intended host is the protected Linux service, after independent deployment checks.

## A listening exercise

- Look for **Simulated traffic**. A new archive starts with ten synthetic calls. The two-minute loop includes two talkgroups sharing 851.2125 MHz, distinct local channels, silence and an interval of missing status. The cyan display measures received audio. Listening never adjusts recording levels or scanner settings.
- Close the browser for a few minutes. Come back and pick **History**, then an hour and channel. Tap a play icon, seek, replay and use **Return to Live**. The archive and live feed take turns. On Safari the screen lock can suspend playback. Tap again when you return.
- **Filters** uses exact values. Try talkgroup `3401`, system `MOSWIN` or frequency `154.4300` MHz. Time filters use Chicago local time and exclude the end. During the repeated fall hour, use History to distinguish CDT and CST. Each mode can access only its own archive.
- Select the bookmark icon and use **Bookmarked**. The three dots show labels, quality flags, precise duration and a WAV download. Protect downloaded copies separately. The warning icon means the clip has quality flags.
- **Administration** shows packet times, losses, storage and the read-only retention preview. Each mode defaults to a 2 GiB recording budget, 1 GiB free-space reserve, 30-day preview, 240 ms pre-roll and 650 ms end delay. No automatic deletion. A clip that will not fit is skipped with a warning. Live listening can continue. Local trial files stay under `.radio-demo/demo/archive/` in the launch directory. To start fresh, stop the service and move the entire trial folder to a private backup location.

## Before using any real equipment

**Do not enable hardware based on the demo alone.** This release never reprograms a scanner. Only already authorized, unencrypted traffic may be recorded. The Uniden status specification does not guarantee a reliable encryption indicator or trunked unit ID. Unknown-status audio is preserved with an uncertain label. Recognized encrypted frames are suppressed. Stop if clear-only operation cannot be assured.

- [Architecture and data flow](docs/architecture.md) · [Protocol references and unresolved assumptions](docs/protocol.md) · [Segmentation](docs/segmentation.md) · [Storage and recovery](docs/storage.md)
- [Security review](docs/security.md) · [Dependency inventory, hashes, builds and updates](docs/dependencies.md) · [Base image packages](docs/base-packages.md)
- [Beginner UGOS deployment, Tailscale, isolation checks, backups and rollback](docs/deployment.md) · [Separate hardware checklist and 72-hour log](docs/hardware-checklist.md)

The deployment files require a dedicated account, explicit interactive owner setup and a trusted HTTPS proxy. Never run the container service as a substitute for the local trial. No production credentials, actual recordings, network settings from the owner or cloud service keys are included.

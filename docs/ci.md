# Automated regression checks

[Relay regression](../.github/workflows/regression.yml) runs on pull requests and pushes to `main` when GitHub Actions is enabled. Open **Actions → Relay regression → synthetic** in the repository to inspect a run. A newer run for the same ref cancels the older one. The `synthetic` job below has a ten-minute limit. The [`containers` job](#container-and-nas-rehearsal) has thirty minutes.

1. A fresh GitHub-hosted Ubuntu 24.04 runner selects CPython 3.12 and downloads wheels from PyPI. Both [dev.lock](../dev.lock) and the included [requirements.lock](../requirements.lock) apply. Missing wheels, source distributions and hash mismatches fail the install.
2. [The offline installer](../install-offline.sh) creates a new virtual environment using only those wheels and runs `pip check`.
3. The job runs Python test discovery and fails on any error, failure, skipped test or empty suite. The runner needs Docker Compose and Linux libseccomp for the configuration and socket checks. Compose renders four configurations with synthetic settings. This job never starts the services.
4. [The pipeline check](../tools/check_pipeline.py) exercises recording under load, job handoff, cancellation and linked daily excerpts with simulated speech and summary outputs.

To repeat the checks on a trusted Linux x86-64 machine, use the [offline installation instructions](../README.md) and [local test commands](testing.md). Check the test output for skips, which cause CI to fail even when local unittest reports success. Use a fresh copy with no private files.

## Container and NAS rehearsal

The `containers` job uses its own disposable runner with Docker, cgroup v2 and iptables.

1. [The NAS rehearsal](../tools/check_nas.py) runs the real [installer](../tools/nas.py) through a terminal. It installs the demo, signs in, plays a new recording, repeats the install as an update, then starts hardware mode against a [simulated scanner](../tools/sim_scanner.py) in a separate network namespace. It checks that recordings arrive through the published UDP port, that another address cannot send audio, open the web page or be reached from the container, and that stopping releases the scanner session.
2. It builds both images from their pinned sources, including the native speech and selection programs.
3. [The container check](../tools/check_containers.py) runs with `--require-limits`, so the job fails unless the kernel enforces every CPU, memory, swap and process limit. No model weights are used.

4. [The Docker app rehearsal](../tools/check_docker_app.py) deploys the two [paste-in projects](../nas) exactly as the [guide](ugreen-docker-app.md) describes, changing only the lines it names. It sets the passphrase in the container, checks that the demo has no route out, redeploys it, then records the simulated scanner through the `gate` container. It proves that other devices are refused in both directions and that Relay will not start when the gate's firewall is off. It asks Tailscale's server for a login link but never signs in.

## Published image

After both jobs pass on `main`, and only there, the `publish` job builds the recorder image again and uploads it to `ghcr.io/ruler144/scanner` with the tags `1` and the commit ID. It is the only job with write access, limited to packages. It contains the public source and its pinned packages, with no settings, passphrase or recordings. The run summary shows the image digest. Add `@sha256:...` to the image line of a pasted file to accept only that exact build.

## Trust and privacy

The test jobs use `pull_request`, a read-only repository token and no stored checkout credentials. It requests no repository secrets, deployment environment or private network access. It has no artifact upload or dependency cache. GitHub retains job logs, which may be public. Keep real configuration, recordings, archives, passwords, model files and transcripts out of the repository and logs.

GitHub-hosted runners have network access. A proposed change can execute arbitrary code, including changes to tests or the workflow. Review external contributions before approving runs. Keep this job off self-hosted runners and networks that can reach the scanner or NAS.

The only actions are [actions/setup-python v7.1.0](https://github.com/actions/setup-python/commit/6d4fd22b20465ccc0f7354476588e8df7c9ca0e0) and [actions/checkout v7.0.1](https://github.com/actions/checkout/commit/3d3c42e5aac5ba805825da76410c181273ba90b1), pinned by full commit ID. Verify upstream release tags and signed commits when updating these pins. The hosted image, Python patch version and bundled tools may change.

A green run covers synthetic tests only. Browser interaction, native model accuracy, hardware timing, network isolation on the actual NAS and scanner compatibility require separate validation.

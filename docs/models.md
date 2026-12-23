# Optional, offline speech and summary worker

Leave this feature off unless you have permission to process the audio. The normal recorder needs no worker, model folder or inference service. The worker can run transcription alone. Summary selection is a separate opt-in. The bundled musical demo checks transport and playback. Use the spoken test below for accuracy work.

**Verification boundary.** Both native engines compiled locally from the pins below. Hugging Face returned HTTP 403 from the development network, including a retry. No verified weight files were available. There are no model results, throughput numbers or accuracy claims from actual inference in this release. The preparation tool, described below, must be exercised against the live publisher before using any model. Keep unverified models out of the mount. Do not use the service for dispatch decisions or identification.

## Dependencies and provenance

The recorder imports none of these engines. The worker image contains Python standard library code and two CPU executables. Both compile GGML from their own locked source distributions. There is no model-server process or local listening socket. See [worker/Dockerfile](../worker/Dockerfile), [build lock](../worker/build.lock), [build flags](../worker/build.sh) and the [runtime OS inventory](base-packages.md).

| Component | Version, source, purpose and license |
| --- | --- |
| Python runtime | Docker Official Image [python](https://hub.docker.com/_/python) 3.12.16-slim-trixie, Linux amd64 digest `sha256:c0f2c86bffc717a7b42cb53ff6022ff5f51f25f355ef496fca4b06b316e78fcd`. PSF license plus Debian packages in the inventory. Relay supplies its own [PCM resampler and G.711 codec](codec.md). |
| [whisper.cpp](https://github.com/ggml-org/whisper.cpp/tree/v1.9.6) | MIT, v1.9.6. Builds whisper-cli from source for English speech with one CPU thread. Source archive SHA-256 `7ab15dc88022d2425ad94dcffd8abbf1b6d7018089b4e48d6b40780738e0b445`. |
| [llama.cpp](https://github.com/ggml-org/llama.cpp/tree/v1.2.0) | MIT, v1.2.0. Statically linked to the original [one-letter selector](../worker/select.cpp). Source archive SHA-256 `37b7738ab4410424bc0534720c39b9cfd0157f2ee99f971b2428f512c386f895`. Both engine licenses ship under /licenses. |
| Build stage only | Official python 3.12.16-trixie Linux amd64 digest `sha256:389e902ef17f72e4f0675962b09a07e584f26fab3d15f927926cade9dfcfa6c4`, checked against the manifest and bytes. GNU gcc/g++ 14.2.0-19, make 4.4.1-2 and binutils 2.44-3 compile and link. GNU tar 1.35+dfsg-3.1 and gzip 1.13-1+deb13u1 extract the archives. GPL family, including GCC runtime exceptions. Run `dpkg-query -W` in that build image for the full build environment. See /usr/share/doc for package-specific notices. |
| [CMake](https://pypi.org/project/cmake/4.1.2/) | Build only. Wheel 4.1.2 SHA-256 `7587a2b2ce48df1fd68a68657b6c5a711b467c346812e46dfb9cd996cd6e2352`. Apache-2.0 Python wrapper, BSD-3-Clause CMake. No pip dependencies in the runtime stage. |
| [FFmpeg](https://sources.debian.org/src/ffmpeg/) with [Flite](https://sources.debian.org/src/flite/) | Optional spoken fixture test on the development host only. Debian ffmpeg 7:7.1.5-0+deb13u1 (GPL/LGPL mix), libflite1 2.2-7 (permissive CMU license and separate voice notices). Never installed by Relay. |

The native build emitted a GCC `-Wnonnull` warning in llama.cpp’s `llama-quant.cpp` quantization code during an inlined standard library copy. The selector loads an already quantized model and never requests quantization. The dependency warning remains untriaged. Recheck it when updating pins.

## Preparing the weights explicitly

Use a trusted private development machine with Python 3.12. This is the **only model download step**. It requires HTTPS access to the official Hugging Face repositories and their artifact hosts. No token, cloud API or custom model code is used. Do not run it on a path shared with media or inside the project. Use a new destination inside a private parent. If the metadata request is blocked or the license, size or hash cannot be independently checked, stop here. Never disable verification.

| Option | Expected upstream artifact and license to verify | Purpose |
| --- | --- | --- |
| tiny.en | [ggerganov/whisper.cpp](https://huggingface.co/ggerganov/whisper.cpp), ggml-tiny.en.bin, MIT | First CPU trial. Project tables estimate 75 MiB. |
| base.en | Same publisher, ggml-base.en.bin, MIT | Compare accuracy and runtime. Project tables estimate 142 MiB. |
| qwen | [Qwen/Qwen2.5-1.5B-Instruct-GGUF](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF), qwen2.5-1.5b-instruct-q4_k_m.gguf, expected Apache-2.0 | Four-bit CPU candidate for picking supported excerpts. Reserve at least 2 GiB of extra disk headroom and check actual size before accepting. |

1. Read the [Whisper model card](https://github.com/openai/whisper/blob/main/model-card.md), especially Performance and Limitations. Hallucination, repetition, accent sensitivity and number errors are real risks. Check the model pages above, including licenses for the precise files and your intended use. The listed licenses are expectations pending review of the actual revisions.
2. From the project, choose the models. For speech only use `python3.12 -m worker.prepare "$HOME/relay-models-v1" tiny.en`. To prepare all three in one new directory instead, run the command below.
3. Review the displayed repository, immutable commit revision, filename, license, exact byte size and SHA-256 against each publisher's file page at that commit. The tool requests repository metadata and then metadata for the exact returned revision, including LFS details. Both publisher responses must explicitly declare the expected `cardData.license` (`mit` or `apache-2.0`). A missing, blank, mismatched or ambiguous declaration stops preparation before approval or download. Some repositories may therefore remain unavailable. Leave them disabled until the publisher supplies verifiable information. A digest from the same origin cannot protect against a compromised publisher. Type VERIFY only after checking the pins.
4. The downloader fixes each request to the reviewed revision. It checks the streamed length and SHA-256 before installing the complete directory. Only the approved model files and private verified.json lock belong there. Preserve the lock offline with your software version. Treat the lock as a trust anchor. A party able to replace both weights and lock can bypass the local integrity check.
5. Run the spoken test on a development machine before putting the files on the NAS. Transfer only the prepared folder to a new mode-specific path. Check file sizes and hashes again after transfer. Ensure directory mode 0700, files 0600, with the worker's mapped UID and GID (18765 on a standard rootful install). Use a separate copy for each mode. Do not grant the worker write access to the mount.

```sh
python3.12 -m worker.prepare "$HOME/relay-models-v1" tiny.en base.en qwen
```

At startup each worker verifies the fixed filename, regular file, private owner, mode, link count, size and SHA-256. It tracks the file identity while running. A malformed or absent lock makes the worker unavailable. A file that fails verification is omitted. Never replace files in place. Stop the optional stack, prepare a new directory, update the respective AI configuration and restart. Revert to the prior reviewed folder and image to roll back. The recorder and WAVs do not depend on either model folder.

## Separate spoken test

Run the following checks from the project on Linux amd64 with Python 3.12, FFmpeg and its Flite filter. They use synthetic audio only and need no model files or Docker.

```sh
python3.12 -m unittest tests.test_worker tests.test_selector_integrity tests.test_jobs tests.test_benchmark_models -v
python3.12 -m worker.smoke
python3.12 -m tools.benchmark_models
```

The smoke test checks duration and sample alignment for eight generated clips. After an 8 kHz PCMU round trip, Relay's PCM codec performs 2× linear interpolation and repeats the last sample. Every original sample stays at its even index. Upsampling adds no radio detail. The default benchmark prints the fixture hashes and lists all models as skipped.

For real comparisons follow the [offline evaluation guide](model-evaluation.md). The tool requires a verified folder and the isolated worker with enforced resource limits. Running arbitrary native binaries directly from the smoke tool is no longer supported. A summary selection outside the submitted batch or a result with more than one choice now fails validation. The worker passes the validated candidate count separately to the native selector. It scores X and just the available letters A through P for the batch. With one quote it can score only X and A. Engine revision `relay3` gives regenerated selections new cache keys and changes the native command line. Rebuild both app and worker together. Review and explicitly regenerate historical reports when needed. Only the explicit X response counts as abstaining. Even a valid index can be unsafe. Review the selection and the separate trusted excerpt check before enabling summaries.

## Running and removing the demo worker

Complete the [base deployment steps](deployment.md) for demo first, including owner setup and network checks. Stop only Relay before changing its mounts. Prepare .env.demo.ai from .env.demo.ai.example and set three distinct 0700 paths for inbox, results and models. The first two must be empty on initial setup. Apply independent filesystem quotas to inbox and results before starting. For an unavailable-model check, a private empty models directory is sufficient. Do not enable processing until the verified weights and clear-only authorization are in place.

```sh
python3 tools/deploy.py demo --ai check
python3 tools/deploy.py demo --ai build
python3 tools/deploy.py demo --ai up
python3 tools/deploy.py demo --ai ps
```

Use the owner's controls to select on-demand speech first. Monitor resource use and backlog. To remove the worker, pause or cancel processing, turn off both features and return to the base configuration. Keep the private storage and backup directories intact.

```sh
python3 tools/deploy.py demo --ai down
python3 tools/deploy.py demo up
```

## Isolation and limits

- A separate worker runs without networking, credentials or the archive. Its three mounts are a read-only inbox, read-only models and dedicated writable results. Temporary files use the 64 MiB tmpfs. The overlay requests one CPU, low shares, 2 GiB memory including the swap limit and 80 tasks. The [development kernel](container-tests.md) exposed only parent limits. The launcher checks the driver and probes both services. Each service also checks its own [cgroup v2 limits](container-tests.md) on every AI startup. Verify the actual limits as described in [deployment](deployment.md) before enabling jobs. CPU support, actual RAM, thermal effects and competition with Jellyfin remain untested on the NAS.
- One native child runs at a time with one compute thread, positive niceness and a 180-second execution limit. Job removal terminates the child at the next poll. The same child's model never needs to coexist with the other model. An error returns no text. Model output, job data and audio stay out of command arguments and diagnostics.
- Readiness expires after 60 seconds. Each attempt binds a random token, mode, source, revision, kind, model and weight SHA-256. The worker and app parse bounded JSON and the app validates every returned timestamp or selection. Speech output uses seconds within the WAV. Silence returns no text. An empty recognition becomes unintelligible. An incorrect plausible transcription can still pass. Listen to the source.
- Daily processing submits up to 16 excerpts of up to 256 UTF-8 bytes each. The selector treats transcript text as ordinary tokens, including apparent instructions. The fixed prompt alone can introduce chat role tokens. Following the [structured-output principle](https://github.com/ggml-org/llama.cpp/blob/v1.2.0/grammars/README.md), a single constrained choice can nominate one excerpt or none per batch. No generated prose, dates, labels, SQL, paths or URLs come from this selector. The application independently checks references and filters displayed content. Selection can still be biased by prompt injection and sensitive information can escape redaction. Keep these listening aids private.
- The worker reports elapsed time and the lifetime peak native-child RSS. Use container monitoring for current total memory. Record backlog growth, model storage, CPU, peak memory, recorder drops, available disk and Jellyfin playback alongside a recorder-only baseline. Stop processing if the queue grows without bound, media suffers or capacity approaches the reserve. Backups and snapshots can retain deleted private text. Secure them separately.

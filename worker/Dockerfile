FROM python:3.12.16-trixie@sha256:389e902ef17f72e4f0675962b09a07e584f26fab3d15f927926cade9dfcfa6c4 AS build
WORKDIR /build
COPY worker/build.lock .
RUN --mount=type=secret,id=ca,target=/etc/ssl/certs/ca-certificates.crt python -m pip install --no-cache-dir --disable-pip-version-check --only-binary=:all: --no-deps --require-hashes -r build.lock
ADD --checksum=sha256:7ab15dc88022d2425ad94dcffd8abbf1b6d7018089b4e48d6b40780738e0b445 https://codeload.github.com/ggml-org/whisper.cpp/tar.gz/refs/tags/v1.9.6 whisper.tgz
ADD --checksum=sha256:37b7738ab4410424bc0534720c39b9cfd0157f2ee99f971b2428f512c386f895 https://codeload.github.com/ggml-org/llama.cpp/tar.gz/refs/tags/v1.2.0 llama.tgz
COPY worker/build.sh worker/select.cpp .
RUN --network=none tar xzf whisper.tgz && tar xzf llama.tgz && sh build.sh

FROM python:3.12.16-slim-trixie@sha256:c0f2c86bffc717a7b42cb53ff6022ff5f51f25f355ef496fca4b06b316e78fcd
WORKDIR /app
COPY --chmod=0555 --from=build /build/whisper.cpp-1.9.6/out/bin/whisper-cli /build/relay-select /usr/local/bin/
COPY --chmod=0444 --from=build /build/whisper.cpp-1.9.6/LICENSE /licenses/whisper.cpp
COPY --chmod=0444 --from=build /build/llama.cpp-1.2.0/LICENSE /licenses/llama.cpp
COPY --chmod=0444 radio/__init__.py radio/jobfiles.py radio/contract.py radio/limits.py radio/pcm.py radio/
COPY --chmod=0444 worker/__init__.py worker/run.py worker/weights.py worker/infer.py worker/
# COPY --chmod sets directory modes too. Restore traversal without granting write access.
RUN --network=none chmod 0555 /app/radio /app/worker /licenses
USER 18765:18765
ENV PYTHONDONTWRITEBYTECODE=1
RUN --network=none python -c "import worker.run"
CMD ["python", "-m", "worker.run"]

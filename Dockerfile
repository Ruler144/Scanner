# Official CPython Linux/amd64 manifest. Details in docs/dependencies.md.
FROM python:3.12.16-slim-trixie@sha256:c0f2c86bffc717a7b42cb53ff6022ff5f51f25f355ef496fca4b06b316e78fcd
ENV RADIO_DATA=/data
WORKDIR /app
COPY requirements.lock ./
# Optionally supply a trusted build CA bundle for a TLS-inspecting proxy.
RUN --mount=type=secret,id=ca,target=/etc/ssl/certs/ca-certificates.crt \
    python -m pip --disable-pip-version-check --no-cache-dir install \
        --no-compile --require-hashes --only-binary=:all: -r requirements.lock \
    && python -m pip --disable-pip-version-check check
COPY radio/*.py ./radio/
COPY radio/static/ ./radio/static/
RUN chmod -R a=rX /app \
    && install -d -m 0700 -o 18765 -g 18765 /data
# A new named volume copies the owner and mode of /data. Bind mounts ignore them.
USER 18765:18765
EXPOSE 8080
CMD ["python", "-B", "-u", "-m", "radio", "serve"]

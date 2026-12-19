# Official CPython Linux/amd64 manifest. Details in docs/dependencies.md.
FROM python:3.12.16-slim-trixie@sha256:4a68d3169325c47e1bafbb86425220f03fbdff6f079a419e8d39407183288217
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
RUN chmod -R a=rX /app
USER 18765:18765
EXPOSE 8080
CMD ["python", "-B", "-u", "-m", "radio", "serve"]

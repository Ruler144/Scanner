#!/bin/sh
# Explicit, one-time installation. No registry fallback, login, or hardware access.
set -eu
cd "$(dirname "$0")"
umask 077
if [ ! -d wheels ]; then
  echo "No local wheels. Use the offline bundle or prepare wheels as described in README.md." >&2
  exit 1
fi
if [ -e .venv ] || [ -L .venv ]; then
  echo "A .venv already exists. Use a fresh folder or start the installed demo." >&2
  exit 1
fi
python3.12 -I -m venv .venv
.venv/bin/python -I -m pip --isolated --disable-pip-version-check --no-cache-dir install \
  --no-index --find-links=./wheels --only-binary=:all: --require-hashes -r dev.lock
.venv/bin/python -I -m pip --isolated --disable-pip-version-check check
echo 'Installation complete. Run .venv/bin/python -m radio demo'

#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
umask 077
if [[ "$(id -u)" -eq 0 ]]; then
  printf '%s\n' 'Install Linux Admin Center as a regular user.' >&2
  exit 1
fi
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
printf '%s\n' 'Initialize the local administrator with .venv/bin/python -m web.setup, then run ./run.sh.'

#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
python_bin="${LAC_PYTHON:-.venv/bin/python}"
export PYTHONUNBUFFERED=1
umask 077
if [[ "$(id -u)" -eq 0 ]]; then
  printf '%s\n' 'Run Linux Admin Center as a regular user.' >&2
  exit 1
fi
if [[ ! -x "$python_bin" ]]; then
  printf '%s\n' 'Run ./install.sh or set LAC_PYTHON to a Python executable.' >&2
  exit 1
fi
if ! "$python_bin" -c 'import flask, gunicorn'; then
  printf '%s\n' "Install the web server dependencies for $python_bin. For the default virtual environment, run ./install.sh." >&2
  exit 1
fi
port="$("$python_bin" -c 'from web.settings import port; print(port())')"
"$python_bin" -c 'from core.auth import signing_key; from web.settings import state_directory; raise SystemExit(3 if signing_key(state_directory() / "auth.sqlite3") is None else 0)' || {
  status=$?
  if [[ "$status" -eq 3 ]]; then
    printf '%s\n' "Run $python_bin -m web.setup to configure the local administrator." >&2
    exit 1
  fi
  exit "$status"
}
exec "$python_bin" -m gunicorn --config python:web.gunicorn_config --bind "127.0.0.1:$port" --workers 1 --threads 4 --timeout 180 'web.app:create_app()'

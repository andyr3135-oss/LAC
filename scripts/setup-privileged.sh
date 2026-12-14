#!/usr/bin/env bash
set -euo pipefail

if [[ "$(id -u)" -ne 0 ]]; then
  printf '%s\n' 'Run once from an authorized Ubuntu terminal with sudo.' >&2
  exit 1
fi

apt-get update
apt-get install --no-install-recommends python3-venv git iproute2 procps coreutils libc-bin

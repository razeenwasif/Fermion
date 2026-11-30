#!/usr/bin/env bash
# Full single-host run. Usage: scripts/run_full.sh <label>   e.g. forge or mini
# Plug the Mac in, turn off Low Power Mode, close heavy apps, and let the machine idle first.
set -euo pipefail
cd "$(dirname "$0")/.."
LABEL="${1:?usage: scripts/run_full.sh <label>}"
exec .venv/bin/python -m duetbench run --label "$LABEL" "${@:2}"

#!/usr/bin/env bash
# Set up duet-bench on mini (Apple Silicon Mac mini) or any Apple Silicon Mac.
set -euo pipefail
cd "$(dirname "$0")/.."

command -v uv >/dev/null || { echo "Install uv first: https://docs.astral.sh/uv/getting-started/installation/"; exit 1; }
xcode-select -p >/dev/null 2>&1 || echo "warning: Xcode command line tools missing (needed for cc, git, swift)"

uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[data,ci,ai,mac,cluster]"

for tool in cargo cc make node npm git docker swift xcodebuild rg zstd; do
  command -v "$tool" >/dev/null && echo "✓ $tool" || echo "– $tool missing (benches that need it will skip)"
done
.venv/bin/python -m duetbench sysinfo | head -30

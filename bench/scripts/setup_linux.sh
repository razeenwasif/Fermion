#!/usr/bin/env bash
# Set up duet-bench on forge (Linux + RTX 4090).
# Usage: scripts/setup_linux.sh            (from the repo root)
#        TORCH_INDEX=cu128 scripts/setup_linux.sh   to pick a different CUDA wheel index
set -euo pipefail
cd "$(dirname "$0")/.."

TORCH_INDEX="${TORCH_INDEX:-cu128}"   # match the CUDA version your driver supports: see pytorch.org/get-started

command -v uv >/dev/null || { echo "Install uv first: https://docs.astral.sh/uv/getting-started/installation/"; exit 1; }
command -v nvidia-smi >/dev/null || echo "warning: nvidia-smi not found; GPU benches will skip"

uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python torch torchvision --index-url "https://download.pytorch.org/whl/${TORCH_INDEX}"
uv pip install --python .venv/bin/python -e ".[data,ci,cuda,cluster]"

# Optional: RAPIDS cuDF for the gpu.cudf bench (large download)
#   uv pip install --python .venv/bin/python --extra-index-url=https://pypi.nvidia.com "cudf-cu12"

for tool in cargo cc make node npm git docker swift rg zstd; do
  command -v "$tool" >/dev/null && echo "✓ $tool" || echo "– $tool missing (benches that need it will skip)"
done
.venv/bin/python -m duetbench sysinfo | head -30

<div align="center">

# Fermion

**An open-core distributed training, job scheduling, and local inference control plane for personal and lab ML clusters.**

Turn an NVIDIA desktop, Apple Silicon Macs, and Linux workstations into one unified cluster — with live GPU telemetry, hyperparameter sweeps, zero-dependency experiment tracking, and an OpenAI-compatible local LLM & image gateway.

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![fermion-track: MIT](https://img.shields.io/badge/fermion--track-MIT-2ea44f.svg)](cluster/client/LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-3776ab.svg)](cluster/pyproject.toml)
[![Frontend: React 19](https://img.shields.io/badge/frontend-React%2019%20%C2%B7%20Vite-61dafb.svg)](package.json)
[![Mode: Zero-Cloud Direct](https://img.shields.io/badge/mode-Zero--Cloud%20Direct-8b5cf6.svg)](docs/OPEN_CORE.md)

[Features](#features) •
[Architecture](#architecture) •
[Quickstart](#quickstart) •
[Experiment Tracking](#experiment-tracking-fermion-track) •
[Hardware Benchmarks](#hardware-benchmarks-bench) •
[Comparison](#how-fermion-compares) •
[Open Core](#open-core--pro)

</div>

---

## Why Fermion?

Personal and lab ML setups rarely look like homogeneous cloud racks — you have a CUDA tower under a desk, an Apple Silicon Mac on the shelf, and a laptop in front of you. **Slurm** and **Kubernetes** expect a dedicated cluster ops team, **Ray** leaves you without a zero-setup console or GGUF model serving UI, and **Ollama** only covers single-node text generation.

**Fermion** gives you one lightweight Python coordinator + per-node agent (`nexus-coordinator` & `nexus-agent`) and a fast React console served directly over HTTP + SSE with **zero cloud accounts required**.

---

## Features

- **Heterogeneous Placement & Queueing** — Places CUDA, Apple Silicon (`MPS` / `MLX` unified memory), and CPU jobs across **Linux, macOS, and Windows** with live placement previews before submission, FIFO queueing, time limits, and node pinning.
- **Zero-Cloud Direct Mode** — `nexus-coordinator --ui dist/` serves the full web console directly on `:7420` over HTTP + SSE with `HttpOnly` token sessions and local SQLite persistence (`local_ui.db`). No external DB or auth provider needed.
- **Mission Control & Sweeps** — Stream live logs, progress bars (`DUET_PROGRESS`), and loss curves (`DUET_METRIC`), run grid hyperparameter sweeps with automatic best-trial ranking, overlay runs in **Compare**, and pull artifacts back locally.
- **Local LLM & Image Serving** — Built-in `llama.cpp` GGUF library with single-node and **split-node RPC serving** across heterogeneous machines, an OpenAI-compatible `/llm/v1/chat/completions` gateway (with optional OpenRouter fallback), and a Diffusers `/img/v1` image server.
- **Drop-In `wandb` Replacement (`fermion-track`)** — Pure Python stdlib-only (`>=3.9`), MIT-licensed client (`import fermion_track as wandb`, with `nexus_track` compatibility alias) that streams metrics, artifacts, and media natively inside Fermion runs and writes portable `./fermion-runs/` logs anywhere offline.
- **Agent-Safe Job Tickets** — Issue scoped `request-token` credentials so coding agents and harnesses can request compute via `nexus ask` while humans approve or decline from the console.
- **Built-In Hardware Benchmark Suite (`bench/`)** — 7-category suite (`duetbench`) spanning PyTorch, `llama.cpp`, Triton/CUDA/Metal, Web, Data Science, CI, and multi-node scheduling.
- **Clean Python Plugin Seams** — Extend relays, auth/RBAC, notifiers, and storage via standard `nexus_cluster.*` Python `entry_points` surfaced at `GET /v1/capabilities`.

---

## Architecture

```mermaid
flowchart LR
  UI["Web Console (:7420 SSE) · CLI (nexus) · OpenAI / Img Clients"] -->|"HTTP + Bearer / HttpOnly Cookie"| COORD["nexus-coordinator<br/>Placement · Queue · Gateway (/llm/v1, /img/v1) · SQLite"]
  TRACK["Training Job (fermion-track / DUET_PROGRESS)"] -->|"Live metrics, artifacts & media"| AGENT
  COORD <-->|"Internal HTTP + Token"| A1["nexus-agent (:7421)<br/>CUDA Node (Linux / Windows)"]
  COORD <-->|"Internal HTTP + Token"| A2["nexus-agent (:7421)<br/>Apple Silicon Node (macOS MPS / MLX)"]
  COORD <-->|"Internal HTTP + Token"| A3["nexus-agent (:7421)<br/>CPU Worker Node"]
  COORD -.->|"Optional Python entry_points"| PLUGINS["nexus_cluster.{relays, auth, notifiers, storage}"]
```

| Service / Package | Purpose | Path |
| --- | --- | --- |
| **Coordinator & Agents** | Scheduler, placement engine, Direct UI server, `llama.cpp` / Diffusers gateway, CLI | [`cluster/`](cluster/README.md) |
| **Web Console** | React 19 + Vite + Tailwind 4 UI (`Fleet`, `New Job`, `Mission`, `Sweeps`, `Inference`, `Models`) | [`src/`](src/) |
| **Experiment Tracker** | Zero-dependency MIT tracker with `wandb`-compatible core API | [`cluster/client/`](cluster/client/README.md) |
| **Benchmark Suite** | Heterogeneous GPU / Silicon / CPU / cluster comparison harness (`duetbench`) | [`bench/`](bench/README.md) |
| **Example Job** | Minimal gradient-descent job emitting progress, loss metrics, and outputs | [`examples/hello-duet/`](examples/hello-duet/train.py) |

---

## Quickstart

### 1. Zero-Cloud Direct Mode (Local Coordinator + Web Console)

Requires **Python 3.12+**, [`uv`](https://docs.astral.sh/uv/), and [`bun`](https://bun.sh/) (for building the frontend).

```bash
# 1. Build the standalone web console
bun install && bun run build

# 2. Install the cluster runtime & client
cd cluster
uv venv && uv pip install -e . -e ./client

# 3. Bootstrap tokens & local cluster config, then start the agent + coordinator
.venv/bin/nexus init
.venv/bin/nexus-agent --id local --role head &
.venv/bin/nexus-coordinator --config ~/.duet/cluster.toml --ui ../dist/
```

Open **`http://localhost:7420`** in your browser and sign in with your coordinator token (`~/.duet/token`).

> [!TIP]
> **Frontend hot-reload against a running coordinator:**
> ```bash
> VITE_NEXUS_MODE=direct VITE_COORDINATOR_PROXY=http://localhost:7420 bun run dev
> ```

### 2. Submit Your First Job

```bash
cluster/.venv/bin/nexus run examples/hello-duet -- python train.py --steps 40
cluster/.venv/bin/nexus nodes
```

### 3. Add More Machines (macOS, Linux, or Windows)

```bash
cd cluster
scripts/deploy.sh install <ssh-host>                      # copy backend, create venv, sync token
scripts/deploy.sh agent <ssh-host> <id> worker lavender  # run nexus-agent at login / boot
```

Add the node's `http://<host>:7421` entry to `~/.duet/cluster.toml` on the coordinator host and restart `nexus-coordinator`. See [`cluster/README.md`](cluster/README.md) for systemd, LaunchAgent, and Windows firewall setup.

---

## Experiment Tracking (`fermion-track`)

Zero external dependencies — install standalone (`pip install -e cluster/client`) or use it automatically inside any Fermion job (also importable via the `nexus_track` compatibility alias):

```python
import fermion_track as wandb

wandb.init(project="lora-ft", config={"lr": 3e-4, "batch_size": 16})
for step in range(100):
    wandb.log({"train/loss": 1.0 / (step + 1)}, step=step)

art = wandb.Artifact("checkpoint", type="model")
art.add_file("model.safetensors")
wandb.log_artifact(art)
wandb.finish()
```

Supports `init`, `log`, `config`, `summary`, `define_metric`, `Artifact`, `log_artifact`, `use_artifact`, `Image`, `save`, `alert`, and `finish`.

---

## Hardware Benchmarks (`bench/`)

Because real personal clusters mix discrete CUDA GPUs and unified-memory Apple Silicon, **Fermion includes [`bench/`](bench/README.md)** (`duetbench`) to measure *exactly* where each node wins and validate placement rules.

Measured head-to-head across **112 metrics in 7 categories** on a real two-node setup:

- **CUDA Node:** AMD Ryzen 7 7800X3D (16 threads, 64 GB RAM) + NVIDIA RTX 4090 (Windows 11)
- **Apple Silicon Node:** Apple M6 Mac mini (12 threads, 16 GB unified memory, macOS)

### Category Geometric Means

| Category | Metrics | Ratio (Apple Silicon ÷ CUDA PC) | Fastest Node |
| --- | ---: | ---: | --- |
| **GPU Programming & Data Processing** | 16 | 0.11× | **RTX 4090 PC (9.38×)** |
| **Small Models & Local AI** | 14 | 0.41× | **RTX 4090 PC (2.42×)** |
| **Software Engineering & Mobile Dev** | 12 | 3.69× | **Apple Silicon (3.69×)** |
| **CI & DevOps Scripting** | 16 | 3.38× | **Apple Silicon (3.38×)** |
| **Web & Cloud-Native** | 11 | 2.98× | **Apple Silicon (2.98×)** |
| **Language Compile & Execution** (C, Rust, JS, Python) | 13 | 2.11× | **Apple Silicon (2.11×)** |
| **Data Science Prototyping** (non-LLM) | 30 | 1.70× | **Apple Silicon (1.70×)** |

### Selected Workload Highlights

| Workload | CUDA Node (`RTX 4090 PC`) | Apple Silicon (`M6 Mac mini`) | Speedup |
| --- | ---: | ---: | --- |
| FP16 Matmul (`8192×8192`) | `156.4 TFLOPS` | `18.6 TFLOPS` | **RTX 4090 8.40×** |
| GPT-Small Training | `77,938 tok/s` | `6,589 tok/s` | **RTX 4090 11.83×** |
| ResNet-50 Training | `1,391 img/s` | `74.3 img/s` | **RTX 4090 18.74×** |
| Batched LLM Serving (`batch=32`) | `9,475 tok/s` | `65.8 tok/s` | **RTX 4090 144×** |
| Tiny LLM Decode (`batch=1`) | `319.4 tok/s` | `376.7 tok/s` | **Apple Silicon 1.18×** |
| Host → Device Memory Copy | `26.8 GB/s` (PCIe) | `43.4 GB/s` (Unified) | **Apple Silicon 1.62×** |
| Node.js Clustered HTTP | `54,315 req/s` | `200,479 req/s` | **Apple Silicon 3.69×** |
| Incremental C Build | `0.468 s` | `0.075 s` | **Apple Silicon 6.23×** |

Run the suite on your own machines:

```bash
cd bench && uv venv && uv pip install -e .
.venv/bin/python -m duetbench run --quick --label my-node
```

---

## How Fermion Compares

| Capability | **Fermion** | **Ray** | **Slurm** | **Ollama / vLLM** | **Weights & Biases** |
| --- | :---: | :---: | :---: | :---: | :---: |
| Single-command setup (no Docker/K8s) | Yes | Partial | No | Yes | SaaS / Self-host |
| Mixed CUDA + Apple Silicon + Windows | Yes | Partial | No | Ollama only | Tracker only |
| GPU-aware job queue & grid sweeps | Yes | Via Ray Tune | Queue only | No | Sweeps only |
| Built-in web console & live log/metric SSE | Yes | Dashboard only | No | API / minimal UI | Web UI (no scheduler) |
| Zero-dep `wandb`-compatible tracker | Yes (`fermion-track`) | External | No | No | `wandb` |
| Local GGUF & split-node RPC + OpenAI API | Yes (`/llm/v1`) | Ray Serve | No | Yes (single node / CUDA) | No |
| Agent-safe approval tickets (`request-token`) | Yes | No | No | No | No |
| License | **Apache-2.0 / MIT** | Apache-2.0 | GPL-2.0 | MIT / Apache-2.0 | Proprietary SaaS |

---

## Open Core & Pro

Fermion follows a clean Open Core split ([`docs/OPEN_CORE.md`](docs/OPEN_CORE.md)):

| Capability | **`Fermion`** *(Apache-2.0 / MIT)* | **`Fermion-Pro`** *(Proprietary)* |
| --- | :---: | :---: |
| `nexus-coordinator`, `nexus-agent`, & `nexus` CLI | Included | — |
| Self-hosted Web Console (Zero-Cloud Direct Mode) | Included | — |
| `fermion-track` (`wandb`-compatible stdlib tracker, MIT) | Included | — |
| OpenAI-compatible `/llm/v1` + Diffusers `/img/v1` gateway | Included | — |
| Heterogeneous Benchmark Suite (`bench/`) | Included | — |
| Plugin seams (`nexus_cluster.*` `entry_points` + `/v1/capabilities`) | Included | — |
| Multi-tenant Cloud Relay (remote access behind NAT) | — | Included |
| Native iOS app (Face ID approvals, APNs actions, Live Activities) & Electron installers | — | Included |
| Team RBAC, per-user GPU quotas & signed webhooks | — | Included |

---

## Documentation

- [`docs/OPEN_CORE.md`](docs/OPEN_CORE.md) — Direct Mode architecture, capability flags, and repository split
- [`docs/CONTROL_PLANE.md`](docs/CONTROL_PLANE.md) — Scheduling, placement rules, sweeps, and inference gateway
- [`cluster/README.md`](cluster/README.md) — Deploying the coordinator, adding nodes, and OS service setup
- [`cluster/client/README.md`](cluster/client/README.md) — `fermion-track` API and offline/cluster usage
- [`bench/README.md`](bench/README.md) — Running single-node and multi-node `duetbench` comparisons
- [`docs/DUET_MERGE.md`](docs/DUET_MERGE.md) — History of how Duet merged into Fermion

---

## License

- **`Fermion`** (coordinator, agents, UI, benchmark suite): [Apache License 2.0](LICENSE)
- **`fermion-track`** ([`cluster/client/`](cluster/client/)): [MIT License](cluster/client/LICENSE)

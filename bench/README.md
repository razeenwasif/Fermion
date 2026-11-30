# duet-bench

This suite compares the two Duet nodes:

| Node | Hardware | OS |
| --- | --- | --- |
| **forge** | RTX 4090 · Ryzen 7 7800X3D · 64 GB | Linux |
| **mini** | Apple M6 Mac mini | macOS |

It also measures what you gain by running both machines together. Architecture and context live in `~/RESEARCH_PLAN.md`.

## What it measures

| Category | Benchmarks |
| --- | --- |
| `ai` · Small models & local app intelligence | Image classifiers, BERT-sized encoder and GPT-2-sized decoder on CPU / CUDA / MPS; **Core ML on CPU vs GPU vs Neural Engine** (the only way to reach the ANE); MLX decoder; real LLMs via `llama-bench` |
| `web` · Web & cloud-native | Node.js API req/s (1 process and clustered), TypeScript typecheck/emit, esbuild bundle, Docker no-cache build + container start, JSON/gzip throughput |
| `swe` · Software engineering & mobile | Parallel C build (make -j1 vs -jN), git at 30k files, code search, Swift package builds, iOS Simulator build (mac only), Android Gradle hook |
| `ds` · Data science (non-LLM) | NumPy/BLAS, pandas and Polars ETL, scikit-learn, SciPy (HiGHS LP, sparse solve, stiff ODE), XGBoost (CPU and CUDA) |
| `ci` · CI & DevOps | pytest serial vs xdist, process spawn and startup costs, tar/zstd/SHA-256, grep/awk/sort/sed pipelines, venv + offline installs, compileall/ruff |
| `lang` · Languages | The same nbody, spectral-norm, mandelbrot and binary-trees kernels in Python, NumPy, Rust, C and JS (outputs cross-checked before timing); Rust/C compile speed; Rust multi-thread scaling |
| `gpu` · GPU programming & data processing | Matmul TFLOPS (fp32/tf32/fp16/bf16), memory bandwidth, custom kernels (Triton, CUDA C via CuPy, Metal via MLX), ResNet-50 and GPT training, batched LLM serving, tensor data processing, cuDF vs pandas, FFT and convolutions |
| `cluster` · Together vs alone | The same task queue on forge alone, mini alone and both together: makespan, throughput, speedup and efficiency. Also measures link throughput and RTT. |

Any benchmark whose tool, module or hardware is missing **skips**, with the reason recorded; it never fails the run. So one checkout works on both machines.

## Setup

Run this on each node. It needs [uv](https://docs.astral.sh/uv/).

```bash
git clone <this repo> ~/duet-bench && cd ~/duet-bench
```

On forge, install the CUDA build of torch, CuPy and the Ray extras. Set `TORCH_INDEX` to match your driver (the default is `cu128`):

```bash
scripts/setup_linux.sh
```

On mini, install torch (MPS), Core ML tools and MLX:

```bash
scripts/setup_mac.sh
```

Optional tools are picked up automatically when present: `cargo` (rustup), `node`/`npm`, `docker`, `swift`, `rg`, `zstd` and `llama-bench`.

## Windows nodes

The suite runs natively on Windows 10/11, for example forge while it still boots Windows. Run setup from PowerShell, or with `scripts/remote.sh setup forge` from the MacBook:

```powershell
.\scripts\setup_windows.ps1
```

What changes on Windows:

| Area | On Windows |
| --- | --- |
| Runs unchanged | AI (PyTorch CUDA), web (Node, TypeScript, Docker Desktop), data science, pytest, archives, Rust/C/JS/Python kernels, GPU (CUDA, CuPy) |
| Swapped for a native equivalent | The C build uses LLVM `clang` or MinGW `gcc` instead of `cc` (`winget install LLVM.LLVM`). Text pipelines and process-spawn costs use PowerShell and `cmd.exe` instead of grep/awk/sed and `sh`; results are tagged with the shell used. |
| Skips | Core ML, MLX, iOS builds (macOS only); Triton and cuDF (Linux only); code search unless ripgrep is installed (`winget install BurntSushi.ripgrep.MSVC`) |
| Cluster runs | In `hosts.toml`, set `os = "windows"` for that host. The network test needs an inbound firewall rule: `New-NetFirewallRule -DisplayName duetbench -Direction Inbound -Protocol TCP -LocalPort 5299 -Action Allow` (elevated). |

Windows Defender scans every file the git, build and archive benchmarks create. That is a real cost of working on Windows, so it stays in the results. To measure without it, add the `duet-bench` folder to Defender's exclusions.

## Driving everything from the MacBook

Once SSH aliases `forge` and `mini` work from the MacBook (see `~/.ssh/config`), you never need to sit at the nodes. `remote.sh` detects Windows nodes and drives them through PowerShell.

1. Check each node is reachable and see which tools it has:

   ```bash
   scripts/remote.sh check forge mini
   ```

2. Copy this checkout to `~/duet-bench` on each node. This needs no GitHub access on the nodes.

   ```bash
   scripts/remote.sh sync forge mini
   ```

3. Install the Python environments with the setup scripts:

   ```bash
   scripts/remote.sh setup forge mini
   ```

4. Start a quick smoke run in the background:

   ```bash
   scripts/remote.sh quick forge mini
   ```

5. Watch progress:

   ```bash
   scripts/remote.sh status forge mini
   ```

6. Start the full runs. They are detached and survive the MacBook sleeping.

   ```bash
   scripts/remote.sh full forge mini
   ```

7. Copy the result files back into `results/`:

   ```bash
   scripts/remote.sh fetch forge mini
   ```

## Single-machine runs

First check that everything works on a machine (about 5 minutes):

```bash
.venv/bin/python -m duetbench run --quick --label forge
```

Then do the full run on each node. It takes tens of minutes. For fair results, plug the Mac in, turn Low Power Mode off and let both machines idle first.

```bash
scripts/run_full.sh forge
```

```bash
scripts/run_full.sh mini
```

Then copy both JSON files from `results/` to one machine and compare them. The first file is the baseline:

```bash
.venv/bin/python -m duetbench compare results/forge-full-*.json results/mini-full-*.json --out report.md
```

The report shows a per-category geometric mean and a winner for each metric. Headline rows compare each host's **best device**, for example forge's CUDA against mini's Neural Engine. Same-device rows sit underneath.

Other useful flags:

| Flag | Effect |
| --- | --- |
| `--suite gpu,ai` | Run only those categories |
| `--only lang.kernels,ds.*` | Run only those benchmark ids |
| `--devices cuda,cpu` | Restrict torch devices |
| `list` | Show every benchmark (`python -m duetbench list`) |
| `sysinfo` | Print the host fingerprint stored with each result (`python -m duetbench sysinfo`) |

## Both machines together

1. Copy `hosts.example.toml` to `hosts.toml` and edit it with the SSH names, LAN IPs and slots. Run from forge or the MacBook; SSH keys must already work.

2. Measure the link first. This is what split inference and data movement pay for:

   ```bash
   .venv/bin/python -m duetbench net --a forge --b mini
   ```

3. Run the queue on forge alone, then mini alone, then both together. Each preset is a different mix of work:

   ```bash
   .venv/bin/python -m duetbench cluster --preset mixed --modes each,both
   ```

   ```bash
   .venv/bin/python -m duetbench cluster --preset sweep --modes each,both
   ```

   ```bash
   .venv/bin/python -m duetbench cluster --preset cpu --modes each,both
   ```

The presets:

| Preset | Tasks |
| --- | --- |
| `mixed` | 24 CPU tasks (Monte Carlo, stencil, pandas ETL) + 12 GPU training tasks |
| `sweep` | 16 GPU hyperparameter trials |
| `etl` | 32 pandas shards |
| `cpu` | 36 CPU tasks |

The dispatcher works by greedy work-stealing. Each host gets one worker per CPU slot and per GPU slot, so the faster node takes more tasks. The output reports:

- makespan and tasks/min for each mode;
- the combined speedup over the best single node;
- **efficiency**: combined throughput divided by the sum of the single-node throughputs, where 100% is perfect pooling.

`--backend ray` runs the same tasks on an existing Ray cluster instead. Start each node with `--resources '{"cpu_slot": N, "gpu_slot": 1}'`.

## Layout

```
duetbench/
  core.py          registry, timing (warm-up + median of repeats), runner
  benches/         one module per category
  kernels/         the same algorithms in C, Rust, JS and Python
  models.py        small transformer/encoder models built from plain ops (Core ML friendly)
  cluster/         workload tasks, SSH/Ray dispatcher, network test
  report.py        two-host markdown comparison
scripts/           setup and run helpers
```

## Notes on fairness

- **Problem sizes differ by language family.** The `lang` results are therefore reported as throughput (work per second), not wall time.
- **BLAS differs by OS.** NumPy uses Accelerate on macOS and OpenBLAS (or MKL) on Linux. The library in use is recorded in each result file.
- **Text tools differ by OS.** macOS ships BSD `grep`/`sed`/`awk` and Linux ships GNU versions. The `ci.text_pipeline` result notes which flavour ran.
- **Docker on macOS runs inside a VM.** That overhead is real for development work, so it is kept in the comparison.
- **Model weights are random.** Latency and throughput don't depend on weight values, and this avoids model downloads. The exception is `ai.llama_cpp`, which uses a real GGUF file you provide via `DUETBENCH_GGUF`.

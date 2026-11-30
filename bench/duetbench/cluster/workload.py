"""Self-contained, deterministic tasks that the cluster experiment farms out to nodes.

Each task generates its own data (no transfers), so the experiment measures compute throughput and
scheduling overhead. Link cost is measured separately by ``duetbench net``.
"""
from __future__ import annotations

import time

# kind -> resource slot it occupies
SLOTS = {"noop": "cpu", "mc_pi": "cpu", "stencil": "cpu", "etl_shard": "cpu", "train_small": "gpu", "hpo_trial": "gpu"}

PRESETS = {
    # 24 CPU tasks + 12 GPU tasks: a typical research afternoon
    "mixed": [("mc_pi", 8), ("stencil", 8), ("etl_shard", 8), ("train_small", 12)],
    "sweep": [("hpo_trial", 16)],
    "etl": [("etl_shard", 32)],
    "cpu": [("mc_pi", 12), ("stencil", 12), ("etl_shard", 12)],
}


def tasks_for(preset: str) -> list[tuple[str, int]]:
    if preset not in PRESETS:
        raise SystemExit(f"unknown preset {preset!r}; choose from {', '.join(PRESETS)}")
    out, seed = [], 0
    for kind, count in PRESETS[preset]:
        for _ in range(count):
            out.append((kind, seed))
            seed += 1
    return out


def _mc_pi(seed: int, quick: bool) -> dict:
    import numpy as np
    rng = np.random.default_rng(seed)
    total, inside = (20_000_000 if quick else 300_000_000), 0
    chunk = 5_000_000
    for _ in range(total // chunk):
        x, y = rng.random(chunk), rng.random(chunk)
        inside += int(np.count_nonzero(x * x + y * y <= 1.0))
    return {"pi": 4 * inside / total}


def _stencil(seed: int, quick: bool) -> dict:
    import numpy as np
    n, steps = (600, 100) if quick else (2000, 400)
    u = np.random.default_rng(seed).random((n, n))
    for _ in range(steps):
        u[1:-1, 1:-1] += 0.2 * (u[2:, 1:-1] + u[:-2, 1:-1] + u[1:-1, 2:] + u[1:-1, :-2] - 4 * u[1:-1, 1:-1])
    return {"mean": float(u.mean())}


def _etl_shard(seed: int, quick: bool) -> dict:
    import numpy as np
    import pandas as pd
    rng = np.random.default_rng(seed)
    n = 400_000 if quick else 6_000_000
    df = pd.DataFrame({"k": rng.integers(0, 50_000, n), "v": rng.random(n), "c": rng.integers(0, 12, n)})
    dim = pd.DataFrame({"k": np.arange(50_000), "w": rng.random(50_000)})
    out = df.merge(dim, on="k").assign(x=lambda d: d.v * d.w).groupby(["c", "k"])["x"].agg(["sum", "mean"])
    out = out.sort_values("sum", ascending=False)
    return {"rows": int(len(out))}


def _device(prefer: str | None):
    import torch
    if prefer:
        return prefer
    if torch.cuda.is_available():
        return "cuda"
    if torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def _train(seed: int, quick: bool, device: str | None, hpo: bool) -> dict:
    import torch
    torch.manual_seed(seed)
    dev = _device(device)
    width = [256, 512, 1024, 2048][seed % 4] if hpo else 1024
    lr = [1e-3, 3e-3, 1e-2, 3e-4][(seed // 4) % 4] if hpo else 1e-3
    model = torch.nn.Sequential(
        torch.nn.Conv2d(3, 64, 3, padding=1), torch.nn.ReLU(), torch.nn.MaxPool2d(2),
        torch.nn.Conv2d(64, 128, 3, padding=1), torch.nn.ReLU(), torch.nn.MaxPool2d(2),
        torch.nn.Flatten(), torch.nn.Linear(128 * 8 * 8, width), torch.nn.ReLU(), torch.nn.Linear(width, 10),
    ).to(dev)
    opt = torch.optim.AdamW(model.parameters(), lr=lr)
    x = torch.randn(512, 3, 32, 32, device=dev)
    y = torch.randint(0, 10, (512,), device=dev)
    steps = 40 if quick else 600
    for _ in range(steps):
        opt.zero_grad(set_to_none=True)
        loss = torch.nn.functional.cross_entropy(model(x), y)
        loss.backward()
        opt.step()
    return {"loss": float(loss.item()), "device": dev, "width": width, "lr": lr}


def run_task(kind: str, seed: int, *, quick: bool = False, device: str | None = None) -> dict:
    t0 = time.perf_counter()
    if kind == "noop":
        import numpy  # noqa: F401  (warm imports and the ssh connection)
        try:
            import torch  # noqa: F401
        except ImportError:
            pass
        result = {}
    elif kind == "mc_pi":
        result = _mc_pi(seed, quick)
    elif kind == "stencil":
        result = _stencil(seed, quick)
    elif kind == "etl_shard":
        result = _etl_shard(seed, quick)
    elif kind in ("train_small", "hpo_trial"):
        result = _train(seed, quick, device, hpo=kind == "hpo_trial")
    else:
        raise SystemExit(f"unknown task kind {kind!r}")
    return {"kind": kind, "seed": seed, "seconds": round(time.perf_counter() - t0, 4), **result}

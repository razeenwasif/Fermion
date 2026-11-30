"""Fit y = 3x + 2 by gradient descent. Shows the three things a Duet job can report:

  DUET_PROGRESS <done>/<total>   drives the progress bar
  DUET_METRIC <name>=<value>     drives the inspector's sparkline
  $DUET_OUTPUT_DIR               files written here can be pulled back to ~/Runs on the Mac
"""
import argparse
import json
import os
import platform
import time
from pathlib import Path

import numpy as np

p = argparse.ArgumentParser()
p.add_argument("--steps", type=int, default=40)
p.add_argument("--lr", type=float, default=0.1)
p.add_argument("--sleep", type=float, default=0.25, help="seconds per step, so there is something to watch")
args = p.parse_args()

rng = np.random.default_rng(0)
x = rng.uniform(-1, 1, 512)
y = 3 * x + 2 + rng.normal(0, 0.1, x.size)
w = b = 0.0
print(f"hello from {platform.node()} · {platform.system()} {platform.machine()} · numpy {np.__version__}", flush=True)
for step in range(1, args.steps + 1):
    err = w * x + b - y
    w -= args.lr * 2 * np.mean(err * x)
    b -= args.lr * 2 * np.mean(err)
    loss = float(np.mean(err**2))
    print(f"step {step:3d}  loss {loss:.5f}  w {w:.3f}  b {b:.3f}")
    print(f"DUET_PROGRESS {step}/{args.steps}")
    print(f"DUET_METRIC loss={loss:.6f}", flush=True)
    time.sleep(args.sleep)

out = Path(os.environ.get("DUET_OUTPUT_DIR", "."))
(out / "fit.json").write_text(json.dumps({"w": w, "b": b, "loss": loss, "lr": args.lr, "host": platform.node()}, indent=2))
print(f"wrote {out / 'fit.json'}")

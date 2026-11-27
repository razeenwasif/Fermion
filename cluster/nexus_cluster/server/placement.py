"""Where a job runs, and when. The same rules as DuetKit's PlacementAdvisor (RESEARCH_PLAN.md §2.3), applied
to what the scheduler has actually committed. The Lab Engineer's VERDICT.md will replace the feasibility
and ETA maths; keep this pure so it is easy to swap."""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from ..models import JobSpec, NodeInfo, Placement

SYSTEM_RAM_GB = 4.0     # what a node keeps for its OS, its agent and (on atlas) the coordinator


@dataclass
class Reservation:
    """Resources promised to running jobs on one node."""
    gpu_gb: float = 0.0
    cpus: int = 0
    ram_gb: float = 0.0
    jobs: list[tuple[str, float | None]] = field(default_factory=list)   # (name, expected end or None)

    def add(self, name: str, gpu_gb: float, cpus: int, ends_at: float | None, ram_gb: float = 0.0) -> None:
        self.gpu_gb += gpu_gb
        self.cpus += cpus
        self.ram_gb += ram_gb
        self.jobs.append((name, ends_at))


def fmt_gb(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else f"{v:.1f}"


def title(node: NodeInfo) -> str:
    chip = node.hardware.split("·")[0].strip()
    return f"{node.name} · {chip}" if chip else node.name


def ram_limit(n: NodeInfo) -> float:
    """RAM jobs may hold on a node. Apple GPU memory is the same RAM, so what macOS lets the GPU wire always counts."""
    return max(n.ram_gb - SYSTEM_RAM_GB, n.gpu_memory_gb if n.accelerator == "appleGPU" else 0.0, 0.0)


def place(spec: JobSpec, nodes: list[NodeInfo], reserved: dict[str, Reservation],
          now: float | None = None, only: str | None = None) -> Placement:
    """`only` pins the job to one node (serving jobs go where the model is). A laptop only runs what is pinned to it."""
    now = now or time.time()
    if only:
        nodes = [n for n in nodes if n.id == only]
    else:
        nodes = [n for n in nodes if not n.portable] or nodes
    accel = spec.accelerator
    if accel == "cpu":
        kind, candidates = "", [n for n in nodes if n.cpu_threads > 0]
    elif accel == "cuda":
        kind, candidates = "CUDA", [n for n in nodes if n.accelerator == "cuda"]
    elif accel == "appleGPU":
        kind, candidates = "Apple GPU", [n for n in nodes if n.accelerator == "appleGPU"]
    else:
        kind, candidates = "GPU", [n for n in nodes if n.accelerator != "none"]
    if not candidates:
        return Placement(node_id=None, title="No node", start="never",
                         reason=f"No {kind + ' ' if kind else ''}node is set up in this cluster.")

    gpu = spec.gpu_memory_gb if accel != "cpu" else 0.0

    def ram_need(n: NodeInfo) -> float:
        return spec.memory_gb + (gpu if n.accelerator == "appleGPU" else 0.0)

    capable = [n for n in candidates
               if gpu <= n.gpu_memory_gb + 1e-9 and spec.cpus <= n.cpu_threads and ram_need(n) <= ram_limit(n) + 1e-9]
    if not capable:
        closest = max(candidates, key=lambda n: n.gpu_memory_gb)
        if spec.cpus > closest.cpu_threads:
            reason = f"{closest.name} has {closest.cpu_threads} CPU threads, fewer than the {spec.cpus} requested."
        elif gpu <= closest.gpu_memory_gb + 1e-9:
            reason = (f"{closest.name} can give jobs {fmt_gb(ram_limit(closest))} GB of RAM, less than the "
                      f"{fmt_gb(ram_need(closest))} GB this one needs.")
        elif closest.accelerator == "appleGPU":
            reason = (f"By default macOS lets the GPU use about {fmt_gb(closest.gpu_memory_gb)} GB of "
                      f"{closest.name}’s memory. Lower GPU memory to {int(closest.gpu_memory_gb)} GB or less, "
                      "or choose NVIDIA CUDA.")
        else:
            reason = (f"{closest.name} has {fmt_gb(closest.gpu_memory_gb)} GB of GPU memory, less than the "
                      f"{fmt_gb(gpu)} GB requested.")
        return Placement(node_id=closest.id, title=title(closest), start="never", reason=reason)

    online = [n for n in capable if n.online]
    if not online:
        n = capable[0]
        return Placement(node_id=n.id, title=title(n), start="queued",
                         reason=f"{n.name} is offline. The job waits until it is back.")

    def fits_now(n: NodeInfo) -> bool:
        r = reserved.get(n.id, Reservation())
        ram_used = r.ram_gb + (r.gpu_gb if n.accelerator == "appleGPU" else 0.0)
        return (gpu <= n.gpu_memory_gb - r.gpu_gb + 1e-9 and spec.cpus <= n.cpu_threads - r.cpus
                and ram_need(n) <= ram_limit(n) - ram_used + 1e-9)

    def wait(n: NodeInfo) -> float | None:
        """Seconds until the node's running jobs end, if every one of them has a time limit."""
        ends = [e for _, e in reserved.get(n.id, Reservation()).jobs]
        if not ends or any(e is None for e in ends):
            return None
        return max(0.0, min(ends) - now)

    def idle(n: NodeInfo) -> int:
        return n.cpu_threads - reserved.get(n.id, Reservation()).cpus

    def rank(n: NodeInfo):
        w = wait(n)
        cpu_job = accel == "cpu"
        return (not fits_now(n), cpu_job and not n.cpu_first, float("inf") if w is None else w,
                -idle(n) if cpu_job else 0, n.accelerator != "cuda")   # ties go to CUDA, faster for PyTorch

    best = min(online, key=rank)
    first = next((n for n in candidates if n.cpu_first), None)
    if accel == "cpu" and best.cpu_first:
        reason = f"{best.name} is the first choice for CPU jobs."
    elif accel == "cpu" and first:
        reason = f"{first.name}, the first choice for CPU jobs, can't take this now, so it goes to {best.name}."
    elif accel == "cpu":
        reason = f"{best.name} has the most idle CPU. CPU-only training will be far slower than on a GPU."
    elif len(candidates) == 1:
        reason = f"{best.name} is the only {kind} node."
    elif any(gpu > n.gpu_memory_gb for n in candidates if n.id != best.id):
        reason = f"{best.name} is the only node that can hold a {fmt_gb(gpu)} GB GPU request."
    else:
        reason = f"{best.name} can start this soonest."

    if fits_now(best):
        return Placement(node_id=best.id, title=title(best), start="now", reason=reason)
    blockers = [name for name, _ in reserved.get(best.id, Reservation()).jobs]
    if blockers:
        reason += f" It starts when {blockers[0]} finishes" + (f" (or {len(blockers) - 1} more)" if len(blockers) > 1 else "") + "."
    return Placement(node_id=best.id, title=title(best), start="queued", reason=reason, wait_s=wait(best))

"""Benchmark registry, timing helpers and the runner.

Every benchmark is a function ``fn(ctx)`` registered with ``@bench``. It records metrics on the
context; raising ``Skip`` marks it as not applicable on this host (missing tool, no GPU, ...).
"""
from __future__ import annotations

import dataclasses
import importlib
import os
import shutil
import statistics
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Sequence

CATEGORIES: dict[str, str] = {
    "ai": "Small models & local app intelligence",
    "web": "Web & cloud-native development",
    "swe": "Software engineering & mobile app dev",
    "ds": "Data science prototyping & R&D (non-LLM)",
    "ci": "CI & DevOps scripting",
    "lang": "Language compile & execution (Python, Rust, C, JS)",
    "gpu": "GPU programming & GPU data processing",
}


class Skip(Exception):
    """The benchmark does not apply to this host."""


@dataclasses.dataclass
class Metric:
    name: str
    value: float
    unit: str
    higher_is_better: bool
    device: str | None = None
    note: str | None = None

    @property
    def key(self) -> str:
        return f"{self.name}[{self.device}]" if self.device else self.name


@dataclasses.dataclass
class BenchSpec:
    id: str
    category: str
    title: str
    fn: Callable[["Context"], None]
    modules: tuple[str, ...]
    tools: tuple[str, ...]


REGISTRY: dict[str, BenchSpec] = {}


def bench(id: str, title: str, *, modules: Sequence[str] = (), tools: Sequence[str] = ()):
    """Register a benchmark. The category is the id prefix before the first dot."""
    category = id.split(".", 1)[0]
    assert category in CATEGORIES, f"unknown category for {id}"

    def deco(fn: Callable[[Context], None]):
        REGISTRY[id] = BenchSpec(id, category, title, fn, tuple(modules), tuple(tools))
        return fn

    return deco


@dataclasses.dataclass
class Stats:
    median: float
    mean: float
    stdev: float
    min: float
    max: float
    n: int

    @classmethod
    def of(cls, samples: Sequence[float]) -> "Stats":
        s = list(samples)
        return cls(statistics.median(s), statistics.fmean(s), statistics.stdev(s) if len(s) > 1 else 0.0,
                   min(s), max(s), len(s))


class Context:
    def __init__(self, *, quick: bool, workdir: Path, cache_dir: Path, devices: set[str] | None = None,
                 verbose: bool = False):
        self.quick = quick
        self.workdir = workdir
        self.cache_dir = cache_dir
        self.devices = devices
        self.verbose = verbose
        self.metrics: list[Metric] = []
        self.info: dict[str, Any] = {}
        self.bench_id = ""

    # sizing ---------------------------------------------------------------
    def size(self, full, quick):
        return quick if self.quick else full

    @property
    def repeats(self) -> int:
        return 3 if self.quick else 5

    # recording ------------------------------------------------------------
    def record(self, name: str, value: float, unit: str, *, higher: bool, device: str | None = None,
               note: str | None = None) -> None:
        m = Metric(name, float(value), unit, higher, device, note)
        self.metrics.append(m)
        if self.verbose:
            print(f"    {m.key:<48} {value:>14.4g} {unit}", flush=True)

    def record_time(self, name: str, stats: Stats | float, *, device: str | None = None, unit: str = "s") -> None:
        value = stats.median if isinstance(stats, Stats) else stats
        self.record(name, value, unit, higher=False, device=device)

    def note(self, key: str, value: Any) -> None:
        self.info[key] = value

    def log(self, msg: str) -> None:
        if self.verbose:
            print(f"    · {msg}", flush=True)

    # scratch space --------------------------------------------------------
    def tmp(self, name: str = "") -> Path:
        path = self.workdir / self.bench_id.replace(".", "_") / name
        if path.exists():
            rmtree(path)
        path.mkdir(parents=True)
        return path

    def cache(self, name: str) -> Path:
        path = self.cache_dir / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def wants(self, device: str) -> bool:
        return self.devices is None or device.split(":")[0] in self.devices


# helpers ------------------------------------------------------------------

def rmtree(path: Path) -> None:
    """shutil.rmtree that also removes read-only files (git objects on Windows refuse deletion otherwise)."""
    import stat

    def clear_readonly(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)

    shutil.rmtree(path, onexc=clear_readonly)


def need_module(name: str):
    try:
        return importlib.import_module(name)
    except Exception as e:  # ImportError, or a broken native extension
        raise Skip(f"python module '{name}' unavailable ({type(e).__name__})") from None


def need_tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise Skip(f"'{name}' not on PATH")
    return path


def cpu_count() -> int:
    return os.cpu_count() or 1


# platform helpers ------------------------------------------------------------

IS_WINDOWS = sys.platform == "win32"


def exe(path: Path | str) -> str:
    """Executable path with the platform suffix (kernels → kernels.exe on Windows)."""
    p = str(path)
    return p + ".exe" if IS_WINDOWS and not p.lower().endswith(".exe") else p


def c_compiler() -> str:
    """A GCC-compatible C compiler: cc (POSIX), else clang or gcc (Windows: LLVM or MinGW)."""
    for name in ("cc", "clang", "gcc"):
        if shutil.which(name):
            return name
    raise Skip("no C compiler (install LLVM clang or MinGW gcc on Windows)")


def venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")


def measure(fn: Callable[[], Any], *, warmup: int = 1, repeats: int = 5, sync: Callable[[], Any] | None = None,
            setup: Callable[[], Any] | None = None) -> Stats:
    """Time ``fn`` ``repeats`` times after ``warmup`` untimed calls. ``sync`` waits for async GPU work."""
    for _ in range(warmup):
        if setup:
            setup()
        fn()
        if sync:
            sync()
    samples = []
    for _ in range(repeats):
        if setup:
            setup()
        if sync:
            sync()
        t0 = time.perf_counter()
        fn()
        if sync:
            sync()
        samples.append(time.perf_counter() - t0)
    return Stats.of(samples)


def run(cmd: Sequence[str] | str, *, cwd: Path | str | None = None, env: dict[str, str] | None = None,
        timeout: float = 3600, check: bool = True, shell: bool = False, input: str | None = None) -> tuple[float, subprocess.CompletedProcess]:
    """Run a command and return (wall seconds, completed process)."""
    full_env = {**os.environ, **(env or {})}
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, cwd=cwd, env=full_env, timeout=timeout, shell=shell, input=input,
                          capture_output=True, text=True)
    elapsed = time.perf_counter() - t0
    if check and proc.returncode != 0:
        tail = (proc.stderr or proc.stdout)[-1500:]
        raise RuntimeError(f"command failed ({proc.returncode}): {cmd if isinstance(cmd, str) else ' '.join(map(str, cmd))}\n{tail}")
    return elapsed, proc


def time_cmd(cmd: Sequence[str] | str, *, repeats: int = 3, warmup: int = 0, before: Callable[[], Any] | None = None,
             **kw) -> Stats:
    for _ in range(warmup):
        if before:
            before()
        run(cmd, **kw)
    samples = []
    for _ in range(repeats):
        if before:
            before()
        samples.append(run(cmd, **kw)[0])
    return Stats.of(samples)


# runner -------------------------------------------------------------------

def select(suites: Sequence[str] | None, only: Sequence[str] | None, skip: Sequence[str] | None) -> list[BenchSpec]:
    specs = list(REGISTRY.values())
    if only:
        wanted = set(only)
        specs = [s for s in specs if s.id in wanted or any(s.id.startswith(w.rstrip("*")) for w in wanted if w.endswith("*"))]
    elif suites and "all" not in suites:
        specs = [s for s in specs if s.category in suites]
    if skip:
        specs = [s for s in specs if s.id not in set(skip)]
    order = list(CATEGORIES)
    return sorted(specs, key=lambda s: (order.index(s.category), s.id))


def run_benchmarks(specs: Sequence[BenchSpec], ctx: Context) -> list[dict[str, Any]]:
    results = []
    for spec in specs:
        ctx.bench_id, ctx.metrics, ctx.info = spec.id, [], {}
        print(f"▶ {spec.id:<28} {spec.title}", flush=True)
        t0 = time.perf_counter()
        status, reason = "ok", None
        try:
            for module in spec.modules:
                need_module(module)
            for tool in spec.tools:
                need_tool(tool)
            spec.fn(ctx)
            if not ctx.metrics:
                status, reason = "skip", "no applicable devices"
        except Skip as e:
            status, reason = "skip", str(e)
        except Exception as e:  # keep going; one broken bench must not sink the run
            status, reason = "error", f"{type(e).__name__}: {e}"
            if ctx.verbose:
                traceback.print_exc()
        elapsed = time.perf_counter() - t0
        mark = {"ok": "✓", "skip": "–", "error": "✗"}[status]
        print(f"  {mark} {status} in {elapsed:.1f}s" + (f" · {reason.splitlines()[0][:160]}" if reason else ""), flush=True)
        results.append({
            "id": spec.id, "category": spec.category, "title": spec.title, "status": status, "reason": reason,
            "seconds": round(elapsed, 3), "info": ctx.info,
            "metrics": [dataclasses.asdict(m) | {"key": m.key} for m in ctx.metrics],
        })
    return results


def python_exe() -> str:
    return sys.executable

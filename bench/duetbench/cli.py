"""Command line: ``python -m duetbench <command>``."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import platform
import sys
import time
from pathlib import Path

from . import core, sysinfo

ROOT = Path(__file__).resolve().parent.parent


def _load_benches() -> None:
    from . import benches  # noqa: F401  (registers everything)


def cmd_list(args) -> int:
    _load_benches()
    for cat, title in core.CATEGORIES.items():
        if args.category and cat not in args.category:
            continue
        print(f"\n{cat:5} {title}")
        for spec in core.select([cat], None, None):
            req = ", ".join([*spec.modules, *spec.tools])
            print(f"  {spec.id:<28} {spec.title}" + (f"  [{req}]" if req else ""))
    return 0


def cmd_sysinfo(args) -> int:
    print(json.dumps(sysinfo.collect(), indent=2))
    return 0


def cmd_run(args) -> int:
    _load_benches()
    suites = args.suite.split(",") if args.suite else ["all"]
    specs = core.select(suites, args.only.split(",") if args.only else None, args.skip.split(",") if args.skip else None)
    if not specs:
        print("No benchmarks selected. Try: python -m duetbench list", file=sys.stderr)
        return 2
    label = args.label or platform.node().split(".")[0]
    devices = set(args.devices.split(",")) if args.devices else None
    workdir = Path(args.workdir).expanduser() if args.workdir else ROOT / ".work"
    ctx = core.Context(quick=args.quick, workdir=workdir, cache_dir=ROOT / ".cache", devices=devices,
                       verbose=not args.quiet)
    info = sysinfo.collect()
    print(f"duetbench · {label} · {info['cpu']} · {info.get('memory_gb')} GB · "
          f"{'quick' if args.quick else 'full'} mode · {len(specs)} benchmarks\n", flush=True)
    started = time.time()
    _keep_awake()
    mode = "quick" if args.quick else "full"
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    done: dict[str, dict] = {}
    if args.resume:
        # Continue an interrupted run: keep finished benchmarks, redo errors and anything not yet run.
        path = Path(args.resume)
        prev = json.loads(path.read_text())
        if prev["mode"] != mode or prev["label"] != label:
            raise SystemExit(f"{path} is a {prev['mode']} run labelled {prev['label']!r}; resume with the same mode and label")
        done = {r["id"]: r for r in prev["results"] if r["status"] in ("ok", "skip")}
        started_iso = prev["started"]
        print(f"resuming {path.name}: {len(done)} benchmark(s) already finished\n", flush=True)
    else:
        path = out_dir / f"{label}-{mode}-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
        started_iso = dt.datetime.fromtimestamp(started).isoformat(timespec="seconds")

    def save(results: list[dict], complete: bool) -> dict:
        doc = {"schema": 1, "label": label, "mode": mode, "started": started_iso, "complete": complete,
               "seconds": round(time.time() - started, 1), "host": info, "results": results}
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(doc, indent=2))
        tmp.replace(path)  # atomic: a crash never leaves a half-written file
        return doc

    print(f"results → {path} (saved after every benchmark)\n", flush=True)
    results: list[dict] = []
    for spec in specs:
        if spec.id in done:
            results.append(done[spec.id])
            continue
        if args.in_process:
            [result] = core.run_benchmarks([spec], ctx)
        else:
            result = _run_isolated(spec, args, workdir)
        results.append(result)
        save(results, complete=False)
    doc = save(results, complete=True)
    counts = {s: sum(r["status"] == s for r in results) for s in ("ok", "skip", "error")}
    print(f"\n{counts['ok']} ok · {counts['skip']} skipped · {counts['error']} errors · {doc['seconds']}s")
    print(f"results → {path}")
    return 1 if counts["error"] and args.strict else 0


def _keep_awake() -> None:
    """Stop the machine idling to sleep mid-run (a long run with no input looks idle)."""
    import os
    import subprocess
    if core.IS_WINDOWS:
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    elif sys.platform == "darwin" and Path("/usr/bin/caffeinate").exists():
        # caffeinate exits by itself when this process does
        subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())])


def _run_isolated(spec, args, workdir: Path) -> dict:
    """Run one benchmark in a fresh interpreter: a native crash (segfault, OOM kill) cannot sink the
    whole run, and every benchmark starts with clean GPU memory and warm-up state."""
    import subprocess
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
        out = Path(f.name)
    cmd = [sys.executable, "-m", "duetbench", "_one", "--id", spec.id, "--result", str(out), "--workdir", str(workdir)]
    cmd += ["--quick"] if args.quick else []
    cmd += ["--quiet"] if args.quiet else []
    cmd += ["--devices", args.devices] if args.devices else []
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(cmd, timeout=args.timeout, cwd=ROOT)
        code = proc.returncode
    except subprocess.TimeoutExpired:
        code = "timeout"
    try:
        result = json.loads(out.read_text())
    except (OSError, json.JSONDecodeError):
        reason = f"timed out after {args.timeout}s" if code == "timeout" else f"process crashed (exit {code})"
        print(f"  ✗ error · {reason}", flush=True)
        result = {"id": spec.id, "category": spec.category, "title": spec.title, "status": "error", "reason": reason,
                  "seconds": round(time.perf_counter() - t0, 3), "info": {}, "metrics": []}
    finally:
        out.unlink(missing_ok=True)
    return result


def cmd_one(args) -> int:
    _load_benches()
    ctx = core.Context(quick=args.quick, workdir=Path(args.workdir), cache_dir=ROOT / ".cache",
                       devices=set(args.devices.split(",")) if args.devices else None, verbose=not args.quiet)
    [result] = core.run_benchmarks([core.REGISTRY[args.id]], ctx)
    Path(args.result).write_text(json.dumps(result))
    return 0


def cmd_compare(args) -> int:
    from . import report
    docs = [json.loads(Path(p).read_text()) for p in args.results]
    md = report.compare(docs)
    if args.out:
        Path(args.out).write_text(md, encoding="utf-8")
        print(f"report → {args.out}")
    else:
        print(md)
    return 0


def cmd_merge(args) -> int:
    """Replace benchmark entries in a full result file with re-run ones (same host)."""
    base = json.loads(Path(args.base).read_text())
    patch = json.loads(Path(args.patch).read_text())
    if base["host"].get("hostname") != patch["host"].get("hostname"):
        raise SystemExit("refusing to merge results from different hosts")
    if base["mode"] != patch["mode"]:
        raise SystemExit(f"refusing to merge a {patch['mode']} run into a {base['mode']} run")
    new = {r["id"]: r for r in patch["results"]}
    base["results"] = [new.pop(r["id"], r) for r in base["results"]] + list(new.values())
    base.setdefault("merged_from", []).append(Path(args.patch).name)
    Path(args.base).write_text(json.dumps(base, indent=2))
    print(f"merged {len(patch['results'])} result(s) into {args.base}")
    return 0


def cmd_cluster(args) -> int:
    from .cluster import dispatch
    return dispatch.main(args)


def cmd_net(args) -> int:
    from .cluster import net
    return net.main(args)


def cmd_task(args) -> int:
    from .cluster import workload
    print(json.dumps(workload.run_task(args.kind, args.seed, quick=args.quick, device=args.device)))
    return 0


def main(argv: list[str] | None = None) -> int:
    import os
    # Windows consoles and redirected logs default to cp1252; our output uses ▶ ✓ · etc.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    os.environ.setdefault("PYTHONUTF8", "1")          # inherited by benchmark subprocesses
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    p = argparse.ArgumentParser(prog="duetbench", description="forge vs mini hardware comparison suite")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("list", help="list benchmarks")
    s.add_argument("--category", nargs="*")
    s.set_defaults(fn=cmd_list)

    s = sub.add_parser("sysinfo", help="print this host's fingerprint")
    s.set_defaults(fn=cmd_sysinfo)

    s = sub.add_parser("run", help="run benchmarks on this host")
    s.add_argument("--suite", help=f"comma list of categories: {','.join(core.CATEGORIES)} or all")
    s.add_argument("--only", help="comma list of bench ids (prefix* allowed)")
    s.add_argument("--skip", help="comma list of bench ids to skip")
    s.add_argument("--quick", action="store_true", help="small sizes, for smoke tests")
    s.add_argument("--label", help="host label used in result files (default: hostname)")
    s.add_argument("--devices", help="restrict torch devices, e.g. cuda,cpu")
    s.add_argument("--out", default=str(ROOT / "results"))
    s.add_argument("--workdir", help="scratch directory (default: .work in the repo)")
    s.add_argument("--quiet", action="store_true")
    s.add_argument("--strict", action="store_true", help="exit non-zero if any benchmark errors")
    s.add_argument("--timeout", type=float, default=3 * 3600, help="per-benchmark timeout in seconds")
    s.add_argument("--in-process", action="store_true", help="run all benchmarks in this process (no isolation)")
    s.add_argument("--resume", help="continue an interrupted run: path to its (partial) result file")
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("_one", help=argparse.SUPPRESS)
    s.add_argument("--id", required=True)
    s.add_argument("--result", required=True)
    s.add_argument("--workdir", required=True)
    s.add_argument("--quick", action="store_true")
    s.add_argument("--quiet", action="store_true")
    s.add_argument("--devices")
    s.set_defaults(fn=cmd_one)

    s = sub.add_parser("compare", help="compare result files (first is the baseline)")
    s.add_argument("results", nargs="+")
    s.add_argument("--out")
    s.set_defaults(fn=cmd_compare)

    s = sub.add_parser("merge", help="replace entries in a result file with a re-run of some benchmarks")
    s.add_argument("base")
    s.add_argument("patch")
    s.set_defaults(fn=cmd_merge)

    s = sub.add_parser("cluster", help="single-node vs combined throughput experiment")
    s.add_argument("--hosts", default=str(ROOT / "hosts.toml"))
    s.add_argument("--preset", default="mixed", help="mixed | sweep | etl | cpu")
    s.add_argument("--modes", default="each,both",
                   help="comma list of host names, 'each' (every host alone) and/or 'both'")
    s.add_argument("--backend", default="ssh", choices=["ssh", "ray"])
    s.add_argument("--quick", action="store_true")
    s.add_argument("--out", default=str(ROOT / "results" / "cluster"))
    s.set_defaults(fn=cmd_cluster)

    s = sub.add_parser("net", help="measure TCP throughput and RTT between two hosts")
    s.add_argument("--hosts", default=str(ROOT / "hosts.toml"))
    s.add_argument("--a", help="client host name")
    s.add_argument("--b", help="server host name")
    s.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    s.add_argument("--connect", help=argparse.SUPPRESS)
    s.add_argument("--port", type=int, default=5299)
    s.add_argument("--seconds", type=float, default=8)
    s.set_defaults(fn=cmd_net)

    s = sub.add_parser("task", help=argparse.SUPPRESS)
    s.add_argument("--kind", required=True)
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--device")
    s.add_argument("--quick", action="store_true")
    s.set_defaults(fn=cmd_task)

    args = p.parse_args(argv)
    return args.fn(args)

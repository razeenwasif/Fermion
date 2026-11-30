"""Run the same task queue on each node alone and on all nodes together, then compare throughput.

Scheduling is greedy work-stealing: every host gets one worker thread per CPU slot and per GPU slot,
and each worker pulls the next task of its slot type from a shared queue. A faster node therefore
naturally takes more tasks, which is what a real scheduler (Ray, duet-server) would do.

Backends:
  ssh  (default) works today, needs only SSH keys between the coordinator and each node.
  ray  submits the same tasks to an existing Ray cluster started with custom resources
       ``--resources '{"cpu_slot": N, "gpu_slot": 1}'`` on every node.
"""
from __future__ import annotations

import collections
import datetime as dt
import json
import threading
import time
from pathlib import Path

from . import hosts as hostmod
from .workload import SLOTS, tasks_for


def _expand_modes(spec: str, all_hosts: dict[str, hostmod.Host]) -> list[list[str]]:
    modes: list[list[str]] = []
    for part in [p.strip() for p in spec.split(",") if p.strip()]:
        if part == "each":
            modes += [[h] for h in all_hosts]
        elif part in ("both", "all"):
            modes.append(list(all_hosts))
        elif part in all_hosts:
            modes.append([part])
        else:
            raise SystemExit(f"unknown mode/host {part!r}")
    return modes


def _warm(hosts: list[hostmod.Host], quick: bool) -> None:
    """Open SSH control connections and warm imports so they are not billed to the first task."""
    for h in hosts:
        proc = h.run(["task", "--kind", "noop"] + (["--quick"] if quick else []), timeout=300)
        if proc.returncode != 0:
            raise SystemExit(f"[{h.name}] cannot run duetbench: {(proc.stderr or proc.stdout)[-800:]}")


def _run_ssh(hosts: list[hostmod.Host], tasks: list[tuple[str, int]], quick: bool) -> list[dict]:
    queues = {"cpu": collections.deque(), "gpu": collections.deque()}
    for kind, seed in tasks:
        queues[SLOTS[kind]].append((kind, seed))
    lock = threading.Lock()
    records: list[dict] = []
    t_start = time.perf_counter()

    def worker(host: hostmod.Host, slot: str, index: int) -> None:
        while True:
            with lock:
                if not queues[slot]:
                    return
                kind, seed = queues[slot].popleft()
            t0 = time.perf_counter() - t_start
            proc = host.run(["task", "--kind", kind, "--seed", str(seed)] + (["--quick"] if quick else []))
            t1 = time.perf_counter() - t_start
            rec = {"host": host.name, "slot": f"{slot}{index}", "kind": kind, "seed": seed,
                   "start": round(t0, 3), "end": round(t1, 3), "ok": proc.returncode == 0}
            if proc.returncode == 0:
                rec["task"] = json.loads(proc.stdout.strip().splitlines()[-1])
            else:
                rec["error"] = (proc.stderr or proc.stdout)[-600:]
            with lock:
                records.append(rec)

    threads = []
    for h in hosts:
        for slot, count in (("cpu", h.cpu_slots), ("gpu", h.gpu_slots)):
            for i in range(count):
                threads.append(threading.Thread(target=worker, args=(h, slot, i), daemon=True))
    if queues["gpu"] and not any(h.gpu_slots for h in hosts):
        raise SystemExit("preset has GPU tasks but no selected host has gpu slots")
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return records


def _run_ray(hosts: list[hostmod.Host], tasks: list[tuple[str, int]], quick: bool) -> list[dict]:
    import ray
    from ray.util.scheduling_strategies import NodeAffinitySchedulingStrategy

    from .workload import run_task

    ray.init(address="auto", ignore_reinit_error=True, log_to_driver=False)
    by_ip = {n["NodeManagerAddress"]: n["NodeID"] for n in ray.nodes() if n["Alive"]}
    allowed = [by_ip[h.lan_addr] for h in hosts if h.lan_addr in by_ip]
    if len(allowed) != len(hosts):
        raise SystemExit(f"Ray nodes {sorted(by_ip)} do not cover lan_addr of {[h.name for h in hosts]}")
    names = {by_ip[h.lan_addr]: h.name for h in hosts}

    @ray.remote
    def remote(kind: str, seed: int):
        import ray as _ray
        t0 = time.time()
        out = run_task(kind, seed, quick=quick)
        return _ray.get_runtime_context().get_node_id(), t0, time.time(), out

    t_start = time.time()
    # Without per-node pinning Ray would use every node; with one host we pin to it.
    refs = []
    for kind, seed in tasks:
        opts = {"resources": {f"{SLOTS[kind]}_slot": 1}, "num_cpus": 0}
        if len(allowed) == 1:
            opts["scheduling_strategy"] = NodeAffinitySchedulingStrategy(node_id=allowed[0], soft=False)
        refs.append((kind, seed, remote.options(**opts).remote(kind, seed)))
    records = []
    for kind, seed, ref in refs:
        node, t0, t1, out = ray.get(ref)
        records.append({"host": names.get(node, node), "slot": "ray", "kind": kind, "seed": seed,
                        "start": round(t0 - t_start, 3), "end": round(t1 - t_start, 3), "ok": True, "task": out})
    return records


def _summarise(names: list[str], records: list[dict], wall: float, n_tasks: int) -> dict:
    per_host = {}
    for h in names:
        mine = [r for r in records if r["host"] == h]
        per_host[h] = {
            "tasks": len(mine),
            "busy_s": round(sum(r["end"] - r["start"] for r in mine), 2),
            "by_kind": dict(collections.Counter(r["kind"] for r in mine)),
        }
    failed = [r for r in records if not r["ok"]]
    return {"hosts": names, "makespan_s": round(wall, 2), "tasks": n_tasks, "failed": len(failed),
            "throughput_per_min": round(60 * (n_tasks - len(failed)) / wall, 3), "per_host": per_host}


def _markdown(preset: str, quick: bool, summaries: list[dict]) -> str:
    lines = [f"# Cluster experiment · preset `{preset}`{' (quick)' if quick else ''}", "",
             "| Mode | Makespan | Tasks/min | Tasks per host | Failed |", "| --- | ---: | ---: | --- | ---: |"]
    for s in summaries:
        split = ", ".join(f"{h}: {v['tasks']}" for h, v in s["per_host"].items())
        lines.append(f"| {' + '.join(s['hosts'])} | {s['makespan_s']:.1f} s | {s['throughput_per_min']:.2f} | {split} | {s['failed']} |")
    singles = {s["hosts"][0]: s for s in summaries if len(s["hosts"]) == 1}
    combined = [s for s in summaries if len(s["hosts"]) > 1]
    if singles and combined:
        best_name, best = max(singles.items(), key=lambda kv: kv[1]["throughput_per_min"])
        ideal = sum(s["throughput_per_min"] for s in singles.values())
        for c in combined:
            if not all(h in singles for h in c["hosts"]):
                continue
            speed = c["throughput_per_min"] / best["throughput_per_min"]
            eff = c["throughput_per_min"] / ideal if ideal else 0
            lines += ["", f"**{' + '.join(c['hosts'])}**: {speed:.2f}× the throughput of {best_name} alone; "
                          f"{eff:.0%} of the ideal (sum of single-node throughputs)."]
            c["speedup_vs_best_single"] = round(speed, 3)
            c["efficiency_vs_ideal"] = round(eff, 3)
    return "\n".join(lines) + "\n"


def main(args) -> int:
    all_hosts = hostmod.load(args.hosts)
    modes = _expand_modes(args.modes, all_hosts)
    tasks = tasks_for(args.preset)
    print(f"preset {args.preset}: {len(tasks)} tasks · modes: {[' + '.join(m) for m in modes]} · backend {args.backend}")
    used = {h for m in modes for h in m}
    if args.backend == "ssh":
        print("warming up hosts…", flush=True)
        _warm([all_hosts[h] for h in used], args.quick)
    summaries, raw = [], {}
    for mode in modes:
        hosts = [all_hosts[h] for h in mode]
        if args.backend == "ssh" and not any(h.gpu_slots for h in hosts) and any(SLOTS[k] == "gpu" for k, _ in tasks):
            print(f"  skip {' + '.join(mode)}: GPU tasks but no gpu slots")
            continue
        print(f"▶ {' + '.join(mode)}", flush=True)
        t0 = time.perf_counter()
        records = (_run_ssh if args.backend == "ssh" else _run_ray)(hosts, tasks, args.quick)
        wall = time.perf_counter() - t0
        s = _summarise(mode, records, wall, len(tasks))
        summaries.append(s)
        raw[" + ".join(mode)] = records
        print(f"  makespan {s['makespan_s']:.1f}s · {s['throughput_per_min']:.2f} tasks/min · "
              + ", ".join(f"{h}: {v['tasks']}" for h, v in s["per_host"].items())
              + (f" · {s['failed']} FAILED" if s["failed"] else ""), flush=True)
        for r in records:
            if not r["ok"]:
                print(f"    ✗ {r['host']} {r['kind']}#{r['seed']}: {r['error'].strip().splitlines()[-1] if r['error'].strip() else '?'}")
    md = _markdown(args.preset, args.quick, summaries)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    base = out / f"cluster-{args.preset}{'-quick' if args.quick else ''}-{stamp}"
    base.with_suffix(".json").write_text(json.dumps({"preset": args.preset, "quick": args.quick, "backend": args.backend,
                                                     "summaries": summaries, "records": raw}, indent=2))
    base.with_suffix(".md").write_text(md, encoding="utf-8")
    print("\n" + md + f"\nresults → {base}.json / .md")
    return 0

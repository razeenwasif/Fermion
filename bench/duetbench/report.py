"""Turn two result files into a side-by-side markdown report.

Headline numbers compare each host's *best device* per metric (e.g. forge's CUDA vs mini's Neural
Engine), because that is what you would actually use. Per-device rows follow underneath, for metrics
both hosts ran on the same kind of device (CPU vs CPU, GPU vs GPU).
"""
from __future__ import annotations

import math
from collections import defaultdict

from .core import CATEGORIES


def _fmt(v: float) -> str:
    if v == 0:
        return "0"
    if abs(v) >= 1000:
        return f"{v:,.0f}"
    if abs(v) >= 10:
        return f"{v:.1f}"
    return f"{v:.3g}"


def _gpu_like(device: str | None) -> bool:
    return bool(device) and device.split(":")[0] in {"cuda", "mps", "mlx"}


def _index(doc: dict):
    """(bench, metric key) → metric, plus (bench, metric name) → best metric across devices."""
    exact, best = {}, {}
    for r in doc["results"]:
        if r["status"] != "ok":
            continue
        for m in r["metrics"]:
            m = {**m, "category": r["category"]}
            exact[(r["id"], m["key"])] = m
            k = (r["id"], m["name"])
            cur = best.get(k)
            better = cur is None or (m["value"] > cur["value"] if m["higher_is_better"] else m["value"] < cur["value"])
            if better:
                best[k] = m
    return exact, best


def _ratio(a: dict, b: dict) -> float:
    """> 1 means B is better than A."""
    if a["value"] <= 0 or b["value"] <= 0:
        return float("nan")
    return b["value"] / a["value"] if a["higher_is_better"] else a["value"] / b["value"]


def _verdict(r: float, la: str, lb: str) -> str:
    if math.isnan(r):
        return "—"
    if 0.95 <= r <= 1.05:
        return "≈ tie"
    return f"**{lb}** {r:.2f}×" if r > 1 else f"**{la}** {1 / r:.2f}×"


def _host_row(doc: dict) -> str:
    h = doc["host"]
    gpu = ", ".join(g["name"] for g in h.get("nvidia", [])) or (h.get("apple", {}).get("gpu") or "—")
    return f"| {doc['label']} | {h.get('cpu')} | {h.get('logical_cpus')} | {h.get('memory_gb')} GB | {gpu} | {h.get('os')} | {doc['mode']} |"


def compare(docs: list[dict]) -> str:
    if len(docs) != 2:
        raise SystemExit("compare takes exactly two result files: baseline first, then the other host")
    A, B = docs
    la, lb = A["label"], B["label"]
    ea, ba = _index(A)
    eb, bb = _index(B)
    titles = {r["id"]: r["title"] for d in docs for r in d["results"]}

    out = [f"# {la} vs {lb}", "",
           "| Host | CPU | Threads | RAM | GPU | OS | Mode |", "| --- | --- | ---: | ---: | --- | --- | --- |",
           _host_row(A), _host_row(B), "",
           f"Ratios read as “winner × faster”. Headline rows compare each host's best device for that metric.", ""]
    if A["mode"] != B["mode"]:
        out += [f"> ⚠️ {la} ran in {A['mode']} mode and {lb} in {B['mode']} mode: sizes differ, ratios are not meaningful.", ""]

    by_cat: dict[str, list] = defaultdict(list)
    for key in sorted(set(ba) & set(bb)):
        a, b = ba[key], bb[key]
        by_cat[a["category"]].append((key, a, b, _ratio(a, b)))

    # summary table
    out += ["## Summary by category", "", f"| Category | Metrics | Geomean ({lb} ÷ {la}) | Verdict |", "| --- | ---: | ---: | --- |"]
    for cat in CATEGORIES:
        rows = [r for r in by_cat.get(cat, []) if not math.isnan(r[3])]
        if not rows:
            continue
        g = math.exp(sum(math.log(r[3]) for r in rows) / len(rows))
        out.append(f"| {CATEGORIES[cat]} | {len(rows)} | {g:.2f} | {_verdict(g, la, lb)} |")
    out.append("")

    # details
    for cat in CATEGORIES:
        rows = by_cat.get(cat)
        if not rows:
            continue
        out += [f"## {CATEGORIES[cat]}", "", f"| Benchmark | Metric | {la} | {lb} | Unit | Result |", "| --- | --- | ---: | ---: | --- | --- |"]
        for (bench_id, name), a, b, r in rows:
            da = f" ({a['device']})" if a.get("device") else ""
            db = f" ({b['device']})" if b.get("device") else ""
            out.append(f"| {bench_id} | {name} | {_fmt(a['value'])}{da} | {_fmt(b['value'])}{db} | {a['unit']} | {_verdict(r, la, lb)} |")
        same = []
        for (bench_id, key), a in sorted(ea.items()):
            b = eb.get((bench_id, key))
            if b and a["category"] == cat and a.get("device") and (a["device"] == "cpu" or _gpu_like(a["device"])):
                same.append(f"| {bench_id} | {key} | {_fmt(a['value'])} | {_fmt(b['value'])} | {a['unit']} | {_verdict(_ratio(a, b), la, lb)} |")
        if same:
            out += ["", "<details><summary>Same-device rows</summary>", "", f"| Benchmark | Metric | {la} | {lb} | Unit | Result |",
                    "| --- | --- | ---: | ---: | --- | --- |", *same, "", "</details>"]
        out.append("")

    # exclusives and problems
    only_a = sorted({k[0] for k in ba} - {k[0] for k in bb})
    only_b = sorted({k[0] for k in bb} - {k[0] for k in ba})
    if only_a or only_b:
        out += ["## Only measured on one host", ""]
        out += [f"- **{la} only:** {', '.join(only_a)}"] if only_a else []
        out += [f"- **{lb} only:** {', '.join(only_b)}"] if only_b else []
        out.append("")
    issues = [(d["label"], r) for d in docs for r in d["results"] if r["status"] != "ok"]
    if issues:
        out += ["## Skipped or failed", "", "| Host | Benchmark | Status | Reason |", "| --- | --- | --- | --- |"]
        for label, r in issues:
            reason = (r.get("reason") or "").splitlines()[0][:140].replace("|", "/")
            out.append(f"| {label} | {r['id']} | {r['status']} | {reason} |")
        out.append("")
    return "\n".join(out)

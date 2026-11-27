"""Inference: which models the nodes hold, how one would be served (one node or split), and serving it.

Serving is ordinary scheduling: `llama-server` (and, for a split, `rpc-server` on the second node) run as
jobs pinned to their nodes, so a model queues behind GPU work instead of running out of memory.

The memory maths is RESEARCH_PLAN.md §2.5: GGUF weights + an f16 KV cache for the chosen context + compute
buffers. Speeds are provisional (memory bandwidth and FLOPS rules of thumb) until the Lab Engineer's latency
model lands in VERDICT.md.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import secrets
import socket
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import httpx

from ..models import (CatalogModel, InferencePlan, InferenceSnapshot, Job, LayerSpan, MemoryUse, ModelDownload,
                      NodeInfo, NodeModels, ServeRequest, ServingState)
from .jobs import JobError
from .placement import Reservation, fmt_gb

if TYPE_CHECKING:
    from .app import Cluster, NodeState
    from .jobs import Scheduler

LLAMA_PORT = 8080
RPC_PORT = 50052
MODELS_TTL_S = 10
SETTLE_S = 15                # after ready, wait this long before measuring a serve's memory
RECENT_FAILURE_S = 600

# Speed per accelerator (provisional until the LE's refit in VERDICT.md). A token reads the weights it uses
# (CatalogModel.active_gb: a mixture of experts reads only its routed experts) at the GPU's effective bandwidth,
# plus a fixed cost per token. Fitted 2026-10-26 to llama-bench on forge (llama.cpp b11846, flash attention on):
# Qwen3-8B 148.5 and DeepSeek-R1 32B 46.5 tok/s give 795 GB/s and 1.26 ms. That reads gpt-oss 20B 6% high,
# Qwen 3.6 27B 8%, Nemotron 3 Nano 13% and Gemma 4 26B 31% high. Apple: atlas served Qwen3-8B at ~28 tok/s.
DECODE_BANDWIDTH_GBS = {"cuda": 795.0, "appleGPU": 122.0}
DECODE_TOKEN_S = {"cuda": 0.00126, "appleGPU": 0.0}
# Prefill on the active parameters. forge's pp512: ~170-200 TFLOPS-equivalent dense, ~75-120 for MoE; 150 between.
PREFILL_FLOPS = {"cuda": 150e12, "appleGPU": 3e12}
BYTES_PER_PARAM = {"F32": 4, "F16": 2, "BF16": 2, "Q8_0": 1.06, "Q6_K": 0.82, "Q5_K_M": 0.71, "Q5_K_S": 0.69,
                   "Q5_0": 0.69, "Q4_K_M": 0.6, "Q4_K_S": 0.57, "Q4_0": 0.56, "IQ4_XS": 0.53, "Q3_K_M": 0.49,
                   "Q2_K": 0.41}
# Per-token cost of llama.cpp's RPC round trips. Measured 2026-10-24: Qwen3-8B split forge (2/3) + mini (1/3) over
# forge's 100 Mb/s link decoded at ~19 tok/s, ~52 ms/token, of which ~18 ms is compute.
SPLIT_TOKEN_OVERHEAD_S = 0.034
PROMPT_TOKENS = 512


SWA_BATCH = 512                      # llama.cpp keeps a sliding-window layer's window plus one batch of tokens


def kv_cache_gb(m: CatalogModel, ctx: int) -> float:
    """The f16 KV cache for `ctx` tokens: per layer group (sliding-window layers only keep their window),
    plus the fixed state of recurrent layers."""
    if m.attention:
        tokens = lambda g: min(ctx, g.window + SWA_BATCH) if g.window else ctx  # noqa: E731
        return sum(g.layers * tokens(g) * g.kv_heads * (g.key_length + g.value_length) * 2 for g in m.attention) / 2**30 + m.state_gb
    if m.layers and m.kv_heads and m.key_length:
        return m.layers * ctx * m.kv_heads * (m.key_length + m.value_length) * 2 / 2**30
    return 0.125 * ctx / 1024          # unknown architecture: about 1 GB per 8k tokens


def compute_buffer_gb(weights_gb: float) -> float:
    return 0.5 + 0.03 * weights_gb


class Inference:
    def __init__(self, cluster: Cluster, scheduler: Scheduler, data_dir: Path | None = None) -> None:
        self.cluster = cluster
        self.scheduler = scheduler
        self.node_models: dict[str, NodeModels] = {}
        # Measured memory a model needs beyond weights + KV cache (compute buffers, recurrent state…), learned from
        # real serves, in case an architecture needs more than the formula allows (none measured so far has).
        self.calibration_path = (data_dir / "inference-calibration.json") if data_dir else None
        self.calibration: dict[str, dict] = {}
        if self.calibration_path and self.calibration_path.exists():
            try:
                self.calibration = json.loads(self.calibration_path.read_text())
            except ValueError:
                self.calibration = {}
        self._measuring: dict | None = None   # the serve being measured: node, model, baseline GPU use, plan sizes
        self.fetched_at = 0.0

    # ── what the nodes hold ───────────────────────────────────────────────
    async def refresh(self, force: bool = False) -> None:
        if not force and time.monotonic() - self.fetched_at < MODELS_TTL_S:
            return
        self.fetched_at = time.monotonic()

        async def one(st: NodeState) -> None:
            try:
                r = await self.cluster._client(st).get(self._url(st, "/v1/models"), timeout=15)
                r.raise_for_status()
                self.node_models[st.cfg.id] = NodeModels.model_validate(r.json())
            except (httpx.HTTPError, ValueError):
                pass                     # keep the last answer from a node that is briefly unreachable
        await asyncio.gather(*(one(st) for st in self.cluster.nodes.values() if st.online))

    def catalog(self) -> list[CatalogModel]:
        merged: dict[str, CatalogModel] = {}
        for node_id, nm in self.node_models.items():
            for m in nm.models:
                if m.id in merged:
                    merged[m.id].nodes.append(node_id)
                else:
                    merged[m.id] = CatalogModel(**m.model_dump(), nodes=[node_id])
        return sorted(merged.values(), key=lambda m: m.name.lower())

    def tool(self, node_id: str, name: str) -> bool:
        nm = self.node_models.get(node_id)
        return bool(nm and nm.tools.get(name))

    # ── plans ─────────────────────────────────────────────────────────────
    def plans(self, model: CatalogModel, ctx: int) -> list[InferencePlan]:
        infos = {n.id: n for n in self.cluster.node_infos()}
        serving_group = {j.id for j in self._serving_jobs()}
        reserved = self._reservations(exclude=serving_group)
        gpu_nodes = [n for n in infos.values() if n.online and n.accelerator in DECODE_BANDWIDTH_GBS]

        def free(n: NodeInfo) -> float:
            cap = n.gpu_memory_gb - reserved.get(n.id, Reservation()).gpu_gb
            st = self.cluster.nodes.get(n.id)
            m = st.metrics if st else None
            if m and m.gpu_memory_total_gb and m.gpu_memory_used_gb is not None and n.accelerator == "cuda":
                # What is really free on the GPU: the desktop and other programs hold some (~1.2 GB on forge).
                # Memory the current serve holds is added back, so its own plans still read as fitting.
                serving = sum(j.gpu_memory_gb for j in self._serving_jobs() if j.node == n.id and j.status == "running")
                cap = min(cap, m.gpu_memory_total_gb - m.gpu_memory_used_gb + serving)
            return max(0.0, cap)

        w, kv = model.size_gb, kv_cache_gb(model, ctx)
        extra = self.extra_gb(model.id, w)
        active = model.active_gb or w                  # read per token; older agents don't report it
        params = active * 2**30 / BYTES_PER_PARAM.get(model.quantization, 0.6)
        plans: list[InferencePlan] = []

        # one node: wherever the file is
        for n in sorted((infos[i] for i in model.nodes if i in infos and infos[i].online and
                         infos[i].accelerator in DECODE_BANDWIDTH_GBS),
                        key=lambda n: n.accelerator != "cuda"):
            need = w + kv + extra
            cap = free(n)
            fits = need <= cap
            tps = 1 / (max(active, 0.1) / DECODE_BANDWIDTH_GBS[n.accelerator] + DECODE_TOKEN_S[n.accelerator])
            ttft = PROMPT_TOKENS * 2 * params / PREFILL_FLOPS[n.accelerator] + 0.05
            rationale = (f"Fits in {n.name}’s {fmt_gb(round(cap, 1))} GB with room for a {ctx // 1024}k context. "
                         "One GPU and no network in the loop, so it is the fastest way to serve it."
                         if fits else
                         f"Needs {fmt_gb(round(need, 1))} GB but {n.name} has {fmt_gb(round(cap, 1))} GB free"
                         + (" (running jobs hold the rest)." if cap < n.gpu_memory_gb - 0.05 else "."))
            plans.append(InferencePlan(
                id=f"single:{n.id}", kind="single", title=f"{n.name} only", quantization=model.quantization,
                weights_gb=w, rationale=rationale, fits=fits, tokens_per_second=round(tps, 1),
                time_to_first_token_s=round(ttft, 2), layers=[LayerSpan(node_id=n.id, first=0, last=max(model.layers - 1, 0))],
                memory=[MemoryUse(node_id=n.id, weights_gb=round(w, 2), kv_cache_gb=round(kv, 2), capacity_gb=round(cap, 2))],
                missing_tools=[] if self.tool(n.id, "llama-server") else [f"llama-server on {n.name}"]))

        # split: the head loads the file and streams layers to rpc-server on the other node
        heads = [infos[i] for i in model.nodes if i in infos and infos[i] in gpu_nodes]
        if heads and len(gpu_nodes) >= 2:
            head = min(heads, key=lambda n: n.accelerator != "cuda")
            worker = next(n for n in gpu_nodes if n.id != head.id)
            caps = {head.id: free(head), worker.id: free(worker)}
            total_cap = sum(caps.values()) or 1.0
            share = {i: c / total_cap for i, c in caps.items()}
            layers = max(model.layers, 1)
            head_layers = max(1, min(layers - 1, round(layers * share[head.id]))) if layers > 1 else 1
            spans = [LayerSpan(node_id=head.id, first=0, last=head_layers - 1),
                     LayerSpan(node_id=worker.id, first=head_layers, last=layers - 1)]
            frac = {head.id: head_layers / layers, worker.id: 1 - head_layers / layers}
            memory = [MemoryUse(node_id=n.id, weights_gb=round(w * frac[n.id], 2), kv_cache_gb=round(kv * frac[n.id], 2),
                                capacity_gb=round(caps[n.id], 2)) for n in (head, worker)]
            fits = all(mu.weights_gb + mu.kv_cache_gb + compute_buffer_gb(mu.weights_gb) <= mu.capacity_gb for mu in memory)
            t = sum(active * frac[n.id] / DECODE_BANDWIDTH_GBS[n.accelerator] for n in (head, worker)) + SPLIT_TOKEN_OVERHEAD_S
            ttft = sum(PROMPT_TOKENS * 2 * params * frac[n.id] / PREFILL_FLOPS[n.accelerator] for n in (head, worker)) + 0.15
            single_fits = any(p.fits for p in plans)
            rationale = (f"Spreads {layers} layers by free memory: {head_layers} on {head.name}, {layers - head_layers} on "
                         f"{worker.name}. Every token crosses the {self.cluster.cfg.interconnect.split(' (')[0]} link, "
                         + ("so only worth it when the model does not fit on one node." if single_fits
                            else "but it is the only way this model fits.")
                         if fits else
                         f"Even split across both nodes it needs more than the "
                         f"{fmt_gb(round(sum(caps.values()), 1))} GB they have free together.")
            missing = ([f"llama-server on {head.name}"] if not self.tool(head.id, "llama-server") else []) + \
                      ([f"rpc-server on {worker.name}"] if not self.tool(worker.id, "rpc-server") else [])
            plans.append(InferencePlan(
                id=f"split:{head.id}+{worker.id}", kind="split", title=f"Split {head.name} + {worker.name}",
                quantization=model.quantization, weights_gb=w, rationale=rationale, fits=fits,
                tokens_per_second=round(1 / t, 1), time_to_first_token_s=round(ttft, 2), layers=spans, memory=memory,
                missing_tools=missing))

        best = max((p for p in plans if p.fits), key=lambda p: (p.kind == "single", p.tokens_per_second), default=None)
        if best:
            best.recommended = True
        return plans

    def extra_gb(self, model_id: str, weights_gb: float) -> float:
        """Memory beyond weights + KV cache: the formula, or what this model measured at, whichever is more."""
        return max(compute_buffer_gb(weights_gb), float(self.calibration.get(model_id, {}).get("extra_gb", 0)))

    def _measure(self, head: Job, st: NodeState | None) -> None:
        """Once a single-node serve has settled, learn how much more than weights + KV cache it really uses."""
        m = self._measuring
        if not m or m["job_id"] != head.id or m.get("done") or not st or not st.metrics or st.metrics.gpu_memory_used_gb is None:
            return
        m.setdefault("ready_at", time.time())
        if time.time() - m["ready_at"] < SETTLE_S:
            return
        m["done"] = True
        extra = st.metrics.gpu_memory_used_gb - m["baseline_gb"] - m["weights_gb"] - m["kv_gb"]
        prev = float(self.calibration.get(m["model"], {}).get("extra_gb", 0))
        if extra > prev + 0.05:                      # only ever grows: a partly offloaded run measures low
            self.calibration[m["model"]] = {"extra_gb": round(extra, 2), "context": m["context"], "node": m["node"],
                                            "measured_at": round(time.time())}
            if self.calibration_path:
                self.calibration_path.write_text(json.dumps(self.calibration, indent=1))

    # ── serving ───────────────────────────────────────────────────────────
    def _serving_jobs(self) -> list[Job]:
        """The model being served (llama-server, and rpc-server for a split); not the image server (images.py)."""
        return [j for j in self.scheduler.store.with_status("queued", "running") if j.kind == "serve" and j.tool != "nexus-diffuse"]

    def _reservations(self, exclude: set[str]) -> dict[str, Reservation]:
        out: dict[str, Reservation] = {}
        for j in self.scheduler.store.with_status("running"):
            if j.node and j.id not in exclude:
                out.setdefault(j.node, Reservation()).add(j.name, j.gpu_memory_gb if j.accelerator != "cpu" else 0, j.cpus, None)
        return out

    async def serving(self) -> ServingState | None:
        jobs = self._serving_jobs()
        if not jobs:
            recent = [j for j in self.scheduler.store.recent(40) if j.kind == "serve" and j.tool != "nexus-diffuse" and j.status == "failed"
                      and (j.finished_at or 0) > time.time() - RECENT_FAILURE_S]
            if not recent:
                return None
            j = recent[0]
            return ServingState(status="failed", model=j.meta.get("model", ""), plan_id=j.meta.get("plan", ""),
                                endpoint="", detail=j.reason, job_ids=[j.id], context=int(j.meta.get("context", 0)))
        head = next((j for j in jobs if j.tool == "llama-server"), None)
        group_failed = [j for j in self.scheduler.store.recent(40)
                        if j.kind == "serve" and j.group == jobs[0].group and j.status == "failed"]
        if group_failed or head is None:
            j = group_failed[0] if group_failed else jobs[0]
            return ServingState(status="failed", model=j.meta.get("model", ""), plan_id=j.meta.get("plan", ""),
                                endpoint="", detail=j.reason or "The serving job stopped", job_ids=[x.id for x in jobs],
                                context=int(j.meta.get("context", 0)))
        st = self.cluster.nodes.get(head.pin_node or "")
        endpoint = f"http://{self.public_host(st)}:{LLAMA_PORT}/v1" if st else ""
        ts = st.info.tailscale_ip if st and st.info else None
        base = dict(model=head.meta.get("model", ""), plan_id=head.meta.get("plan", ""), endpoint=endpoint,
                    endpoint_tailscale=f"http://{ts}:{LLAMA_PORT}/v1" if ts else "",
                    api_key=head.meta.get("api_key", ""), job_ids=[j.id for j in jobs], context=int(head.meta.get("context", 0)))
        waiting = next((j for j in jobs if j.status == "queued"), None)
        if waiting:
            return ServingState(status="queued", detail=waiting.reason, **base)
        url = f"http://{self.reach_host(st)}:{LLAMA_PORT}"
        try:
            r = await self.cluster._client(st).get(f"{url}/health", timeout=1.5)
            ready = r.status_code == 200
        except httpx.HTTPError:
            ready = False
        if ready:
            # Something answers on the port; make sure it is this serve (its key, its model), not a server
            # an earlier agent left running, which would otherwise pass for ready.
            try:
                m = await self.cluster._client(st).get(f"{url}/v1/models", timeout=1.5,
                                                       headers={"Authorization": f"Bearer {base['api_key']}"})
                ours = m.status_code == 200 and any(x.get("id") == base["model"] for x in m.json().get("data", []))
            except (httpx.HTTPError, ValueError):
                ours = False
            if not ours:
                return ServingState(status="loading", **base, detail=(
                    f"Port {LLAMA_PORT} on {head.pin_node} answers, but not as this serve: another server is holding it "
                    f"(one an earlier agent left running?). Stop it, then serve again."))
            self._measure(head, st)
            return ServingState(status="ready", detail=f"Serving {base['model']} on {head.pin_node}", **base)
        return ServingState(status="loading", detail=f"Loading {base['model']} on {head.pin_node}…", **base)

    async def serve(self, req: ServeRequest) -> None:
        if self._serving_jobs():
            raise JobError("A model is already being served. Stop it first.")
        await self.refresh(force=True)
        model = next((m for m in self.catalog() if m.id == req.model), None)
        if model is None:
            raise JobError(f"No node has {req.model}.")
        plan = next((p for p in self.plans(model, req.context) if p.id == req.plan), None)
        if plan is None:
            raise JobError("That plan is not available right now.")
        if not plan.fits:
            raise JobError(plan.rationale)
        if plan.missing_tools:
            raise JobError("llama.cpp is missing: " + ", ".join(plan.missing_tools) + ". Run scripts/deploy.sh llama.")

        infos = {n.id: n for n in self.cluster.node_infos()}
        group = f"serve-{uuid.uuid4().hex[:6]}"
        api_key = secrets.token_urlsafe(18)   # a key for this endpoint only; the cluster token stays private
        meta = {"model": model.id, "plan": plan.id, "context": str(req.context), "api_key": api_key}
        head_id = plan.layers[0].node_id
        args = ["-m", "{models}/" + model.file, "--host", "0.0.0.0", "--port", str(LLAMA_PORT),
                # No -ngl: llama.cpp's --fit (default on) keeps layers in what is really free, so a model that is too big
                # runs partly on the CPU instead of spilling into shared memory, which on Windows stalls it for minutes.
                "-c", str(req.context), "--alias", model.id, "--api-key", api_key,
                # One slot: the plan's memory is for one conversation. llama-server's default (4) gives every slot its own
                # sliding-window cache and recurrent state, which overran forge's 24 GB at long contexts.
                "--parallel", "1"]
        if infos.get(head_id) and infos[head_id].accelerator == "cuda":
            # Explicitly on, not llama.cpp's "auto": on forge it decodes 1-5% and reads prompts 10-20% faster
            # (llama-bench, all six models, 2026-10-26).
            args += ["-fa", "on"]
        now = time.time()

        def job(name: str, node_id: str, tool: str, tool_args: list[str], mem: MemoryUse, after: str | None = None,
                offset: float = 0.0) -> Job:
            n = infos[node_id]
            need = mem.weights_gb + mem.kv_cache_gb + (self.extra_gb(model.id, mem.weights_gb) if plan.kind == "single"
                                                        else compute_buffer_gb(mem.weights_gb))
            return Job(id=f"j-{uuid.uuid4().hex[:8]}", name=name, kind="serve", tool=tool, args=tool_args,
                       command=" ".join([tool, *tool_args]), project=None, project_name="", accelerator=n.accelerator,
                       gpu_memory_gb=round(need, 2), cpus=2, time_limit_hours=None, pull_outputs=False, notify=False,
                       pin_node=node_id, after=after, group=group, meta=meta, created_at=now + offset,
                       reason="Queued for serving")

        mem = {m.node_id: m for m in plan.memory}
        if plan.kind == "single":
            head = job(f"serve {model.id}", head_id, "llama-server", args, mem[head_id])
            st = self.cluster.nodes.get(head_id)
            if st and st.metrics and st.metrics.gpu_memory_used_gb is not None:
                self._measuring = {"job_id": head.id, "node": head_id, "model": model.id, "context": req.context,
                                   "baseline_gb": st.metrics.gpu_memory_used_gb, "weights_gb": mem[head_id].weights_gb,
                                   "kv_gb": mem[head_id].kv_cache_gb}
            self.scheduler.add(head)
            return
        worker_id = plan.layers[1].node_id
        worker_st = self.cluster.nodes[worker_id]
        rpc = job(f"rpc-server for {model.id}", worker_id, "rpc-server", ["-H", "0.0.0.0", "-p", str(RPC_PORT), "-c"], mem[worker_id])
        self.scheduler.add(rpc)
        rpc_addr = f"{self.reach_host(worker_st)}:{RPC_PORT}"
        llama = job(f"serve {model.id}", head_id, "llama-server", [*args, "--rpc", rpc_addr], mem[head_id],
                    after=rpc.id, offset=1e-6)
        llama.meta = {**meta, "wait_for": rpc_addr}
        self.scheduler.add(llama)

    async def stop(self) -> None:
        jobs = sorted(self._serving_jobs(), key=lambda j: j.tool != "llama-server")   # the server before its rpc worker
        for j in jobs:
            await self.scheduler.stop(j.id)

    async def download(self, node_id: str, url: str, into: str | None = None) -> ModelDownload:
        st = self.cluster.nodes.get(node_id)
        if st is None or not st.online:
            raise JobError(f"{node_id} is not online.")
        r = await self.cluster._client(st).post(self._url(st, "/v1/models/download"), json={"url": url, "into": into}, timeout=30)
        if r.status_code == 400:
            raise JobError(r.json().get("detail", "bad request"))
        r.raise_for_status()
        self.fetched_at = 0.0
        return ModelDownload.model_validate(r.json())

    async def delete(self, node_id: str, file: str, into: str | None = None) -> list[str]:
        """Delete a model file on a node: a GGUF, or with `into` one of Diffuse's image models."""
        st = self.cluster.nodes.get(node_id)
        if st is None or not st.online:
            raise JobError(f"{node_id} is not online.")
        if into is None:
            model = next((m for m in self.catalog() if m.file == file and node_id in m.nodes), None)
            if model and any(j.meta.get("model") == model.id and node_id in (j.pin_node, j.node) for j in self._serving_jobs()):
                raise JobError(f"{model.name} is being served from {node_id}. Stop serving it first.")
        elif any(j.tool == "nexus-diffuse" and j.pin_node == node_id
                 for j in self.scheduler.store.with_status("queued", "running")):
            raise JobError(f"Images are being served on {node_id}. Stop them first.")
        r = await self.cluster._client(st).post(self._url(st, "/v1/models/delete"), json={"file": file, "into": into}, timeout=30)
        if r.status_code in (400, 409):
            raise JobError(r.json().get("detail", "it couldn't be deleted"))
        r.raise_for_status()
        self.fetched_at = 0.0
        return r.json().get("deleted", [])

    async def snapshot(self, model_id: str | None, ctx: int) -> InferenceSnapshot:
        await self.refresh()
        catalog = self.catalog()
        serving = await self.serving()
        chosen = (next((m for m in catalog if m.id == model_id), None)
                  or next((m for m in catalog if serving and m.id == serving.model), None)
                  or (catalog[0] if catalog else None))
        if serving and chosen and serving.model == chosen.id and serving.context and not model_id:
            ctx = serving.context
        return InferenceSnapshot(
            models=catalog, model=chosen, context=ctx, plans=self.plans(chosen, ctx) if chosen else [],
            serving=serving, downloads={i: nm.downloads for i, nm in self.node_models.items() if nm.downloads},
            tools={i: nm.tools for i, nm in self.node_models.items()})

    # ── addresses ─────────────────────────────────────────────────────────
    def _url(self, st: NodeState, path: str) -> str:
        return st.cfg.url.rstrip("/") + path

    def reach_host(self, st: NodeState) -> str:
        """The node's address as other nodes see it: an agent configured as 127.0.0.1 is this machine's LAN IP."""
        host = urlparse(st.cfg.url).hostname or ""
        try:
            if ipaddress.ip_address(host).is_loopback:
                return lan_ip([urlparse(o.cfg.url).hostname for o in self.cluster.nodes.values()])
        except ValueError:
            if host == "localhost":
                return lan_ip([urlparse(o.cfg.url).hostname for o in self.cluster.nodes.values()])
        return host

    def public_host(self, st: NodeState) -> str:
        return self.reach_host(st)


def lan_ip(peers: list[str | None]) -> str:
    """This machine's address on the route to a peer (no packet is sent)."""
    for peer in peers:
        if not peer or peer in ("localhost",) or peer.startswith("127."):
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            try:
                s.connect((peer, 9))
                return s.getsockname()[0]
            except OSError:
                continue
    return socket.gethostname()

"""Runs graphs one at a time, first in first out, on a worker thread, and keeps results between runs.

A node's result is cached under its key (type, values, inputs' keys: graph.py), so a node that hasn't changed, and
nothing upstream of it has, reports `cached` and isn't run. Loaded models stay in GPU memory, least recently used
out first when a new one needs the room; everything derived from an evicted model goes with it. Outputs and uploads
are PNG files kept 24 hours.
"""
from __future__ import annotations

import gc
import io
import sys
import json
import logging
import threading
import time
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .context import Ctx
from .errors import Cancelled, classify
from .graph import CATALOGUE, Plan, parse
from .library import Library

log = logging.getLogger("nexus.diffuse")

KEEP_S = 24 * 3600
MAX_RESULTS = 64                       # cached non-model results (embeddings, latents, images)
LOADERS = {"LoadCheckpoint": ("checkpoints", "checkpoint"), "LoadVAE": ("vaes", "vae"), "LoadUpscaler": ("upscalers", "upscaler")}
TERMINAL = {"done", "error", "cancelled"}


@dataclass
class Run:
    id: str
    plan: Plan
    graph: Any                                     # as the client sent it, for the PNGs' proton-flow chunk
    events: list[tuple[str, dict]] = field(default_factory=list)
    state: str = "queued"
    cancel: bool = False
    created: float = field(default_factory=time.time)
    cond: threading.Condition = field(default_factory=threading.Condition)

    def emit(self, kind: str, data: dict) -> None:
        with self.cond:
            self.events.append((kind, data))
            self.cond.notify_all()

    def wait(self, after: int, timeout: float) -> list[tuple[str, dict]]:
        with self.cond:
            if len(self.events) <= after and self.state not in TERMINAL:
                self.cond.wait(timeout)
            return self.events[after:]


class Engine:
    def __init__(self, library: Library, data_dir: Path, nodes: dict[str, Callable] | None = None) -> None:
        self.library = library
        self.images = data_dir / "images"
        self.uploads = data_dir / "uploads"
        for d in (self.images, self.uploads):
            d.mkdir(parents=True, exist_ok=True)
        self._nodes = nodes                         # tests pass stand-ins; otherwise nodes.NODES, imported on first use
        self.queue: deque[Run] = deque()
        self.runs: dict[str, Run] = {}
        self.running: Run | None = None
        self.cache: OrderedDict[str, dict] = OrderedDict()
        self.deps: dict[str, set[str]] = {}         # cache key → the loader keys it was made from
        self.loaded: OrderedDict[str, tuple[str, int]] = OrderedDict()   # loader key → (name, bytes), least recent first
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.worker = threading.Thread(target=self._loop, daemon=True, name="diffuse")
        self.worker.start()

    @property
    def nodes(self) -> dict[str, Callable]:
        if self._nodes is None:
            from .nodes import NODES
            self._nodes = NODES
        return self._nodes

    # ── queueing ──────────────────────────────────────────────────────────
    def submit(self, body: Any) -> tuple[Run, int]:
        def all_choices(key: str) -> list[str] | None:
            if key in CATALOGUE["lists"]:               # samplers, schedulers
                return CATALOGUE["lists"][key]
            return [m.name for m in self.library.files(key)]   # checkpoints, loras, vaes, upscalers

        def family(key: str, name: str) -> str | None:
            m = self.library.find(key, name)
            return m.family if m else None

        plan = parse(body, all_choices, lambda u: (self.uploads / f"{u}.png").exists(), family)
        run = Run(uuid.uuid4().hex[:12], plan, body.get("graph"))
        with self.lock:
            self.runs[run.id] = run
            self.queue.append(run)
            position = len(self.queue) - 1 + (1 if self.running else 0)
        run.emit("queued", {"position": position})
        self.wake.set()
        return run, position

    def cancel(self, run_id: str) -> bool:
        with self.lock:
            run = self.runs.get(run_id)
            if run is None:
                return False
            run.cancel = True
            if run in self.queue:
                self.queue.remove(run)
                run.state = "cancelled"
                run.emit("cancelled", {})
                self._positions()
        return True

    def _positions(self) -> None:
        ahead = 1 if self.running else 0
        for i, r in enumerate(self.queue):
            r.emit("queued", {"position": i + ahead})

    def status(self) -> dict:
        gpu = {"name": None, "total": 0, "used": 0}
        try:
            import torch
            if torch.cuda.is_available():
                free, total = torch.cuda.mem_get_info()
                gpu = {"name": torch.cuda.get_device_name(0), "total": total, "used": total - free}
        except ImportError:
            pass
        with self.lock:
            return {"gpu": gpu, "loaded": [{"name": n, "bytes": b} for n, b in self.loaded.values()],
                    "queue": [r.id for r in self.queue], "running": self.running.id if self.running else None}

    # ── the worker ────────────────────────────────────────────────────────
    def _loop(self) -> None:
        last_sweep = 0.0
        while True:
            self.wake.wait(60)
            self.wake.clear()
            if time.time() - last_sweep > 3600:
                self.sweep()
                last_sweep = time.time()
            while True:
                with self.lock:
                    if not self.queue:
                        break
                    run = self.queue.popleft()
                    self.running = run
                    self._positions()
                self._execute(run)
                with self.lock:
                    self.running = None
                    self._positions()
                torch = sys.modules.get("torch")          # hand back what decoding borrowed; the models stay loaded
                if torch is not None and torch.cuda.is_available():
                    torch.cuda.empty_cache()

    def _execute(self, run: Run) -> None:
        t0 = time.time()
        run.state = "running"
        run.emit("started", {})
        results: dict[str, dict] = {}
        current = ""
        try:
            for nid in run.plan.order:
                current = nid
                if run.cancel:
                    raise Cancelled()
                node = run.plan.nodes[nid]
                if node.key in self.cache:
                    with self.lock:
                        self.cache.move_to_end(node.key)
                        for k in self.deps.get(node.key, ()):
                            if k in self.loaded:
                                self.loaded.move_to_end(k)
                    results[nid] = self.cache[node.key]
                    run.emit("node", {"id": nid, "state": "cached"})
                else:
                    run.emit("node", {"id": nid, "state": "running"})
                    inputs = {name: results[src][port] for name, (src, port) in node.links.items()}
                    if node.type in LOADERS:
                        self._make_room(node)
                    results[nid] = self._run_node(run, node, inputs)
                    self._remember(run, node, results[nid])
                    run.emit("node", {"id": nid, "state": "done"})
                for index, (image, w, h) in enumerate(results[nid].get("_images", [])):
                    run.emit("image", {"id": nid, "image": image, "index": index, "width": w, "height": h})
            run.state = "done"
            run.emit("done", {"seconds": round(time.time() - t0, 2)})
        except Exception as e:                       # noqa: BLE001 — every failure becomes an event
            kind, code, message = classify(e)
            run.state = "cancelled" if kind == "cancelled" else "error"
            if kind == "cancelled":
                run.emit("cancelled", {})
            else:
                log.warning("run %s failed at %s: %s", run.id, current, message)
                run.emit("error", {"id": current or None, "error": code, "message": message})

    def _run_node(self, run: Run, node, inputs: dict) -> dict:
        ctx = self._ctx(run, node.id)
        try:
            return self.nodes[node.type](ctx, inputs, node.values)
        except Exception as e:                       # out of GPU memory: drop every cached model and try once more
            if type(e).__name__ != "OutOfMemoryError" or not self.loaded:
                raise
            log.warning("out of GPU memory at %s; freeing cached models and retrying", node.id)
            self.free(keep=set())
            return self.nodes[node.type](ctx, inputs, node.values)

    def _ctx(self, run: Run, nid: str):
        import base64

        def save(node: str, images: list, prefix: str) -> list:
            out = []
            for img in images:
                out.append((self.save_png(img, prefix, run.graph), img.width, img.height))
            return out
        return Ctx(library=self.library, node=nid, uploads=self.uploads, cancelled=lambda: run.cancel, save=save,
                   progress=lambda node, step, steps: run.emit("progress", {"id": node, "step": step, "steps": steps}),
                   preview=lambda node, step, jpeg: run.emit("preview", {"id": node, "step": step,
                                                                        "jpeg": base64.b64encode(jpeg).decode()}))

    # ── the cache ─────────────────────────────────────────────────────────
    def _remember(self, run: Run, node, outputs: dict) -> None:
        deps: set[str] = set()
        for src, _ in node.links.values():
            deps |= self.deps.get(run.plan.nodes[src].key, set())
        if node.type in LOADERS:
            deps = {node.key}
            key, field_ = LOADERS[node.type]
            m = self.library.find(key, node.values[field_])
            self.loaded[node.key] = (node.values[field_], m.bytes if m else 0)
        with self.lock:
            self.cache[node.key] = outputs
            self.deps[node.key] = deps
            small = [k for k in self.cache if k not in self.loaded]
            for k in small[: max(0, len(small) - MAX_RESULTS)]:
                self.cache.pop(k, None)
                self.deps.pop(k, None)

    def _make_room(self, node) -> None:
        """Before loading a model: evict the least recently used ones until the GPU has room for it."""
        try:
            import torch
            if not torch.cuda.is_available():
                return
            key, field_ = LOADERS[node.type]
            m = self.library.find(key, node.values[field_])
            need = (m.bytes if m else 0) * 1.2
            while self.loaded and torch.cuda.mem_get_info()[0] < need:
                oldest = next(iter(self.loaded))
                log.warning("unloading %s to make room for %s", self.loaded[oldest][0], node.values[field_])
                self.free(keep={k for k in self.loaded if k != oldest})
        except ImportError:
            return

    def free(self, keep: set[str]) -> None:
        """Drop every cached model not in `keep`, and everything made from it."""
        with self.lock:
            gone = [k for k in self.loaded if k not in keep]
            for g in gone:
                self.loaded.pop(g, None)
            for k in [k for k, d in self.deps.items() if d & set(gone)]:
                self.cache.pop(k, None)
                self.deps.pop(k, None)
        gc.collect()
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except ImportError:
            pass

    # ── files ─────────────────────────────────────────────────────────────
    def save_png(self, img, prefix: str, graph: Any) -> str:
        from PIL.PngImagePlugin import PngInfo
        image_id = f"{''.join(c for c in prefix if c.isalnum() or c in '-_')[:40] or 'image'}-{uuid.uuid4().hex[:10]}"
        info = PngInfo()
        info.add_text("proton-flow", json.dumps(graph, separators=(",", ":")))
        img.save(self.images / f"{image_id}.png", pnginfo=info)
        return image_id

    def save_upload(self, body: bytes) -> dict:
        from PIL import Image, UnidentifiedImageError
        try:
            img = Image.open(io.BytesIO(body))
            img.load()
        except (UnidentifiedImageError, OSError) as e:
            raise ValueError("that isn't a PNG or JPEG image") from e
        upload_id = uuid.uuid4().hex[:16]
        img.save(self.uploads / f"{upload_id}.png")
        return {"id": upload_id, "width": img.width, "height": img.height}

    def image_path(self, image_id: str) -> Path | None:
        if not image_id or "/" in image_id or "\\" in image_id or image_id.startswith("."):
            return None
        p = self.images / f"{image_id}.png"
        return p if p.exists() else None

    def sweep(self) -> None:
        """Outputs, uploads and finished runs older than a day go."""
        cutoff = time.time() - KEEP_S
        for d in (self.images, self.uploads):
            for p in d.glob("*.png"):
                try:
                    if p.stat().st_mtime < cutoff:
                        p.unlink()
                except OSError:
                    pass
        with self.lock:
            for rid in [r.id for r in self.runs.values() if r.state in TERMINAL and r.created < cutoff]:
                self.runs.pop(rid, None)


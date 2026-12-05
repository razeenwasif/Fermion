"""duet-agent: one per node. Serves this machine's identity, live telemetry and health to duet-server."""
from __future__ import annotations

import asyncio
import tempfile
import time
from pathlib import Path

import psutil
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from .. import __version__
from ..auth import require_token
from ..net import tailscale_ip
from pydantic import BaseModel

from ..models import (LogChunk, ModelDownload, NodeHealth, NodeInfo, NodeMetrics, NodeModels, RunRequest, RunStatus,
                      TrackChunk)
from . import health
from ..diffuse.library import Library as ImageLibrary
from .models import ModelLibrary, find_tool
from .runner import Runner
from .telemetry import GB, Telemetry, apple_gpu, apple_gpu_wired_limit_gb, cpu_model, nvidia, os_name


def describe(node_id: str, name: str, role: str, accent: str) -> NodeInfo:
    nv = nvidia()
    ram = psutil.virtual_memory().total / GB
    cpu = cpu_model()
    osn = os_name()
    if nv:
        accel, gpu_gb = "cuda", (nv["mem_total_mib"] or 0) / 1024
        hardware = f"{nv['name'].replace('NVIDIA GeForce ', '')} · {cpu.replace(' 8-Core Processor', '')} · {osn}"
    elif apple_gpu():
        accel, gpu_gb = "appleGPU", apple_gpu_wired_limit_gb()
        hardware = f"{cpu} · {ram:.0f} GB unified · {osn}"
    else:
        accel, gpu_gb = "none", 0.0
        hardware = f"{cpu} · {osn}"
    try:
        portable = psutil.sensors_battery() is not None
    except Exception:                    # noqa: BLE001 — not every platform can tell
        portable = False
    return NodeInfo(id=node_id, name=name, role=role, accent=accent, accelerator=accel, hardware=hardware,
                    gpu_memory_gb=round(gpu_gb, 1), ram_gb=round(ram, 1), cpu_threads=psutil.cpu_count() or 1,
                    os=osn, agent_version=__version__, portable=portable)


class DeleteBody(BaseModel):
    file: str
    into: str | None = None         # an image model folder, instead of the GGUF library


class DownloadBody(BaseModel):
    url: str
    hf_token: str | None = None     # for gated Hugging Face repos
    into: str | None = None         # one of Diffuse's image model folders, instead of the GGUF library


def create_app(node_id: str, name: str, role: str, accent: str, token: str | None,
               work_dir: Path | None = None, models_dir: Path | None = None) -> FastAPI:
    app = FastAPI(title="duet-agent", version=__version__)
    auth = Depends(require_token(token))
    telemetry = Telemetry()
    info = describe(node_id, name, role, accent)
    health_cache: dict[str, object] = {"at": float("-inf"), "checks": []}
    library = ModelLibrary(models_dir)
    images = ImageLibrary(library.root)               # Diffuse's checkpoints, loras, vae, upscalers under the same folder
    runner = Runner(work_dir, library.root, token, sample=telemetry.sample)
    app.state.runner = runner
    app.state.library = library

    def run_or_404(job_id: str):
        try:
            return runner._get(job_id)
        except KeyError:
            raise HTTPException(404, f"no run {job_id} on {node_id}") from None

    @app.get("/v1/info", dependencies=[auth])
    def get_info() -> NodeInfo:
        return info.model_copy(update={"tailscale_ip": tailscale_ip()})   # Tailscale may connect after the agent starts

    @app.get("/v1/metrics", dependencies=[auth])
    def get_metrics() -> NodeMetrics:
        return telemetry.sample()

    @app.get("/v1/health", dependencies=[auth])
    async def get_health() -> NodeHealth:
        if time.monotonic() - health_cache["at"] > 30:   # checks shell out; refresh at most every 30 s
            health_cache["checks"] = await asyncio.to_thread(health.run_all)
            health_cache["at"] = time.monotonic()
        return NodeHealth(node_id=node_id, checks=health_cache["checks"])

    # ── jobs ──────────────────────────────────────────────────────────────
    @app.get("/v1/projects/{digest}", dependencies=[auth])
    def has_project(digest: str) -> dict:
        try:
            present = runner.has_project(digest)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        if not present:
            raise HTTPException(404, "project snapshot not on this node")
        return {"ok": True}

    @app.put("/v1/projects/{digest}", dependencies=[auth])
    async def put_project(digest: str, request: Request) -> dict:
        with tempfile.SpooledTemporaryFile(max_size=32 << 20) as body:
            async for chunk in request.stream():
                body.write(chunk)
            body.seek(0)
            try:
                await asyncio.to_thread(runner.store_project, digest, body)
            except (ValueError, OSError) as e:
                raise HTTPException(400, f"bad project snapshot: {e}") from None
        return {"ok": True}

    @app.post("/v1/runs", dependencies=[auth])
    def start_run(req: RunRequest) -> RunStatus:
        try:
            return runner.start(req)
        except FileNotFoundError as e:   # project snapshot or llama.cpp tool missing
            raise HTTPException(409, str(e)) from None

    @app.get("/v1/runs", dependencies=[auth])
    def list_runs() -> list[RunStatus]:
        return runner.all()

    @app.get("/v1/runs/{job_id}", dependencies=[auth])
    def run_status(job_id: str) -> RunStatus:
        run_or_404(job_id)
        return runner.status(job_id)

    @app.post("/v1/runs/{job_id}/stop", dependencies=[auth])
    def stop_run(job_id: str) -> RunStatus:
        run_or_404(job_id)
        return runner.stop(job_id)

    @app.get("/v1/runs/{job_id}/log", dependencies=[auth])
    def run_log(job_id: str, offset: int = 0) -> LogChunk:
        run_or_404(job_id)
        return runner.read_log(job_id, offset)

    @app.get("/v1/runs/{job_id}/track", dependencies=[auth])
    def run_track(job_id: str, offset: int = 0, agent_offset: int = 0) -> TrackChunk:
        run_or_404(job_id)
        return runner.read_track(job_id, offset, agent_offset)

    @app.get("/v1/runs/{job_id}/media", dependencies=[auth])
    def run_media(job_id: str, path: str) -> FileResponse:
        run_or_404(job_id)
        try:
            return FileResponse(runner.media_file(job_id, path))
        except PermissionError as e:
            raise HTTPException(403, str(e)) from None

    @app.get("/v1/runs/{job_id}/artifact", dependencies=[auth])
    def run_artifact(job_id: str, dir: str) -> FileResponse:
        """A logged artifact's files as a .tar.gz (removed once sent)."""
        run_or_404(job_id)
        try:
            archive = runner.artifact_archive(job_id, dir)
        except PermissionError as e:
            raise HTTPException(403, str(e)) from None
        return FileResponse(archive, media_type="application/gzip", filename=f"{Path(dir).name}.tar.gz",
                            background=BackgroundTask(archive.unlink, missing_ok=True))

    @app.get("/v1/runs/{job_id}/outputs", dependencies=[auth])
    def run_outputs(job_id: str) -> FileResponse:
        run_or_404(job_id)
        return FileResponse(runner.outputs_archive(job_id), media_type="application/gzip",
                            filename=f"{job_id}-outputs.tar.gz")

    # ── models ────────────────────────────────────────────────────────────
    @app.get("/v1/models", dependencies=[auth])
    async def list_models() -> NodeModels:
        models = await asyncio.to_thread(library.list)   # reads GGUF headers the first time
        return NodeModels(models=models, downloads=library.all_downloads(),
                          tools={t: find_tool(t) for t in ("llama-server", "rpc-server", "nexus-diffuse")},
                          images=images.listing())

    @app.post("/v1/models/delete", dependencies=[auth])
    def delete_model(body: DeleteBody) -> dict:
        # A model a running job reads (a serve's -m, the image server's folder) can't go: on Windows the open file
        # couldn't be deleted anyway.
        busy = [r.job_id for r in runner.runs.values() if r.proc is not None and r.proc.poll() is None
                and (body.file in r.command or (body.into is not None and "nexus-diffuse" in r.command))]
        if busy:
            raise HTTPException(409, f"{body.file} is in use by {busy[0]}: stop it first")
        try:
            return {"deleted": library.delete(body.file, body.into)}
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except OSError as e:
            raise HTTPException(409, f"couldn't delete {body.file}: {e}") from None

    @app.post("/v1/models/download", dependencies=[auth])
    def download_model(body: DownloadBody) -> ModelDownload:
        try:
            return library.download(body.url, body.hf_token, body.into)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True, "node": node_id}

    return app

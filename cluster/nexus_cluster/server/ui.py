"""Direct-mode UI endpoints, SSE stream, and static SPA serving for Fermion Core (zero Firebase)."""
from __future__ import annotations

import asyncio
import contextlib
import json
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import httpx
from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Response
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from pydantic import BaseModel

from ..auth import SESSION_COOKIE, _given, classify_token, require_token
from ..net import tailscale_ip
from .bridge import INFERENCE_CONTEXTS, _clip, digest, pod_doc, run_doc
from .jobs import JobError
from .track import json_safe

if TYPE_CHECKING:
    from .app import Cluster
    from .config import ClusterConfig
    from .gateway import Gateway
    from .images import Images
    from .inference import Inference
    from .jobs import Scheduler
    from .local_store import LocalUIStore
    from .revive import Reviver
    from .track import Tracking

CORE_REPO = "Fermion"
PRO_REPO = "Fermion-Pro"
RESERVED_PREFIXES = ("v1/", "llm/", "img/", "healthz", "openapi.json", "docs", "redoc")
INFERENCE_REFRESH_S = 3.0
KEEPALIVE_S = 15.0


class SessionRequest(BaseModel):
    token: str = ""


class InferenceDeleteRequest(BaseModel):
    node: str
    file: str
    into: str | None = None


class ImagesServeRequest(BaseModel):
    node: str
    gpu_memory_gb: float | None = None


class RemoteModelRequest(BaseModel):
    action: str
    model: str


class RegisterVersionRequest(BaseModel):
    model_id: str | None = None
    new_model_name: str = ""
    run_id: str = ""
    pod_id: str = ""
    artifact: dict[str, Any] | None = None
    summary: dict[str, Any] = {}
    notes: str = ""
    tags: list[str] = []


class StageRequest(BaseModel):
    stage: str


def build_pods(cluster: Cluster, scheduler: Scheduler) -> list[dict[str, Any]]:
    running = scheduler.store.with_status("running")
    now_ms = int(time.time() * 1000)
    pods = [pod_doc(st, running, now_ms) for st in cluster.nodes.values()]
    pods.sort(key=lambda p: str(p.get("display_name") or p.get("pod_id") or "").lower())
    return pods


def build_runs(scheduler: Scheduler, tracking: Tracking | None, limit: int = 200) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for job in scheduler.store.recent(limit):
        track = None
        if tracking is not None:
            meta = tracking.store.meta(job.id)
            if meta is not None:
                track = {
                    "meta": meta,
                    "metric_names": tracking.store.metric_names(job.id),
                    "summary": tracking.store.summary(job.id),
                }
        doc = run_doc(job, lambda s: int(s * 1000), track)
        doc["cancel_requested"] = job.reason == "Stopping…"
        out.append(doc)
    out.sort(key=lambda r: int(r.get("started_at") or 0), reverse=True)
    return out


def build_artifacts(scheduler: Scheduler, tracking: Tracking | None) -> list[dict[str, Any]]:
    if tracking is None:
        return []
    out: list[dict[str, Any]] = []
    for a in tracking.store.artifacts():
        alias_of: dict[int, list[str]] = {}
        for alias, ver in a["aliases"].items():
            alias_of.setdefault(ver, []).append(alias)
        versions = []
        for v in a["versions"][:100]:
            job = scheduler.store.get(v["job_id"])
            versions.append({
                "version": v["version"],
                "digest": v["digest"][:16],
                "job_id": v["job_id"],
                "run_name": job.name if job else None,
                "node": job.node if job else None,
                "size": v["size"],
                "file_count": len(v["files"]),
                "description": v["description"],
                "metadata": _clip(v["metadata"], 50),
                "aliases": sorted(alias_of.get(v["version"], [])),
                "created_at": int((v["created"] or 0) * 1000),
            })
        updated_at = max((int(v["created_at"]) for v in versions), default=0)
        out.append({
            "name": a["name"],
            "type": a["type"],
            "aliases": a["aliases"],
            "latest": a["aliases"].get("latest"),
            "versions": versions,
            "used_by": a["used_by"][:100],
            "updated_at": updated_at,
        })
    out.sort(key=lambda x: int(x.get("updated_at") or 0), reverse=True)
    return out


async def build_inference(
    inference: Inference,
    gateway: Gateway | None,
    images: Images | None,
    public_url: str | None,
) -> dict[str, Any]:
    await inference.refresh()
    catalog = inference.catalog()
    serving = await inference.serving()
    plans = {
        m.id: {
            str(c): [p.model_dump() for p in inference.plans(m, c)]
            for c in INFERENCE_CONTEXTS
            if not m.context_length or c <= m.context_length
        }
        for m in catalog
    }
    doc: dict[str, Any] = {
        "models": [m.model_dump() for m in catalog],
        "plans": plans,
        "contexts": list(INFERENCE_CONTEXTS),
        "serving": serving.model_dump() if serving else None,
        "downloads": {i: [d.model_dump() for d in nm.downloads] for i, nm in inference.node_models.items() if nm.downloads},
        "tools": {i: nm.tools for i, nm in inference.node_models.items()},
        "updated_at": int(time.time() * 1000),
    }
    if gateway is not None:
        await gateway.refresh()
        gw = gateway.state()
        if public_url:
            base = public_url.rstrip("/")
            gw["endpoint"] = base + gw["path"]
            ts = tailscale_ip()
            gw["endpoint_tailscale"] = f"http://{ts}:{urlparse(base).port or 7420}{gw['path']}" if ts else ""
        doc["gateway"] = gw
    if images is not None:
        doc["images"] = await images.state()
    return doc


def _auth_payload(cfg: ClusterConfig, role: str | None) -> dict[str, Any]:
    return {
        "auth_required": bool(cfg.token),
        "authenticated": role is not None,
        "role": "admin" if role == "full" else role,
        "edition": "core",
        "core_repo": CORE_REPO,
        "pro_repo": PRO_REPO,
    }


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(json_safe(data))}\n\n"


def mount_ui(
    app: FastAPI,
    *,
    cfg: ClusterConfig,
    cluster: Cluster,
    scheduler: Scheduler,
    inference: Inference,
    gateway: Gateway | None,
    images: Images | None,
    tracking: Tracking | None,
    local_store: LocalUIStore,
    reviver: Reviver,
    public_url: str | None = None,
    ui_dir: str | Path | None = None,
) -> bool:
    """Register direct-mode UI API routes, SSE stream, and optional static SPA serving. Returns True if SPA active."""
    auth = Depends(require_token(cfg.token, cfg.request_token))
    stream_waiters: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()

    def _wake_streams() -> None:
        for loop, ev in list(stream_waiters):
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(ev.set)

    local_store.on_change = _wake_streams

    # ── auth & session ────────────────────────────────────────────────────
    @app.get("/v1/ui/auth")
    def ui_auth(
        response: Response,
        authorization: str | None = Header(default=None),
        nexus_session: str | None = Cookie(default=None),
    ) -> dict[str, Any]:
        given = _given(authorization, nexus_session)
        role = classify_token(given, cfg.token, cfg.request_token)
        # Keep the HttpOnly session cookie synced when authenticating via Bearer header so EventSource works.
        if role is not None and cfg.token and given and nexus_session != given:
            response.set_cookie(
                key=SESSION_COOKIE,
                value=given,
                httponly=True,
                samesite="strict",
                path="/",
            )
        return _auth_payload(cfg, role)

    @app.post("/v1/ui/session")
    def ui_session_login(body: SessionRequest, response: Response) -> dict[str, Any]:
        role = classify_token(body.token.strip(), cfg.token, cfg.request_token)
        if role is None:
            raise HTTPException(401, "missing or wrong coordinator token")
        if cfg.token:
            response.set_cookie(
                key=SESSION_COOKIE,
                value=body.token.strip(),
                httponly=True,
                samesite="strict",
                path="/",
            )
        return _auth_payload(cfg, role)

    @app.delete("/v1/ui/session")
    def ui_session_logout(response: Response) -> dict[str, bool]:
        response.delete_cookie(SESSION_COOKIE, path="/")
        return {"ok": True}

    # ── snapshot & SSE stream ─────────────────────────────────────────────
    async def _snapshot(inf_doc: dict[str, Any] | None = None) -> dict[str, Any]:
        if inf_doc is None:
            inf_doc = await build_inference(inference, gateway, images, public_url)
        return json_safe({
            "pods": build_pods(cluster, scheduler),
            "runs": build_runs(scheduler, tracking),
            "inference": inf_doc,
            "artifacts": build_artifacts(scheduler, tracking),
            "notifications": local_store.list_notifications(),
            "models": local_store.list_models(),
            "model_versions": local_store.list_model_versions(),
            "ts": int(time.time() * 1000),
        })

    @app.get("/v1/ui/snapshot", dependencies=[auth])
    async def ui_snapshot() -> dict[str, Any]:
        return await _snapshot()

    @app.get("/v1/ui/stream", dependencies=[auth])
    async def ui_stream() -> StreamingResponse:
        async def events():
            loop = asyncio.get_running_loop()
            local_ev = asyncio.Event()
            entry = (loop, local_ev)
            stream_waiters.add(entry)
            try:
                inf_doc = await build_inference(inference, gateway, images, public_url)
                last_inf_at = time.monotonic()
                snap = await _snapshot(inf_doc)
                yield _sse("snapshot", snap)

                def _pod_key(pods: list[dict[str, Any]]) -> str:
                    stripped = [{k: v for k, v in p.items() if k != "last_heartbeat"} for p in pods]
                    return digest({"pods": stripped})

                digests = {
                    "pods": _pod_key(snap["pods"]),
                    "runs": digest({"runs": snap["runs"]}),
                    "inference": digest({k: v for k, v in snap["inference"].items() if k != "updated_at"}),
                    "artifacts": digest({"artifacts": snap["artifacts"]}),
                    "notifications": digest({"notifications": snap["notifications"]}),
                    "models": digest({"models": snap["models"], "model_versions": snap["model_versions"]}),
                }
                last_keepalive = time.monotonic()
                while True:
                    waiters = [
                        asyncio.create_task(cluster.tick.wait()),
                        asyncio.create_task(scheduler.changed.wait()),
                        asyncio.create_task(local_ev.wait()),
                    ]
                    try:
                        _, pending = await asyncio.wait(waiters, timeout=1.5, return_when=asyncio.FIRST_COMPLETED)
                        for p in pending:
                            p.cancel()
                        await asyncio.gather(*pending, return_exceptions=True)
                    except BaseException:
                        for w in waiters:
                            w.cancel()
                        await asyncio.gather(*waiters, return_exceptions=True)
                        raise
                    local_ev.clear()

                    emitted = False
                    pods = build_pods(cluster, scheduler)
                    pk = _pod_key(pods)
                    if pk != digests["pods"]:
                        digests["pods"] = pk
                        yield _sse("pods", pods)
                        emitted = True

                    runs = build_runs(scheduler, tracking)
                    rk = digest({"runs": runs})
                    if rk != digests["runs"]:
                        digests["runs"] = rk
                        yield _sse("runs", runs)
                        emitted = True

                    now = time.monotonic()
                    if now - last_inf_at >= INFERENCE_REFRESH_S:
                        last_inf_at = now
                        inf_doc = await build_inference(inference, gateway, images, public_url)
                        ik = digest({k: v for k, v in inf_doc.items() if k != "updated_at"})
                        if ik != digests["inference"]:
                            digests["inference"] = ik
                            yield _sse("inference", inf_doc)
                            emitted = True

                    artifacts = build_artifacts(scheduler, tracking)
                    ak = digest({"artifacts": artifacts})
                    if ak != digests["artifacts"]:
                        digests["artifacts"] = ak
                        yield _sse("artifacts", artifacts)
                        emitted = True

                    notices = local_store.list_notifications()
                    nk = digest({"notifications": notices})
                    if nk != digests["notifications"]:
                        digests["notifications"] = nk
                        yield _sse("notifications", notices)
                        emitted = True

                    models = local_store.list_models()
                    versions = local_store.list_model_versions()
                    mk = digest({"models": models, "model_versions": versions})
                    if mk != digests["models"]:
                        digests["models"] = mk
                        yield _sse("models", {"models": models, "model_versions": versions})
                        emitted = True

                    if emitted:
                        last_keepalive = now
                    elif now - last_keepalive >= KEEPALIVE_S:
                        last_keepalive = now
                        yield ": keepalive\n\n"
            finally:
                stream_waiters.discard(entry)

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # ── direct-mode mutations & queries ───────────────────────────────────
    @app.delete("/v1/jobs/{job_id}", dependencies=[auth])
    def delete_job(job_id: str) -> dict[str, bool]:
        job = scheduler.store.get(job_id)
        if job is None:
            raise HTTPException(404, f"no job {job_id}")
        if job.status in ("running", "starting"):
            raise HTTPException(409, f"{job_id} is {job.status}; stop it before deleting")
        scheduler.store.delete(job_id)
        scheduler.changed.set()
        return {"ok": True}

    @app.get("/v1/jobs/{job_id}/points", dependencies=[auth])
    def job_points(job_id: str, metric: str, lo: float, hi: float) -> dict[str, Any]:
        if tracking is None or tracking.store.meta(job_id) is None:
            raise HTTPException(404, f"no tracked metrics for {job_id}")
        return json_safe(tracking.store.points_in(job_id, metric, lo, hi))

    @app.get("/v1/jobs/{job_id}/media", dependencies=[auth])
    async def job_media(job_id: str, key: str, step: float, index: int) -> Response:
        if tracking is None:
            raise HTTPException(404, "tracking disabled")
        try:
            st, url = tracking.media_target(job_id, key, step, index)
        except KeyError:
            raise HTTPException(404, f"no media {job_id} {key}@{step}[{index}]") from None
        except JobError as e:
            raise HTTPException(409, str(e)) from None
        try:
            r = await cluster._client(st).get(url, timeout=60)
        except httpx.HTTPError as e:
            raise HTTPException(502, f"{st.cfg.id} did not answer: {e}") from None
        if r.status_code != 200:
            raise HTTPException(502, f"{st.cfg.id} could not send media ({r.status_code})")
        return Response(content=r.content, media_type=r.headers.get("content-type", "image/png"))

    @app.get("/v1/ui/artifacts/{name}/v{version}/files", dependencies=[auth])
    def artifact_files(name: str, version: int) -> dict[str, Any]:
        if tracking is None:
            raise HTTPException(404, f"no artifact {name}:v{version}")
        art = tracking.store.artifact(name, version)
        if art is None:
            raise HTTPException(404, f"no artifact {name}:v{version}")
        files = art["files"][:1000]
        return {"name": name, "version": art["version"], "files": files, "truncated": len(art["files"]) > len(files)}

    @app.post("/v1/nodes/{node_id}/start", dependencies=[auth])
    async def start_node_agent(node_id: str) -> dict[str, Any]:
        if node_id not in cluster.nodes:
            raise HTTPException(404, f"no node {node_id}")
        ok, message = await reviver.start(node_id)
        return {"ok": ok, "message": message}

    @app.post("/v1/inference/delete", dependencies=[auth])
    async def delete_model_file(req: InferenceDeleteRequest) -> dict[str, Any]:
        try:
            deleted = await inference.delete(req.node, req.file, req.into)
        except JobError as e:
            raise HTTPException(409, str(e)) from None
        except httpx.HTTPError as e:
            raise HTTPException(502, f"{req.node} did not answer: {e}") from None
        inference.fetched_at = 0.0
        return {"ok": True, "deleted": deleted}

    @app.post("/v1/inference/images/serve", dependencies=[auth])
    async def serve_images(req: ImagesServeRequest) -> dict[str, bool]:
        if images is None:
            raise HTTPException(409, "image server is not enabled")
        try:
            if req.gpu_memory_gb is not None:
                await images.serve(req.node, req.gpu_memory_gb)
            else:
                await images.serve(req.node)
        except JobError as e:
            raise HTTPException(409, str(e)) from None
        inference.fetched_at = 0.0
        return {"ok": True}

    @app.post("/v1/inference/images/stop", dependencies=[auth])
    async def stop_images() -> dict[str, bool]:
        if images is None:
            raise HTTPException(409, "image server is not enabled")
        await images.stop()
        inference.fetched_at = 0.0
        return {"ok": True}

    @app.post("/v1/inference/remote", dependencies=[auth])
    async def manage_remote_model(req: RemoteModelRequest) -> dict[str, bool]:
        if gateway is None:
            raise HTTPException(409, "gateway is not enabled")
        try:
            if req.action == "add":
                await gateway.refresh(force=not gateway.catalog)
                gateway.add(req.model)
            elif req.action == "remove":
                gateway.remove(req.model)
            else:
                raise HTTPException(400, f"unknown action {req.action!r}")
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except JobError as e:
            raise HTTPException(409, str(e)) from None
        return {"ok": True}

    # ── notifications ─────────────────────────────────────────────────────
    @app.get("/v1/notifications", dependencies=[auth])
    def list_notifications() -> list[dict[str, Any]]:
        return local_store.list_notifications()

    @app.post("/v1/notifications/{notice_id}/read", dependencies=[auth])
    def mark_notification_read(notice_id: str) -> dict[str, bool]:
        if not local_store.mark_read(notice_id):
            raise HTTPException(404, f"no notification {notice_id}")
        return {"ok": True}

    @app.post("/v1/notifications/read-all", dependencies=[auth])
    def mark_all_notifications_read() -> dict[str, int]:
        return {"updated": local_store.mark_all_read()}

    @app.delete("/v1/notifications", dependencies=[auth])
    def clear_all_notifications() -> dict[str, int]:
        return {"deleted": local_store.clear_notifications()}

    # ── local model registry ──────────────────────────────────────────────
    @app.get("/v1/registry/models", dependencies=[auth])
    def list_registry_models() -> dict[str, list[dict[str, Any]]]:
        return {"models": local_store.list_models(), "versions": local_store.list_model_versions()}

    @app.post("/v1/registry/versions", dependencies=[auth])
    def register_registry_version(req: RegisterVersionRequest) -> dict[str, Any]:
        try:
            return local_store.register_version(req.model_dump())
        except KeyError as e:
            raise HTTPException(404, f"no model {e.args[0]}") from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None

    @app.patch("/v1/registry/versions/{version_id}/stage", dependencies=[auth])
    def update_registry_stage(version_id: str, req: StageRequest) -> dict[str, Any]:
        try:
            return local_store.set_version_stage(version_id, req.stage)
        except KeyError:
            raise HTTPException(404, f"no model version {version_id}") from None
        except ValueError as e:
            raise HTTPException(409, str(e)) from None

    @app.delete("/v1/registry/versions/{version_id}", dependencies=[auth])
    def delete_registry_version(version_id: str) -> dict[str, bool]:
        if not local_store.delete_version(version_id):
            raise HTTPException(404, f"no model version {version_id}")
        return {"ok": True}

    @app.delete("/v1/registry/models/{model_id}", dependencies=[auth])
    def delete_registry_model(model_id: str) -> dict[str, bool]:
        if not local_store.delete_model(model_id):
            raise HTTPException(404, f"no model {model_id}")
        return {"ok": True}

    # ── static SPA serving (must stay last) ───────────────────────────────
    if not ui_dir:
        return False
    ui_root = Path(ui_dir).expanduser().resolve()
    index_file = ui_root / "index.html"
    if not index_file.is_file():
        return False

    def _render_index() -> HTMLResponse:
        html = index_file.read_text(encoding="utf-8")
        inject = '<script>window.__NEXUS_MODE__="direct";</script>'
        if "<head>" in html:
            html = html.replace("<head>", "<head>\n    " + inject, 1)
        else:
            html = inject + html
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    @app.get("/", include_in_schema=False)
    def ui_index() -> HTMLResponse:
        return _render_index()

    @app.get("/{full_path:path}", include_in_schema=False)
    def ui_spa(full_path: str) -> Response:
        rel = full_path.lstrip("/")
        if any(rel == p.rstrip("/") or rel.startswith(p) for p in RESERVED_PREFIXES):
            raise HTTPException(404, "not found")
        if rel:
            candidate = (ui_root / rel).resolve()
            if not candidate.is_relative_to(ui_root):
                raise HTTPException(404, "not found")
            if candidate.is_file():
                headers = {"Cache-Control": "public, max-age=31536000, immutable"} if rel.startswith("assets/") else None
                return FileResponse(candidate, headers=headers)
            if "." in Path(rel).name:
                raise HTTPException(404, "not found")
        return _render_index()

    return True

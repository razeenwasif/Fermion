"""nexus-coordinator (Duet's duet-server, plus the Firestore bridge). Polls every node's agent, places and follows
jobs, plans inference, and serves one cluster view over HTTP and, through the bridge, to the Nexus apps."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import socket
import tempfile
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

from .. import __version__
from ..auth import require_either, require_token
from ..models import (ClusterSnapshot, DownloadRequest, HealthCheck, InferenceSnapshot, Job, JobSpec, ModelDownload,
                      NodeHealth, NodeInfo, NodeMetrics, Placement, ServeRequest)
from ..plugins import PluginContext, load_plugins
from .config import ClusterConfig, NodeConfig
from .gateway import Gateway
from .images import Images
from .inference import Inference, lan_ip
from .jobs import JobError, Scheduler
from .local_store import LocalUIStore
from .notify import Notifier
from .revive import Reviver
from .track import Tracking, json_safe
from .ui import mount_ui

OFFLINE_AFTER = 3          # consecutive failed polls before a node shows offline
log = logging.getLogger("duet.server")
HISTORY_MINUTES = 60
UPLOAD_TIMEOUT = 600


@dataclass
class NodeState:
    cfg: NodeConfig
    http: httpx.AsyncClient | None = None
    info: NodeInfo | None = None
    metrics: NodeMetrics | None = None
    health: NodeHealth | None = None
    failures: int = OFFLINE_AFTER          # start offline until the first successful poll
    info_at: float = 0.0
    health_at: float = 0.0
    minute: int = 0
    minute_sum: float = 0.0
    minute_n: int = 0
    history: deque = field(default_factory=lambda: deque(maxlen=HISTORY_MINUTES))

    @property
    def online(self) -> bool:
        return self.failures < OFFLINE_AFTER

    def placeholder(self) -> NodeInfo:
        return NodeInfo(id=self.cfg.id, name=self.cfg.name, role=self.cfg.role, accent=self.cfg.accent,
                        accelerator="none", hardware="Agent not reachable yet", gpu_memory_gb=0, ram_gb=0,
                        cpu_threads=0, os="", agent_version="", online=False)

    def record(self, m: NodeMetrics) -> None:
        minute = int(time.time() // 60)
        if minute != self.minute and self.minute_n:
            self.history.append(round(self.minute_sum / self.minute_n, 4))
            self.minute_sum, self.minute_n = 0.0, 0
        self.minute = minute
        self.minute_sum += m.gpu_utilization or 0.0
        self.minute_n += 1


class Cluster:
    def __init__(self, cfg: ClusterConfig, data_dir: Path | None = None) -> None:
        self.cfg = cfg
        self.nodes = {n.id: NodeState(n) for n in cfg.nodes}
        self.headers = {"Authorization": f"Bearer {cfg.token}"} if cfg.token else {}
        self.transport: httpx.AsyncBaseTransport | None = None   # tests inject a mock transport
        self.tick = asyncio.Event()
        self.known_path = data_dir / "nodes.json" if data_dir else None
        self._load_known()

    def _load_known(self) -> None:
        """What each node was when last seen, so after a restart a job can still wait for a machine that's off."""
        if not self.known_path:
            return
        try:
            known = json.loads(self.known_path.read_text())
        except (OSError, ValueError):       # never seen anything yet, or a damaged file: the nodes will report again
            return
        for node_id, raw in (known.items() if isinstance(known, dict) else ()):
            st = self.nodes.get(node_id)
            if st is None:
                continue
            try:
                st.info = NodeInfo.model_validate(raw)
            except ValueError:
                log.warning("ignoring what %s remembers about %s", self.known_path, node_id)
                continue
            st.info_at = -math.inf          # ask the node again as soon as it answers

    def _remember_known(self) -> None:
        if not self.known_path:
            return
        known = {i: st.info.model_dump() for i, st in self.nodes.items() if st.info}
        tmp = self.known_path.with_suffix(".part")
        try:
            tmp.write_text(json.dumps(known, indent=1))
            tmp.replace(self.known_path)
        except OSError as e:                # polling must carry on; this only matters at the next restart
            log.warning("could not write %s: %s", self.known_path, e)

    def _client(self, st: NodeState) -> httpx.AsyncClient:
        # One client per node, so a wedged connection to one agent cannot affect the others.
        if st.http is None:
            st.http = httpx.AsyncClient(timeout=2.5, headers=self.headers, transport=self.transport)
        return st.http

    async def _get(self, st: NodeState, path: str, model):
        r = await self._client(st).get(st.cfg.url.rstrip("/") + path)
        r.raise_for_status()
        return model.model_validate(r.json())

    async def aclose(self) -> None:
        for st in self.nodes.values():
            if st.http:
                await st.http.aclose()

    async def poll_node(self, st: NodeState) -> None:
        now = time.monotonic()
        was_online = st.online
        try:
            st.metrics = await self._get(st, "/v1/metrics", NodeMetrics)
            st.record(st.metrics)
            st.failures = 0
            if not was_online:
                log.warning("%s online (%s)", st.cfg.id, st.cfg.url)
            if st.info is None or now - st.info_at > 60:
                info = await self._get(st, "/v1/info", NodeInfo)
                changed, st.info, st.info_at = info != st.info, info, now
                if changed:
                    self._remember_known()
            if st.health is None or now - st.health_at > 30:
                st.health_at = now  # set first: a slow health call must not be retried every second
                st.health = await self._get(st, "/v1/health", NodeHealth)
        except (httpx.HTTPError, ValueError) as e:
            st.failures = min(st.failures + 1, OFFLINE_AFTER)
            if was_online and not st.online:
                log.warning("%s offline: %s: %s", st.cfg.id, type(e).__name__, e)
            if not st.online and st.http is not None:
                # start the next attempt on fresh connections rather than a pool that may hold dead sockets
                old, st.http = st.http, None
                await old.aclose()

    async def run(self) -> None:
        while True:
            await asyncio.gather(*(self.poll_node(st) for st in self.nodes.values()))
            self.tick.set()
            self.tick = asyncio.Event()
            await asyncio.sleep(1.0)

    # views -----------------------------------------------------------------
    def node_infos(self) -> list[NodeInfo]:
        out = []
        for st in self.nodes.values():
            info = (st.info or st.placeholder()).model_copy(update={"online": st.online, "cpu_first": st.cfg.cpu_first})
            out.append(info)
        return out

    def live_metrics(self) -> dict[str, NodeMetrics]:
        return {i: st.metrics for i, st in self.nodes.items() if st.online and st.metrics}

    def snapshot(self) -> ClusterSnapshot:
        return ClusterSnapshot(nodes=self.node_infos(), metrics=self.live_metrics(),
                               utilization_history={i: list(st.history) for i, st in self.nodes.items()},
                               interconnect=self.cfg.interconnect, server_host=socket.gethostname().split(".")[0])

    def health(self) -> list[NodeHealth]:
        out = []
        for i, st in self.nodes.items():
            if not st.online:
                out.append(NodeHealth(node_id=i, checks=[HealthCheck(
                    id="agent", title="Agent not reachable", status="fail",
                    detail=f"duet-server cannot reach {st.cfg.url}. Is the node on, and its agent running?")]))
            elif st.health:
                out.append(st.health)
        return out


def create_app(cfg: ClusterConfig, data_dir: Path | None = None, firebase_credentials: str | Path | None = None,
               firebase_project: str | None = None, port: int = 7420,
               ui_dir: str | Path | None = None, cors_origins: list[str] | None = None,
               extra_plugins: dict[str, list[Any]] | None = None) -> FastAPI:
    """`firebase_credentials` (a service-account JSON) turns on the Firestore bridge to the Nexus apps."""
    data_dir = (data_dir or Path.home() / ".duet").expanduser()
    data_dir.mkdir(parents=True, exist_ok=True)
    cluster = Cluster(cfg, data_dir)
    scheduler = Scheduler(cluster, data_dir)
    inference = Inference(cluster, scheduler, data_dir)
    gateway = Gateway(inference, data_dir)
    images = Images(scheduler, inference)
    from .magic_prompt import MagicPrompt, MagicPromptError
    images.magic = MagicPrompt(gateway, data_dir)
    tracking = Tracking(cluster, scheduler, data_dir)
    local_store = LocalUIStore(data_dir / "local_ui.db")
    public = f"http://{lan_ip([urlparse(n.url).hostname for n in cfg.nodes])}:{port}"
    bridge = None
    local_notifier: Notifier | None = None
    plugins = None

    async def _emit_local(note: dict) -> None:
        saved = local_store.add_notification(note)
        if plugins is not None:
            for notifier in plugins.notifiers:
                try:
                    await notifier.send(saved)
                except Exception as e:
                    log.warning("notifier plugin %s failed: %s", getattr(notifier, "name", notifier), e)

    if firebase_credentials:
        from .bridge import FirestoreBridge
        bridge = FirestoreBridge(cluster, scheduler, firebase_credentials, data_dir, firebase_project, owners=cfg.owners,
                                 inference=inference, tracking=tracking, public_url=public, gateway=gateway, images=images)
        reviver = bridge.reviver
    else:
        reviver = Reviver(cluster, emit=_emit_local)
        local_notifier = Notifier(cluster, scheduler, tracking, data_dir, _emit_local)
        local_notifier.why_offline = reviver.last.get

    plugins = load_plugins(
        PluginContext(
            cfg=cfg,
            cluster=cluster,
            scheduler=scheduler,
            inference=inference,
            gateway=gateway,
            images=images,
            tracking=tracking,
            local_store=local_store,
            reviver=reviver,
            data_dir=data_dir,
            public_url=public,
            port=port,
        ),
        extra_entry_points=extra_plugins,
    )

    async def _local_ui_loop() -> None:
        last_revive = 0.0
        while True:
            with contextlib.suppress(Exception):
                if local_notifier is not None:
                    await local_notifier.step()
                now = time.monotonic()
                if now - last_revive >= 30.0:
                    last_revive = now
                    await reviver.auto_step()
            await asyncio.sleep(5.0)

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        tasks = [asyncio.create_task(cluster.run()), asyncio.create_task(scheduler.run()),
                 asyncio.create_task(tracking.run())]
        if bridge:
            tasks.append(asyncio.create_task(bridge.run()))
        else:
            tasks.append(asyncio.create_task(_local_ui_loop()))
        for relay in plugins.relays:
            run_fn = getattr(relay, "run", None)
            if callable(run_fn):
                tasks.append(asyncio.create_task(run_fn()))
        yield
        for t in tasks:
            t.cancel()
        await cluster.aclose()
        await gateway.client.aclose()
        scheduler.store.close()
        tracking.store.close()
        local_store.close()

    app = FastAPI(title="nexus-coordinator", version=__version__, lifespan=lifespan)
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    app.state.cluster = cluster
    app.state.scheduler = scheduler
    app.state.inference = inference
    app.state.gateway = gateway
    app.state.images = images
    app.state.tracking = tracking
    app.state.local_store = local_store
    app.state.reviver = reviver
    app.state.plugins = plugins
    auth = Depends(require_token(cfg.token, cfg.request_token))
    # Also open to the request-only token: asking for a job, and following it. See only_tickets.
    asker = Depends(require_either(cfg.token, cfg.request_token))

    def only_tickets(who: str, job: Job) -> None:
        if who == "request" and job.held_until is None:
            raise HTTPException(403, "this token can only follow jobs that were tickets")

    @app.get("/v1/cluster", dependencies=[auth])
    def get_cluster() -> ClusterSnapshot:
        return cluster.snapshot()

    @app.get("/v1/health", dependencies=[auth])
    def get_health() -> list[NodeHealth]:
        return cluster.health()

    @app.get("/v1/stream/metrics", dependencies=[auth])
    async def stream_metrics() -> StreamingResponse:
        async def events():
            while True:
                payload = {i: m.model_dump() for i, m in cluster.live_metrics().items()}
                yield f"data: {json.dumps(payload)}\n\n"
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(cluster.tick.wait(), timeout=2.0)
        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # ── projects and jobs ─────────────────────────────────────────────────
    @app.get("/v1/projects/{digest}", dependencies=[asker])
    def has_project(digest: str) -> dict:
        try:
            present = scheduler.has_project(digest)
        except JobError as e:
            raise HTTPException(400, str(e)) from None
        if not present:
            raise HTTPException(404, "project snapshot not uploaded")
        return {"ok": True}

    @app.put("/v1/projects/{digest}", dependencies=[asker])
    async def put_project(digest: str, request: Request) -> dict:
        with tempfile.SpooledTemporaryFile(max_size=32 << 20) as body:
            async for chunk in request.stream():
                body.write(chunk)
            body.seek(0)
            try:
                scheduler.project_path(digest)
                await asyncio.to_thread(scheduler.store_project, digest, body)
            except JobError as e:
                raise HTTPException(400, str(e)) from None
        return {"ok": True}

    @app.post("/v1/jobs/preview", dependencies=[asker])
    def preview_job(spec: JobSpec) -> Placement:
        return scheduler.preview(spec)

    @app.get("/v1/jobs", dependencies=[auth])
    def list_jobs() -> list[Job]:
        return scheduler.store.recent()

    @app.post("/v1/jobs")
    def submit_job(spec: JobSpec, who: str = asker) -> list[Job]:
        if who == "request":       # held whatever it asked for, and named as an agent whatever it says
            spec = spec.model_copy(update={"hold": True, "requested_by": f"agent: {spec.requested_by or 'unnamed'}"})
        try:
            return scheduler.submit(spec)
        except JobError as e:
            raise HTTPException(422, str(e)) from None

    @app.get("/v1/jobs/{job_id}")
    def get_job(job_id: str, who: str = asker) -> Job:
        job = scheduler.store.get(job_id)
        if job is None:
            raise HTTPException(404, f"no job {job_id}")
        only_tickets(who, job)
        return job

    @app.post("/v1/jobs/{job_id}/approve", dependencies=[auth])
    def approve_job(job_id: str) -> Job:
        try:
            return scheduler.approve(job_id)
        except KeyError:
            raise HTTPException(404, f"no job {job_id}") from None
        except JobError as e:
            raise HTTPException(409, str(e)) from None

    @app.post("/v1/jobs/{job_id}/decline", dependencies=[auth])
    def decline_job(job_id: str, reason: str = "") -> Job:
        try:
            return scheduler.decline(job_id, reason)
        except KeyError:
            raise HTTPException(404, f"no job {job_id}") from None
        except JobError as e:
            raise HTTPException(409, str(e)) from None

    @app.post("/v1/jobs/{job_id}/stop", dependencies=[auth])
    async def stop_job(job_id: str) -> Job:
        try:
            return await scheduler.stop(job_id)
        except KeyError:
            raise HTTPException(404, f"no job {job_id}") from None
        except JobError as e:
            raise HTTPException(409, str(e)) from None
        except httpx.HTTPError as e:
            raise HTTPException(502, f"the node did not answer: {e}") from None

    @app.get("/v1/jobs/{job_id}/logs")
    def job_logs(job_id: str, who: str = asker) -> StreamingResponse:
        job = scheduler.store.get(job_id)
        if job is None:
            raise HTTPException(404, f"no job {job_id}")
        only_tickets(who, job)
        return StreamingResponse(scheduler.log_events(job_id), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/v1/jobs/{job_id}/track", dependencies=[auth])
    def job_track(job_id: str) -> dict:
        """What the job logged with nexus_track: meta (config, tags, artifacts, alerts), summary, downsampled series."""
        view = tracking.store.view(job_id)
        if view is None:
            raise HTTPException(404, f"nothing tracked for {job_id}")
        return json_safe(view)

    async def proxy(st, url: str, filename: str, what: str) -> StreamingResponse:
        """Stream a .tar.gz a node's agent packs (outputs, an artifact) through to the caller."""
        client = cluster._client(st)
        upstream = await client.send(client.build_request("GET", url, timeout=UPLOAD_TIMEOUT), stream=True)
        if upstream.status_code != 200:
            await upstream.aclose()
            raise HTTPException(502, f"{st.cfg.id} could not pack {what} ({upstream.status_code})")

        async def body():
            try:
                async for chunk in upstream.aiter_bytes():
                    yield chunk
            finally:
                await upstream.aclose()
        return StreamingResponse(body(), media_type="application/gzip",
                                 headers={"Content-Disposition": f'attachment; filename="{filename}"'})

    @app.get("/v1/jobs/{job_id}/outputs")
    async def job_outputs(job_id: str, who: str = asker) -> StreamingResponse:
        job = scheduler.store.get(job_id)
        if job is not None:
            only_tickets(who, job)
        try:
            st, url = scheduler.outputs_target(job_id)
        except KeyError:
            raise HTTPException(404, f"no job {job_id}") from None
        except JobError as e:
            raise HTTPException(409, str(e)) from None
        return await proxy(st, url, f"{job_id}-outputs.tar.gz", "the outputs")

    # ── artifacts (nexus_track) ───────────────────────────────────────────
    @app.get("/v1/artifacts", dependencies=[auth])
    def list_artifacts() -> list[dict]:
        return tracking.store.artifacts()

    @app.get("/v1/artifacts/{name}/{ref}", dependencies=[auth])
    def get_artifact(name: str, ref: str) -> dict:
        art = tracking.store.artifact(name, ref)
        if art is None:
            raise HTTPException(404, f"no artifact {name}:{ref}")
        return art

    async def artifact_download(name: str, ref: str) -> StreamingResponse:
        try:
            st, url, art = tracking.artifact_target(name, ref)
        except KeyError:
            raise HTTPException(404, f"no artifact {name}:{ref}") from None
        except JobError as e:
            raise HTTPException(409, str(e)) from None
        return await proxy(st, url, f"{name}-v{art['version']}.tar.gz", f"{name}:v{art['version']}")

    @app.get("/v1/artifacts/{name}/{ref}/download", dependencies=[auth])
    async def download_artifact(name: str, ref: str) -> StreamingResponse:
        return await artifact_download(name, ref)

    @app.get("/v1/download/{token}")
    async def download_by_link(token: str) -> StreamingResponse:
        """A link the bridge handed the app (owner only, LINK_TTL_S): the token is the authorisation."""
        hit = tracking.resolve_link(token)
        if hit is None:
            raise HTTPException(404, "this download link has expired; ask for a new one in Nexus")
        return await artifact_download(hit[0], str(hit[1]))

    # ── inference ─────────────────────────────────────────────────────────
    @app.get("/v1/inference", dependencies=[auth])
    async def get_inference(model: str | None = None, context: int = 8192) -> InferenceSnapshot:
        return await inference.snapshot(model, max(512, min(context, 262_144)))

    @app.post("/v1/inference/serve", dependencies=[auth])
    async def serve_model(req: ServeRequest) -> InferenceSnapshot:
        try:
            await inference.serve(req)
        except JobError as e:
            raise HTTPException(409, str(e)) from None
        return await inference.snapshot(req.model, req.context)

    @app.post("/v1/inference/stop", dependencies=[auth])
    async def stop_serving() -> InferenceSnapshot:
        try:
            await inference.stop()
        except JobError as e:
            raise HTTPException(409, str(e)) from None
        return await inference.snapshot(None, 8192)

    @app.post("/v1/models/download", dependencies=[auth])
    async def download_model(req: DownloadRequest) -> ModelDownload:
        try:
            return await inference.download(req.node, req.url, req.into)
        except JobError as e:
            raise HTTPException(409, str(e)) from None
        except httpx.HTTPError as e:
            raise HTTPException(502, f"{req.node} did not answer: {e}") from None

    # ── one endpoint for every model (server/gateway.py) ─────────────────
    def llm_error(status: int, message: str, code: str) -> JSONResponse:
        return JSONResponse({"error": {"message": message, "type": "invalid_request_error", "code": code}}, status_code=status)

    def llm_auth(authorization: str | None = Header(default=None)) -> None:
        import hmac
        if not hmac.compare_digest((authorization or "").removeprefix("Bearer ").strip(), gateway.key):
            raise HTTPException(401, "missing or wrong key: copy it from Nexus → Inference → One endpoint")

    @app.get("/llm/v1/models", dependencies=[Depends(llm_auth)])
    def llm_models() -> dict:
        return {"object": "list", "data": gateway.models()}

    async def llm_forward(path: str, request: Request):
        body = await request.body()
        try:
            model = str(json.loads(body).get("model") or "")
        except (ValueError, AttributeError):
            return llm_error(400, "The request body must be JSON with a model.", "invalid_json")
        target = gateway.route(model)
        if target is None:
            have = ", ".join(m["id"] for m in gateway.models()) or "nothing yet: serve a model, or add one from OpenRouter"
            return llm_error(404, f"No model {model!r} here. Available: {have}.", "model_not_found")
        where, base, headers = target
        if where == "openrouter" and not headers:
            return llm_error(503, "OpenRouter isn't set up on the coordinator: run scripts/deploy.sh openrouter-key.", "no_openrouter_key")
        try:
            upstream = await gateway.client.send(gateway.client.build_request(
                "POST", base + path, content=body, headers={**headers, "Content-Type": "application/json"}), stream=True)
        except httpx.HTTPError as e:
            return llm_error(502, f"{'OpenRouter' if where == 'openrouter' else 'The served model'} didn't answer: {e}", "upstream_unreachable")
        if where == "openrouter":
            gateway.count(model)
        # aiter_bytes, not aiter_raw: it undoes the upstream's gzip, since its Content-Encoding isn't passed on.
        return StreamingResponse(upstream.aiter_bytes(), status_code=upstream.status_code,
                                 media_type=upstream.headers.get("content-type", "application/json"),
                                 background=BackgroundTask(upstream.aclose))

    @app.post("/llm/v1/chat/completions", dependencies=[Depends(llm_auth)])
    async def llm_chat(request: Request):
        return await llm_forward("/chat/completions", request)

    @app.post("/llm/v1/completions", dependencies=[Depends(llm_auth)])
    async def llm_completions(request: Request):
        return await llm_forward("/completions", request)

    # ── Diffuse's image server, through the same gateway (server/images.py) ──
    @app.api_route("/img/v1/{path:path}", methods=["GET", "POST"])
    async def img_forward(path: str, request: Request):
        import hmac
        given = (request.headers.get("authorization") or "").removeprefix("Bearer ").strip()
        if not hmac.compare_digest(given, gateway.key):
            return JSONResponse({"error": "key", "message": "missing or wrong key: copy it from Nexus → Inference → One endpoint"},
                                status_code=401)
        target = images.target()
        if target is None:
            return JSONResponse({"error": "not_serving", "message": "no node is serving images: start it in Nexus → Inference"},
                                status_code=503)
        base, secret = target
        headers = {"X-Nexus-Gateway": secret}
        if ct := request.headers.get("content-type"):
            headers["Content-Type"] = ct
        url = f"{base}/img/v1/{path}" + (f"?{request.url.query}" if request.url.query else "")
        content = await request.body()
        expanded: list[dict[str, str]] = []
        if request.method == "POST" and path.strip("/") == "runs":
            # Ideogram 4 reads JSON captions only: expand a plain prompt for it (server/magic_prompt.py).
            try:
                body = json.loads(content)
            except ValueError:
                body = None
            graph = body.get("graph") if isinstance(body, dict) else None
            if isinstance(graph, dict) and any(isinstance(n, dict) and n.get("type") == "LoadCheckpoint" for n in graph.get("nodes", [])):
                async def models() -> dict:
                    r = await gateway.client.get(f"{base}/img/v1/models", headers={"X-Nexus-Gateway": secret}, timeout=30)
                    r.raise_for_status()
                    return r.json()
                try:
                    expanded = await images.magic.expand_graph(body, await images.magic.families(models))
                except MagicPromptError as e:
                    return JSONResponse({"error": "invalid", "message": str(e)}, status_code=400)
                except httpx.HTTPError as e:
                    return JSONResponse({"error": "not_serving", "message": f"the image server didn't answer: {e}"}, status_code=502)
                if expanded:
                    content = json.dumps(body).encode()
                    headers["Content-Type"] = "application/json"
        try:
            upstream = await gateway.client.send(gateway.client.build_request(
                request.method, url, content=content, headers=headers), stream=True)
        except httpx.HTTPError as e:
            return JSONResponse({"error": "not_serving", "message": f"the image server didn't answer: {e}"}, status_code=502)
        # The event stream goes through as it arrives: StreamingResponse sends each chunk when the server does.
        extra = {"Cache-Control": "no-cache"} if path.endswith("/events") else {}
        if expanded:                             # which prompts were expanded, and how
            extra["X-Nexus-Magic-Prompt"] = ",".join(f"{e['node']}={e['via']}" for e in expanded)
        return StreamingResponse(upstream.aiter_bytes(), status_code=upstream.status_code,
                                 media_type=upstream.headers.get("content-type", "application/json"),
                                 headers=extra or None,
                                 background=BackgroundTask(upstream.aclose))

    app.state.ui_active = False

    @app.get("/v1/capabilities")
    def get_capabilities() -> dict[str, Any]:
        return plugins.capabilities(bridge_enabled=bridge is not None, ui_enabled=app.state.ui_active)

    @app.get("/healthz")
    def healthz() -> dict:
        caps = plugins.capabilities(bridge_enabled=bridge is not None, ui_enabled=app.state.ui_active)
        return {
            "ok": True,
            "version": __version__,
            "nodes": {i: st.online for i, st in cluster.nodes.items()},
            "bridge": bridge is not None,
            "ui": app.state.ui_active,
            "edition": caps["edition"],
        }

    # Mount UI last so its catch-all SPA route never shadows /v1/*, /llm/*, /img/*, or /healthz.
    app.state.ui_active = mount_ui(
        app,
        cfg=cfg,
        cluster=cluster,
        scheduler=scheduler,
        inference=inference,
        gateway=gateway,
        images=images,
        tracking=tracking,
        local_store=local_store,
        reviver=reviver,
        public_url=public,
        ui_dir=ui_dir,
    )

    return app

"""The image server's HTTP API, under /img/v1 (the Diffuse Design doc, "Endpoints"). It's reached only through the
coordinator's gateway, which checks the client's key and adds a shared secret header the server checks in turn;
the node's firewall admits the coordinator alone. Errors are {"error": code, "message": text}."""
from __future__ import annotations

import asyncio
import hmac
import json
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from .engine import TERMINAL, Engine
from .graph import CATALOGUE, GraphError
from .library import Library

PREFIX = "/img/v1"
SECRET_HEADER = "X-Nexus-Gateway"
UPLOAD_MAX = 50 << 20
KEEPALIVE_S = 15


def err(status: int, code: str, message: str, **extra) -> JSONResponse:
    return JSONResponse({"error": code, "message": message, **extra}, status_code=status)


def create_app(models_dir: Path, data_dir: Path, secret: str | None, engine: Engine | None = None,
               allow: set[str] | None = None) -> FastAPI:
    """`allow`: the addresses that may connect (the coordinator's), checked before the secret. A second lock beside
    the node's firewall, which a third-party one (forge's Norton) can leave without effect."""
    library = Library(models_dir)
    engine = engine or Engine(library, data_dir)
    app = FastAPI(title="nexus-diffuse")
    app.state.engine = engine

    @app.middleware("http")
    async def gateway_only(request: Request, call_next):
        peer = request.client.host if request.client else ""
        if allow and peer not in allow and peer not in ("127.0.0.1", "::1"):
            return err(403, "key", "only the Nexus coordinator may connect to this server")
        if secret and not hmac.compare_digest(request.headers.get(SECRET_HEADER, ""), secret):
            return err(401, "key", "only the Nexus gateway may call this server")
        return await call_next(request)

    @app.get(PREFIX + "/nodes")
    def nodes() -> dict:
        return CATALOGUE

    @app.get(PREFIX + "/models")
    def models() -> dict:
        return library.listing()

    @app.get(PREFIX + "/status")
    def status() -> dict:
        return engine.status()

    @app.post(PREFIX + "/uploads")
    async def upload(request: Request):
        body = await request.body()
        if not body:
            return err(400, "invalid", "send the PNG or JPEG as the request body")
        if len(body) > UPLOAD_MAX:
            return err(413, "invalid", f"uploads are {UPLOAD_MAX >> 20} MB at most")
        try:
            return await asyncio.to_thread(engine.save_upload, body)
        except ValueError as e:
            return err(400, "invalid", str(e))

    @app.post(PREFIX + "/runs")
    async def queue_run(request: Request):
        try:
            body = json.loads(await request.body())
        except ValueError:
            return err(400, "invalid", "the body must be JSON: {graph: {nodes, links}}")
        try:
            run, position = await asyncio.to_thread(engine.submit, body)
        except GraphError as e:
            return err(400, "invalid", "the graph can't run: " + str(e), nodes=e.nodes)
        return {"run": run.id, "position": position}

    @app.get(PREFIX + "/runs/{run_id}/events")
    async def events(run_id: str):
        run = engine.runs.get(run_id)
        if run is None:
            return err(404, "not_found", f"there is no run {run_id} (runs are kept a day)")

        async def stream():
            sent = 0
            while True:
                new = await asyncio.to_thread(run.wait, sent, KEEPALIVE_S)
                if not new:
                    yield ": still here\n\n"
                    continue
                for kind, data in new:
                    yield f"event: {kind}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"
                sent += len(new)
                if new[-1][0] in TERMINAL:
                    return
        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post(PREFIX + "/runs/{run_id}/cancel")
    def cancel(run_id: str):
        if not engine.cancel(run_id):
            return err(404, "not_found", f"there is no run {run_id}")
        return {"ok": True}

    @app.get(PREFIX + "/images/{image_id}")
    def image(image_id: str):
        path = engine.image_path(image_id)
        if path is None:
            return err(404, "not_found", "no such image (outputs are kept 24 hours)")
        return FileResponse(path, media_type="image/png")

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    return app

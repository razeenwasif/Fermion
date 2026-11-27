"""Diffuse's image server from the coordinator's side (server/images.py): serving it as a pinned job with a secret,
and /img/v1 through the gateway to a stand-in image server (the server itself is tested in test_diffuse*.py)."""
import json
import time

import httpx
from fastapi.testclient import TestClient

from nexus_cluster.models import Job
from nexus_cluster.server.app import create_app as create_server
from nexus_cluster.server.config import ClusterConfig, NodeConfig


def stack(tmp_path):
    cfg = ClusterConfig(nodes=[NodeConfig("forge", "http://forge.test:7421", "forge", accent="copper")], interconnect="loopback", token="t")
    app = create_server(cfg, data_dir=tmp_path / "server")
    return app, TestClient(app), {"Authorization": f"Bearer {app.state.gateway.key}"}


def running_job(app, secret="s3cret"):
    job = Job(id="j-img1", name="serve images", kind="serve", tool="nexus-diffuse", args=["--port", "7430"], command="nexus-diffuse",
              project=None, project_name="", accelerator="cuda", gpu_memory_gb=12, cpus=2, time_limit_hours=None, pull_outputs=False,
              notify=False, pin_node="forge", node="forge", status="running", meta={"service": "images", "secret": secret},
              created_at=time.time(), started_at=time.time())
    app.state.scheduler.store.put(job)
    return job


def image_server(seen):
    """Stands in for nexus-diffuse on forge: it checks the gateway's secret and answers like the real one."""
    def handle(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.headers.get("x-nexus-gateway") != "s3cret":
            return httpx.Response(401, json={"error": "key", "message": "only the Nexus gateway"})
        if req.url.path == "/img/v1/runs/r1/events":
            return httpx.Response(200, content=b'event: started\ndata: {}\n\nevent: done\ndata: {"seconds":1.5}\n\n',
                                  headers={"content-type": "text/event-stream"})
        if req.url.path == "/img/v1/runs":
            return httpx.Response(200, json={"run": "r1", "position": 0, "got": json.loads(req.content)})
        if req.url.path == "/img/v1/images/x":
            return httpx.Response(200, content=b"\x89PNG...", headers={"content-type": "image/png"})
        return httpx.Response(200, json={"path": req.url.path})
    return handle


def test_not_serving_until_started_and_the_key_is_checked_first(tmp_path):
    app, client, auth = stack(tmp_path)
    r = client.get("/img/v1/nodes")
    assert r.status_code == 401 and r.json()["error"] == "key"
    assert client.get("/img/v1/nodes", headers={"Authorization": "Bearer t"}).status_code == 401   # not the cluster token
    r = client.get("/img/v1/nodes", headers=auth)
    assert r.status_code == 503 and r.json()["error"] == "not_serving"


def test_requests_reach_forge_with_the_secret_and_streams_pass_through(tmp_path):
    app, client, auth = stack(tmp_path)
    running_job(app)
    seen = []
    app.state.gateway.client = httpx.AsyncClient(transport=httpx.MockTransport(image_server(seen)))
    assert client.get("/img/v1/models?x=1", headers=auth).json() == {"path": "/img/v1/models"}
    assert str(seen[-1].url) == "http://forge.test:7430/img/v1/models?x=1" and seen[-1].headers["x-nexus-gateway"] == "s3cret"
    assert "authorization" not in seen[-1].headers            # the client's key stays at the gateway
    r = client.post("/img/v1/runs", headers=auth, json={"graph": {"nodes": [], "links": []}})
    assert r.json()["got"] == {"graph": {"nodes": [], "links": []}}
    ev = client.get("/img/v1/runs/r1/events", headers=auth)
    assert ev.headers["content-type"].startswith("text/event-stream") and b"event: done" in ev.content
    png = client.get("/img/v1/images/x", headers=auth)
    assert png.headers["content-type"] == "image/png" and png.content.startswith(b"\x89PNG")


def test_serving_images_is_a_pinned_job_with_its_own_secret_kept_apart_from_llm_serves(tmp_path):
    import asyncio
    from nexus_cluster.models import NodeInfo, NodeModels
    app, client, auth = stack(tmp_path)
    images, inference = app.state.images, app.state.inference
    st = app.state.cluster.nodes["forge"]
    st.info = NodeInfo(id="forge", name="forge", role="head", accent="copper", accelerator="cuda", hardware="RTX 4090",
                       gpu_memory_gb=22.5, ram_gb=64, cpu_threads=16, os="Windows 11", agent_version="0.1.0")
    st.failures = 0                                             # as after a successful poll

    async def no_refresh(force=False):
        return None
    inference.refresh = no_refresh
    inference.node_models = {"forge": NodeModels(models=[], downloads=[], tools={"nexus-diffuse": "python -m nexus_cluster.diffuse"},
                                                 images={"checkpoints": [{"name": "sd_xl_base_1.0.safetensors", "family": "sdxl", "bytes": 6938078334}]})}
    job = asyncio.run(images.serve("forge"))
    assert (job.tool, job.pin_node, job.kind, job.gpu_memory_gb) == ("nexus-diffuse", "forge", "serve", 20.0)   # room for Ideogram 4
    assert len(job.meta["secret"]) >= 24 and "--port" in job.args
    assert inference._serving_jobs() == []                      # not the LLM being served
    state = asyncio.run(images.state())
    assert state["serving"]["status"] == "queued" and state["nodes"] == ["forge"]
    assert state["models"]["forge"]["checkpoints"][0]["family"] == "sdxl"
    try:
        asyncio.run(images.serve("forge"))
        raise AssertionError("served twice")
    except Exception as e:
        assert "already" in str(e)


def test_the_secret_goes_to_the_agent_in_the_environment_not_the_arguments(tmp_path):
    from nexus_cluster.models import RunRequest
    from nexus_cluster.agent.runner import redact_key
    req = RunRequest(job_id="j1", tool="nexus-diffuse", args=["--port", "7430"], env={"NEXUS_DIFFUSE_SECRET": "s3cret"})
    assert "s3cret" not in " ".join(req.args) and "s3cret" not in redact_key(" ".join([req.tool, *req.args]))
    from nexus_cluster.agent.models import tool_argv, DIFFUSE_PYTHON
    assert tool_argv("nexus-diffuse") == ([str(DIFFUSE_PYTHON), "-m", "nexus_cluster.diffuse"] if DIFFUSE_PYTHON.exists() else None)

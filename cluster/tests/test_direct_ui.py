"""Tests for Phase 1 Zero-Firebase Direct Mode UI endpoints, SSE stream, auth cookies, and static SPA."""
from __future__ import annotations

import json
import time

from fastapi.testclient import TestClient

from nexus_cluster.models import Job, TrackChunk
from nexus_cluster.server.app import create_app
from nexus_cluster.server.config import ClusterConfig, NodeConfig


def _make_ui_dir(tmp_path):
    ui = tmp_path / "dist"
    (ui / "assets").mkdir(parents=True)
    (ui / "index.html").write_text(
        "<!doctype html><html><head><title>Nexus</title></head><body><div id='root'></div></body></html>",
        encoding="utf-8",
    )
    (ui / "assets" / "app.js").write_text("console.log('nexus');", encoding="utf-8")
    return ui


def _cfg(token: str | None = "secret", request_token: str | None = "req") -> ClusterConfig:
    return ClusterConfig(
        nodes=[NodeConfig("node1", "http://192.0.2.10:7421", "node1", "head", "copper")],
        interconnect="1 GbE",
        token=token,
        request_token=request_token,
    )


def test_spa_serving_and_security(tmp_path):
    ui = _make_ui_dir(tmp_path)
    (tmp_path / "secret.txt").write_text("do not leak", encoding="utf-8")
    app = create_app(_cfg(token=None, request_token=None), data_dir=tmp_path / "data", ui_dir=ui)
    client = TestClient(app)

    r = client.get("/")
    assert r.status_code == 200
    assert '<script>window.__NEXUS_MODE__="direct";</script>' in r.text

    # Client-side route falls back to index.html with injected mode script
    r_spa = client.get("/mission")
    assert r_spa.status_code == 200
    assert 'window.__NEXUS_MODE__="direct"' in r_spa.text

    # Asset serving + immutable cache header
    r_js = client.get("/assets/app.js")
    assert r_js.status_code == 200
    assert "console.log('nexus')" in r_js.text
    assert "immutable" in r_js.headers.get("cache-control", "")

    # Missing static file with extension returns 404 (not index.html)
    assert client.get("/missing.png").status_code == 404

    # Path traversal blocked
    assert client.get("/../secret.txt").status_code == 404

    # Reserved API prefixes are never shadowed by SPA fallback
    assert client.get("/healthz").json()["ui"] is True
    assert client.get("/healthz").json()["edition"] == "core"
    assert client.get("/v1/does-not-exist").status_code == 404


def test_ui_auth_and_session_cookie(tmp_path):
    ui = _make_ui_dir(tmp_path)
    # Open mode (no token configured)
    open_app = create_app(_cfg(token=None, request_token=None), data_dir=tmp_path / "open", ui_dir=ui)
    open_client = TestClient(open_app)
    a_open = open_client.get("/v1/ui/auth").json()
    assert a_open == {
        "auth_required": False,
        "authenticated": True,
        "role": "admin",
        "edition": "core",
        "core_repo": "Fermion",
        "pro_repo": "Fermion-Pro",
    }
    assert open_client.get("/v1/ui/snapshot").status_code == 200

    # Protected mode (token + request_token)
    app = create_app(_cfg(token="secret", request_token="req"), data_dir=tmp_path / "auth", ui_dir=ui)
    client = TestClient(app)

    a0 = client.get("/v1/ui/auth").json()
    assert a0["auth_required"] is True and a0["authenticated"] is False and a0["role"] is None
    assert client.get("/v1/ui/snapshot").status_code == 401

    # Wrong token fails
    assert client.post("/v1/ui/session", json={"token": "nope"}).status_code == 401

    # Request token gives limited role (403 on full-only endpoints)
    r_req = client.post("/v1/ui/session", json={"token": "req"})
    assert r_req.status_code == 200
    assert r_req.json()["role"] == "request"
    assert client.get("/v1/ui/snapshot").status_code == 403

    # Full token sets HttpOnly cookie and unlocks /v1/ui/snapshot
    r_ok = client.post("/v1/ui/session", json={"token": "secret"})
    assert r_ok.status_code == 200
    assert r_ok.json()["authenticated"] is True and r_ok.json()["role"] == "admin"
    assert client.get("/v1/ui/snapshot").status_code == 200

    # Logout clears session
    assert client.delete("/v1/ui/session").status_code == 200
    assert client.get("/v1/ui/snapshot").status_code == 401


def test_snapshot_and_sse_stream(tmp_path):
    app = create_app(_cfg(token=None, request_token=None), data_dir=tmp_path / "data")
    client = TestClient(app)

    snap = client.get("/v1/ui/snapshot").json()
    assert len(snap["pods"]) == 1
    assert snap["pods"][0]["pod_id"] == "node1"
    assert snap["runs"] == []
    assert snap["artifacts"] == []
    assert snap["notifications"] == []
    assert snap["models"] == []
    assert snap["model_versions"] == []

    with client.stream("GET", "/v1/ui/stream") as resp:
        assert resp.status_code == 200
        lines = []
        for line in resp.iter_lines():
            lines.append(line)
            if line == "" and any(x.startswith("data:") for x in lines):
                break
        assert any(x == "event: snapshot" for x in lines)
        data_line = next(x for x in lines if x.startswith("data:"))
        payload = json.loads(data_line[len("data:"):].strip())
        assert payload["pods"][0]["pod_id"] == "node1"


def test_delete_job_points_and_artifact_files(tmp_path):
    app = create_app(_cfg(token=None, request_token=None), data_dir=tmp_path / "data")
    sched = app.state.scheduler
    track = app.state.tracking

    base_job = dict(
        command="echo hi",
        project=None,
        project_name="",
        accelerator="cpu",
        gpu_memory_gb=0.0,
        cpus=1,
        time_limit_hours=None,
        pull_outputs=False,
        notify=False,
        node="node1",
        created_at=time.time(),
    )
    running = Job(id="j-run1", name="running-job", status="running", **base_job)
    done = Job(id="j-done1", name="done-job", status="finished", **base_job)
    sched.store.put(running)
    sched.store.put(done)

    track.store.ingest(
        "j-done1",
        TrackChunk(
            job="\n".join([
                json.dumps({"k": "init", "name": "done-job", "project": "p1", "t": 100.0}),
                json.dumps({"k": "log", "step": 1, "data": {"loss": 0.8}, "t": 101.0}),
                json.dumps({"k": "log", "step": 2, "data": {"loss": 0.4}, "t": 102.0}),
                json.dumps({
                    "k": "artifact", "name": "ckpt", "type": "model", "digest": "abc123def456",
                    "dir": "/tmp/ckpt", "size": 1024, "aliases": ["best"],
                    "files": [{"path": "weights.safetensors", "size": 1024, "sha256": "deadbeef"}],
                    "t": 103.0,
                }),
                json.dumps({"k": "finish", "exit_code": 0, "steps": 2, "t": 104.0}),
            ]),
            agent="",
            next_offset=100,
            next_agent_offset=0,
            done=True,
        ),
    )

    client = TestClient(app)

    # Cannot delete running job; finished job deletes cleanly
    assert client.delete("/v1/jobs/j-run1").status_code == 409
    assert client.delete("/v1/jobs/j-done1").status_code == 200
    assert client.delete("/v1/jobs/j-done1").status_code == 404

    # Tracked points query
    pts = client.get("/v1/jobs/j-done1/points", params={"metric": "loss", "lo": 1, "hi": 2})
    assert pts.status_code == 200
    assert pts.json()["step"] == [1.0, 2.0]
    assert pts.json()["value"] == [0.8, 0.4]
    assert pts.json()["exact"] is True

    # Artifact files query
    af = client.get("/v1/ui/artifacts/ckpt/v0/files")
    assert af.status_code == 200
    assert af.json()["files"][0]["path"] == "weights.safetensors"


def test_start_node_and_remote_models(tmp_path):
    app = create_app(_cfg(token=None, request_token=None), data_dir=tmp_path / "data")
    calls = []

    async def fake_start(node_id: str):
        calls.append(node_id)
        return True, f"Started {node_id}"

    app.state.reviver.start = fake_start
    app.state.gateway.catalog = {"openai/gpt-4o-mini": {"name": "GPT-4o mini", "context": 128000}}
    client = TestClient(app)

    assert client.post("/v1/nodes/unknown/start").status_code == 404
    r_start = client.post("/v1/nodes/node1/start")
    assert r_start.status_code == 200
    assert r_start.json() == {"ok": True, "message": "Started node1"}
    assert calls == ["node1"]

    r_add = client.post("/v1/inference/remote", json={"action": "add", "model": "openai/gpt-4o-mini"})
    assert r_add.status_code == 200
    assert "openai/gpt-4o-mini" in app.state.gateway.remote

    r_rem = client.post("/v1/inference/remote", json={"action": "remove", "model": "openai/gpt-4o-mini"})
    assert r_rem.status_code == 200
    assert "openai/gpt-4o-mini" not in app.state.gateway.remote


def test_local_notifications_and_model_registry(tmp_path):
    app = create_app(_cfg(token=None, request_token=None), data_dir=tmp_path / "data")
    store = app.state.local_store
    client = TestClient(app)

    n1 = store.add_notification({"kind": "job", "level": "success", "title": "Run 1 done", "body": "ok", "job_id": "j-1"})
    n2 = store.add_notification({"kind": "job", "level": "error", "title": "Run 2 failed", "body": "oom", "job_id": "j-2"})

    listed = client.get("/v1/notifications").json()
    assert len(listed) == 2
    assert {n["id"] for n in listed} == {n1["id"], n2["id"]}
    assert all(not n["read"] for n in listed)

    assert client.post(f"/v1/notifications/{n1['id']}/read").status_code == 200
    assert next(n for n in client.get("/v1/notifications").json() if n["id"] == n1["id"])["read"] is True

    assert client.post("/v1/notifications/read-all").json()["updated"] == 1
    assert all(n["read"] for n in client.get("/v1/notifications").json())

    assert client.delete("/v1/notifications").json()["deleted"] == 2
    assert client.get("/v1/notifications").json() == []

    # Model registry lifecycle
    v1 = client.post("/v1/registry/versions", json={
        "new_model_name": "qwen-lora",
        "run_id": "j-1",
        "pod_id": "node1",
        "artifact": {"name": "ckpt", "version": 0, "digest": "abc", "type": "model", "node": "node1"},
        "summary": {"eval/loss": 0.42},
        "notes": "first",
        "tags": ["lora"],
    }).json()
    v2 = client.post("/v1/registry/versions", json={
        "model_id": v1["model_id"],
        "run_id": "j-2",
        "pod_id": "node1",
        "summary": {"eval/loss": 0.35},
    }).json()
    assert v2["version"] == 2

    # Promote v1 -> staging -> production, then v2 -> staging -> production (auto-archives v1)
    assert client.patch(f"/v1/registry/versions/{v1['id']}/stage", json={"stage": "staging"}).status_code == 200
    assert client.patch(f"/v1/registry/versions/{v1['id']}/stage", json={"stage": "production"}).status_code == 200
    # Illegal direct candidate -> production
    assert client.patch(f"/v1/registry/versions/{v2['id']}/stage", json={"stage": "production"}).status_code == 409
    assert client.patch(f"/v1/registry/versions/{v2['id']}/stage", json={"stage": "staging"}).status_code == 200
    assert client.patch(f"/v1/registry/versions/{v2['id']}/stage", json={"stage": "production"}).status_code == 200

    reg = client.get("/v1/registry/models").json()
    assert reg["models"][0]["production_version_id"] == v2["id"]
    stages = {v["id"]: v["stage"] for v in reg["versions"]}
    assert stages[v1["id"]] == "archived" and stages[v2["id"]] == "production"

    assert client.delete(f"/v1/registry/versions/{v2['id']}").status_code == 200
    reg_after = client.get("/v1/registry/models").json()
    assert reg_after["models"][0]["production_version_id"] is None
    assert reg_after["models"][0]["version_count"] == 1

    assert client.delete(f"/v1/registry/models/{v1['model_id']}").status_code == 200
    assert client.get("/v1/registry/models").json() == {"models": [], "versions": []}

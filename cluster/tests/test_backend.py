import time

import httpx
import pytest
from fastapi.testclient import TestClient

from nexus_cluster.agent.app import create_app as create_agent
from nexus_cluster.models import NodeHealth, NodeInfo, NodeMetrics
from nexus_cluster.server.app import OFFLINE_AFTER, Cluster, create_app as create_server
from nexus_cluster.server.config import ClusterConfig, NodeConfig

TOKEN = "t0ken"


# ---------- agent ----------

@pytest.fixture(scope="module")
def agent(tmp_path_factory):
    return TestClient(create_agent("forge", "forge", "head", "copper", TOKEN, work_dir=tmp_path_factory.mktemp("work")))


def auth():
    return {"Authorization": f"Bearer {TOKEN}"}


def test_agent_requires_token(agent):
    assert agent.get("/v1/info").status_code == 401
    assert agent.get("/v1/info", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert agent.get("/healthz").status_code == 200


def test_agent_info_and_metrics(agent):
    info = NodeInfo.model_validate(agent.get("/v1/info", headers=auth()).json())
    assert info.id == "forge" and info.role == "head" and info.cpu_threads > 0 and info.ram_gb > 0
    m = NodeMetrics.model_validate(agent.get("/v1/metrics", headers=auth()).json())
    assert 0 <= m.cpu_utilization <= 1
    assert 0 < m.ram_used_gb <= m.ram_total_gb
    assert m.uptime_s > 0
    if m.gpu_utilization is not None:
        assert 0 <= m.gpu_utilization <= 1


def test_agent_health(agent):
    h = NodeHealth.model_validate(agent.get("/v1/health", headers=auth()).json())
    ids = [c.id for c in h.checks]
    assert h.node_id == "forge" and "agent" in ids and "disk" in ids and "link" in ids
    assert all(c.status in ("pass", "warn", "fail") for c in h.checks)


# ---------- server ----------

INFO_A = NodeInfo(id="a", name="a", role="head", accent="copper", accelerator="cuda", hardware="GPU box", gpu_memory_gb=24,
                  ram_gb=64, cpu_threads=16, os="Linux", agent_version="0.1.0").model_dump()
METRICS = NodeMetrics(gpu_utilization=0.5, gpu_memory_used_gb=4, gpu_memory_total_gb=24, cpu_utilization=0.25, ram_used_gb=8,
                      ram_total_gb=64, temperature_c=60, power_w=200, uptime_s=100).model_dump()
HEALTH_A = {"node_id": "a", "checks": [{"id": "agent", "title": "Duet agent running", "detail": "v0.1.0"}]}


def fake_agents(request: httpx.Request) -> httpx.Response:
    assert request.headers.get("authorization") == f"Bearer {TOKEN}"
    if request.url.host == "b":
        raise httpx.ConnectError("down", request=request)
    return httpx.Response(200, json={"/v1/info": INFO_A, "/v1/metrics": METRICS, "/v1/health": HEALTH_A}[request.url.path])


def make_cluster() -> Cluster:
    cfg = ClusterConfig(nodes=[NodeConfig("a", "http://a:7421", "a", "head", "copper"),
                               NodeConfig("b", "http://b:7421", "b", "worker", "lavender")],
                        interconnect="1 GbE", token=TOKEN)
    c = Cluster(cfg)
    c.transport = httpx.MockTransport(fake_agents)
    return c


async def test_cluster_tracks_online_and_offline():
    c = make_cluster()
    for st in c.nodes.values():
        await c.poll_node(st)
    snap = c.snapshot()
    by_id = {n.id: n for n in snap.nodes}
    assert by_id["a"].online and by_id["a"].hardware == "GPU box"
    assert not by_id["b"].online and by_id["b"].hardware == "Agent not reachable yet"
    assert set(snap.metrics) == {"a"}
    health = {h.node_id: h for h in c.health()}
    assert health["b"].checks[0].status == "fail"
    assert health["a"].checks[0].id == "agent"


async def test_node_goes_offline_after_repeated_failures():
    c = make_cluster()
    a = c.nodes["a"]
    await c.poll_node(a)
    assert a.online
    a.cfg.url = "http://b:7421"   # now unreachable
    for i in range(OFFLINE_AFTER):
        assert a.online
        await c.poll_node(a)
    assert not a.online
    assert a.http is None          # its connection pool was dropped
    a.cfg.url = "http://a:7421"    # agent back
    await c.poll_node(a)
    assert a.online


def test_history_rolls_up_per_minute(monkeypatch):
    c = make_cluster()
    st = c.nodes["a"]
    m = NodeMetrics.model_validate(METRICS)
    now = [1_000_000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    for _ in range(3):
        st.record(m)
    now[0] += 60
    st.record(m.model_copy(update={"gpu_utilization": 1.0}))
    assert list(st.history) == [0.5]


def test_server_endpoints(tmp_path):
    cfg = ClusterConfig(nodes=[NodeConfig("x", "http://127.0.0.1:9", "x")], interconnect="1 GbE", token=TOKEN)
    with TestClient(create_server(cfg, data_dir=tmp_path)) as client:
        assert client.get("/v1/cluster").status_code == 401
        snap = client.get("/v1/cluster", headers=auth()).json()
        assert snap["nodes"][0]["id"] == "x" and snap["nodes"][0]["online"] is False
        assert snap["interconnect"] == "1 GbE"
        assert client.get("/v1/jobs", headers=auth()).json() == []
        assert client.post("/v1/jobs", headers=auth(), json={}).status_code == 422
        assert client.get("/healthz").json()["ok"] is True

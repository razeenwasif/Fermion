"""One endpoint for every model (server/gateway.py): routing by model name, OpenRouter with a key that stays on the
coordinator, streaming passed through, and what the app is told."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from nexus_cluster.server.app import create_app as create_server
from nexus_cluster.server.config import ClusterConfig, NodeConfig
from nexus_cluster.server.gateway import DEFAULT_REMOTE, OPENROUTER, Gateway

ULTRA = DEFAULT_REMOTE[0]
OR_KEY = "sk-or-v1-test"
SSE = b'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\ndata: {"choices":[{"delta":{"content":"lo"}}]}\n\ndata: [DONE]\n\n'


def upstream(seen):
    """Stands in for OpenRouter and a llama-server; records each request."""
    def handle(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        url = str(req.url)
        if url == f"{OPENROUTER}/models":
            return httpx.Response(200, json={"data": [{"id": ULTRA, "name": "NVIDIA: Nemotron 3 Ultra (free)", "context_length": 1000000},
                                                      {"id": "openai/gpt-oss-20b:free", "name": "gpt-oss-20b (free)"}]})
        if url == f"{OPENROUTER}/key":
            ok = req.headers.get("authorization") == f"Bearer {OR_KEY}"
            return httpx.Response(200, json={"data": {"is_free_tier": True, "usage": 0}}) if ok else httpx.Response(401)
        body = json.loads(req.content)
        if body.get("stream"):
            return httpx.Response(200, content=SSE, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={"choices": [{"message": {"content": f"hi from {req.url.host}"}}], "model": body["model"]})
    return handle


@pytest.fixture
def gw(tmp_path):
    cfg = ClusterConfig(nodes=[NodeConfig("mac", "http://agent.test", "mac", accent="lavender")], interconnect="loopback", token="t")
    app = create_server(cfg, data_dir=tmp_path / "server")
    gateway: Gateway = app.state.gateway
    seen = []
    gateway.client = httpx.AsyncClient(transport=httpx.MockTransport(upstream(seen)))
    gateway.key_file = tmp_path / "openrouter-key"
    client = TestClient(app)
    auth = {"Authorization": f"Bearer {gateway.key}"}
    return client, gateway, seen, auth, tmp_path


def chat(client, auth, model, **kw):
    return client.post("/llm/v1/chat/completions", headers=auth, json={"model": model, "messages": [{"role": "user", "content": "hi"}], **kw})


def test_the_endpoint_has_its_own_key_that_survives_restarts(gw, tmp_path):
    client, gateway, _, auth, tmp = gw
    assert gateway.key.startswith("nx-") and (tmp / "server" / "gateway-key").read_text() == gateway.key
    assert client.get("/llm/v1/models").status_code == 401
    assert client.get("/llm/v1/models", headers={"Authorization": "Bearer t"}).status_code == 401   # not the cluster token
    again = Gateway(gateway.inference, tmp / "server")
    assert again.key == gateway.key
    r = client.get("/llm/v1/models", headers=auth).json()
    assert [m["id"] for m in r["data"]] == [ULTRA]                  # nothing served yet: just the OpenRouter models


def test_openrouter_needs_your_key_on_the_coordinator(gw):
    client, gateway, seen, auth, tmp = gw
    r = chat(client, auth, ULTRA)
    assert r.status_code == 503 and r.json()["error"]["code"] == "no_openrouter_key" and not seen
    gateway.key_file.write_text(OR_KEY + "\n")
    r = chat(client, auth, ULTRA)
    assert r.status_code == 200 and r.json()["choices"][0]["message"]["content"] == "hi from openrouter.ai"
    sent = seen[-1]
    assert str(sent.url) == f"{OPENROUTER}/chat/completions" and sent.headers["authorization"] == f"Bearer {OR_KEY}"
    assert sent.headers["x-title"] == "Nexus" and json.loads(sent.content)["model"] == ULTRA
    assert gateway.state()["remote"][0]["today"] == 1


def test_streaming_passes_through_unchanged(gw):
    client, gateway, _, auth, _ = gw
    gateway.key_file.write_text(OR_KEY)
    r = chat(client, auth, ULTRA, stream=True)
    assert r.headers["content-type"].startswith("text/event-stream") and r.content == SSE


def test_an_unknown_model_says_what_there_is(gw):
    client, _, _, auth, _ = gw
    r = chat(client, auth, "llama-9000")
    assert r.status_code == 404 and r.json()["error"]["code"] == "model_not_found" and ULTRA in r.json()["error"]["message"]


def test_the_served_model_goes_to_its_node_with_the_serves_own_key(tmp_path):
    head = SimpleNamespace(tool="llama-server", status="running", pin_node="forge", meta={"model": "Qwen3-8B-Q4_K_M", "api_key": "serve-key"})
    inf = SimpleNamespace(_serving_jobs=lambda: [head], cluster=SimpleNamespace(nodes={"forge": object()}),
                          reach_host=lambda st: "192.0.2.200")
    g = Gateway(inf, tmp_path)
    where, base, headers = g.route("Qwen3-8B-Q4_K_M")
    assert (where, base, headers) == ("cluster", "http://192.0.2.200:8080/v1", {"Authorization": "Bearer serve-key"})
    assert [m["id"] for m in g.models()] == ["Qwen3-8B-Q4_K_M", ULTRA]
    head.status = "queued"                                           # not up yet: not offered
    assert g.route("Qwen3-8B-Q4_K_M") is None


def test_adding_models_checks_openrouter_and_the_state_never_has_your_key(gw):
    client, gateway, _, auth, _ = gw
    gateway.key_file.write_text(OR_KEY)
    asyncio.run(gateway.refresh(force=True))
    assert gateway.daily_limit() == 50 and gateway.state()["openrouter"]["connected"]
    gateway.add("openai/gpt-oss-20b:free")
    with pytest.raises(ValueError, match="no model"):
        gateway.add("someone/made-up-model")
    st = gateway.state()
    assert [m["id"] for m in st["remote"]] == [ULTRA, "openai/gpt-oss-20b:free"]
    assert st["remote"][0]["name"] == "NVIDIA: Nemotron 3 Ultra (free)" and st["remote"][0]["context"] == 1000000
    assert OR_KEY not in json.dumps(st)
    gateway.remove(ULTRA)
    assert [m["id"] for m in Gateway(gateway.inference, gateway.state_file.parent).state()["remote"]] == ["openai/gpt-oss-20b:free"]
    gateway.key_file.write_text("sk-or-v1-revoked")
    asyncio.run(gateway.refresh(force=True))
    assert not gateway.state()["openrouter"]["connected"] and "doesn't accept" in gateway.state()["openrouter"]["error"]

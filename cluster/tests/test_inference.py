"""Inference: GGUF metadata, the model library, serving plans, and serving through the scheduler."""
import json
import os
import struct
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from nexus_cluster.agent.app import create_app as create_agent
from nexus_cluster.agent.models import ModelLibrary, describe
from nexus_cluster.models import NodeInfo, NodeModels
from nexus_cluster.server.app import create_app as create_server
from nexus_cluster.server.config import ClusterConfig, NodeConfig
from nexus_cluster.server.inference import Inference
from nexus_cluster.server.store import JobStore

TOKEN = "t0ken"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def gguf_bytes(meta: dict, tokens: int = 1000) -> bytes:
    """A GGUF v3 header with no tensors: enough for the metadata reader."""
    def s(text: str) -> bytes:
        b = text.encode()
        return struct.pack("<Q", len(b)) + b

    kvs = []
    for key, value in meta.items():
        if isinstance(value, str):
            kvs.append(s(key) + struct.pack("<I", 8) + s(value))
        else:
            kvs.append(s(key) + struct.pack("<II", 4, value))           # uint32
    vocab = s("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, tokens) + b"".join(s(f"tok{i}") for i in range(tokens))
    scores = s("tokenizer.ggml.scores") + struct.pack("<IIQ", 9, 6, tokens) + b"\0" * 4 * tokens
    kvs += [vocab, scores]
    return b"GGUF" + struct.pack("<IQQ", 3, 0, len(kvs)) + b"".join(kvs)


LLAMA_8B = {"general.architecture": "llama", "general.name": "Llama 3.1 8B Instruct", "general.file_type": 15,
            "llama.block_count": 32, "llama.context_length": 131072, "llama.embedding_length": 4096,
            "llama.attention.head_count": 32, "llama.attention.head_count_kv": 8}


def write_model(folder: Path, name: str, meta: dict, pad_mb: int = 0) -> Path:
    path = folder / name
    path.write_bytes(gguf_bytes(meta) + b"\0" * (pad_mb << 20))
    return path


# ── GGUF and the library ─────────────────────────────────────────────────
def test_gguf_metadata(tmp_path):
    path = write_model(tmp_path, "Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf", LLAMA_8B, pad_mb=1)
    m = describe(path, path.stat().st_size)
    assert m.id == "Meta-Llama-3.1-8B-Instruct-Q4_K_M" and m.name == "Llama 3.1 8B Instruct"
    assert (m.layers, m.kv_heads, m.key_length, m.value_length) == (32, 8, 128, 128)
    assert m.quantization == "Q4_K_M" and m.context_length == 131072 and m.size_gb > 0


def test_library_lists_models_and_shards(tmp_path):
    write_model(tmp_path, "a-Q8_0.gguf", {**LLAMA_8B, "general.file_type": 7})
    write_model(tmp_path, "big-00001-of-00002.gguf", LLAMA_8B, pad_mb=1)
    write_model(tmp_path, "big-00002-of-00002.gguf", LLAMA_8B, pad_mb=1)
    (tmp_path / "notes.gguf").write_text("not a model")
    models = {m.id: m for m in ModelLibrary(tmp_path).list()}
    assert set(models) == {"a-Q8_0", "big"}
    assert models["a-Q8_0"].quantization == "Q8_0"
    assert models["big"].file == "big-00001-of-00002.gguf" and models["big"].size_gb >= 2 / 1024


def test_download_rejects_bad_urls(tmp_path):
    lib = ModelLibrary(tmp_path)
    for url in ("http://x/model.gguf", "https://x/model.bin", "https://x/"):
        with pytest.raises(ValueError):
            lib.download(url)


# ── plans ────────────────────────────────────────────────────────────────
def info(id, accel, gpu, online=True):
    return NodeInfo(id=id, name=id, role="worker", accent="neutral", accelerator=accel, hardware=id, gpu_memory_gb=gpu,
                    ram_gb=64, cpu_threads=16, os="", agent_version="", online=online)


def planner(tmp_path, models_on: dict[str, list], tools=True):
    nodes = [info("forge", "cuda", 23.5), info("mini", "appleGPU", 10.7)]
    cluster = SimpleNamespace(node_infos=lambda: nodes, nodes={}, cfg=SimpleNamespace(interconnect="1 GbE (wired)"))
    scheduler = SimpleNamespace(store=JobStore(tmp_path / "jobs.db"))
    inf = Inference(cluster, scheduler)
    all_tools = {"llama-server": "/bin/llama-server" if tools else None, "rpc-server": "/bin/rpc-server" if tools else None}
    inf.node_models = {n: NodeModels(models=ms, downloads=[], tools=all_tools) for n, ms in models_on.items()}
    return inf


def model(tmp_path, name, gb, layers=32, kv_heads=8):
    m = describe(write_model(tmp_path, name, {**LLAMA_8B, "llama.block_count": layers, "llama.attention.head_count_kv": kv_heads}), 1)
    return m.model_copy(update={"size_gb": gb})


def test_plans_prefer_one_node_when_it_fits(tmp_path):
    small = model(tmp_path, "small-Q4_K_M.gguf", 4.9)
    inf = planner(tmp_path, {"forge": [small], "mini": [small]})
    [m] = inf.catalog()
    assert sorted(m.nodes) == ["forge", "mini"]
    plans = {p.id: p for p in inf.plans(m, 8192)}
    assert set(plans) == {"single:forge", "single:mini", "split:forge+mini"}
    assert plans["single:forge"].recommended and plans["single:mini"].fits
    assert not plans["split:forge+mini"].recommended and "only worth it" in plans["split:forge+mini"].rationale
    assert plans["single:forge"].tokens_per_second > plans["single:mini"].tokens_per_second
    assert abs(plans["single:forge"].memory[0].kv_cache_gb - 1.0) < 0.01     # 32 layers × 8k × 8 heads × 256 × f16


def test_split_when_only_both_nodes_hold_it(tmp_path):
    mid = model(tmp_path, "mid-Q4_K_M.gguf", 26.0, layers=64)
    plans = {p.id: p for p in planner(tmp_path, {"forge": [mid]}).plans(mid.model_copy(update={"nodes": ["forge"]}), 4096)}
    assert not plans["single:forge"].fits and "Needs" in plans["single:forge"].rationale
    split = plans["split:forge+mini"]
    assert split.fits and split.recommended and "only way" in split.rationale
    assert split.layers[0].node_id == "forge" and split.layers[0].last + 1 == split.layers[1].first
    assert split.layers[1].last == 63 and split.tokens_per_second < 100


def test_nothing_fits_and_missing_tools(tmp_path):
    huge = model(tmp_path, "huge-Q4_K_M.gguf", 40.0, layers=80)
    plans = planner(tmp_path, {"forge": [huge]}, tools=False).plans(huge.model_copy(update={"nodes": ["forge"]}), 8192)
    assert not any(p.fits or p.recommended for p in plans)
    assert plans[0].missing_tools == ["llama-server on forge"]


# ── serving through the scheduler (in-process agent, fake llama.cpp) ─────
@pytest.fixture
def cluster(tmp_path, monkeypatch):
    home = tmp_path / "home"
    tools = home / ".duet" / "bin" / "llama.cpp"
    tools.mkdir(parents=True)
    for tool in ("llama-server", "rpc-server"):
        script = tools / tool
        script.write_text(f"#!{sys.executable}\nimport os, sys, time\n"
                          "print('args', ' '.join(sys.argv[1:]))\n"
                          "print('api key set' if os.environ.get('LLAMA_API_KEY') else 'no api key', flush=True)\n"
                          "time.sleep(120)\n")
        script.chmod(0o755)
    monkeypatch.setenv("HOME", str(home))
    models = tmp_path / "models"
    models.mkdir()
    write_model(models, "tiny-Q4_K_M.gguf", LLAMA_8B)
    agent = create_agent("mac", "mac", "worker", "lavender", TOKEN, work_dir=tmp_path / "work", models_dir=models)
    cfg = ClusterConfig(nodes=[NodeConfig("mac", "http://agent.test", "mac")], interconnect="loopback", token=TOKEN)
    server = create_server(cfg, data_dir=tmp_path / "server")
    server.state.cluster.transport = httpx.ASGITransport(app=agent)
    with TestClient(server) as client:
        deadline = time.time() + 10
        while not client.get("/healthz").json()["nodes"]["mac"]:
            assert time.time() < deadline
            time.sleep(0.2)
        yield client


@pytest.mark.skipif(os.name == "nt", reason="fake tools are shebang scripts")
def test_serve_and_stop(cluster):
    snap = cluster.get("/v1/inference", headers=AUTH).json()
    assert snap["model"]["id"] == "tiny-Q4_K_M" and snap["model"]["nodes"] == ["mac"]
    if not snap["plans"]:
        pytest.skip("this machine has no GPU the planner knows")
    plan = next(p for p in snap["plans"] if p["kind"] == "single")
    assert plan["fits"] and plan["recommended"] and not plan["missing_tools"]

    r = cluster.post("/v1/inference/serve", headers=AUTH, json={"model": "tiny-Q4_K_M", "plan": plan["id"], "context": 4096})
    assert r.status_code == 200, r.text
    assert cluster.post("/v1/inference/serve", headers=AUTH,
                        json={"model": "tiny-Q4_K_M", "plan": plan["id"]}).status_code == 409   # one model at a time
    deadline = time.time() + 15
    while (s := cluster.get("/v1/inference", headers=AUTH).json()["serving"])["status"] == "queued":
        assert time.time() < deadline
        time.sleep(0.3)
    assert s["status"] == "loading" and s["endpoint"].endswith(":8080/v1") and s["context"] == 4096
    [job_id] = s["job_ids"]
    lines = []
    with cluster.stream("GET", f"/v1/jobs/{job_id}/logs", headers=AUTH) as r:
        for line in r.iter_lines():          # the stream stays open while the server runs; stop once it has spoken
            if line.startswith("data: "):
                lines.append(line)
            if any("api key" in l for l in lines):
                break
    log = "\n".join(json.loads(l[6:]) for l in lines)
    assert "-m " + str(Path(os.environ["HOME"]).parent / "models") in log
    # the endpoint gets a key of its own; the cluster token is not handed to llama-server
    assert len(s["api_key"]) >= 20 and f"--api-key {s['api_key']}" in log and "no api key" in log
    assert "--api-key •••" in log                                 # the command line the runner logs is redacted

    stopped = cluster.post("/v1/inference/stop", headers=AUTH).json()
    deadline = time.time() + 15
    while cluster.get(f"/v1/jobs/{job_id}", headers=AUTH).json()["status"] == "running":
        assert time.time() < deadline
        time.sleep(0.3)
    assert cluster.get(f"/v1/jobs/{job_id}", headers=AUTH).json()["status"] == "cancelled"
    assert cluster.get("/v1/inference", headers=AUTH).json()["serving"] is None


@pytest.mark.skipif(os.name == "nt", reason="fake tools are shebang scripts")
def test_split_serving_starts_llama_after_rpc(cluster):
    """A serving group's two jobs run together: llama-server waits for rpc-server, not for it to finish."""
    from nexus_cluster.models import Job
    sched = cluster.app.state.scheduler
    now = time.time()
    common = dict(kind="serve", project=None, project_name="", accelerator="cpu", gpu_memory_gb=0, cpus=1,
                  time_limit_hours=None, pull_outputs=False, notify=False, pin_node="mac", group="serve-test")
    rpc = sched.add(Job(id="j-rpc", name="rpc-server", tool="rpc-server", args=["-p", "50999"], command="rpc-server",
                        created_at=now, **common))
    llama = sched.add(Job(id="j-llama", name="serve", tool="llama-server", args=["--rpc", "x:50999"], command="llama-server",
                          after=rpc.id, created_at=now + 1e-6, **common))
    deadline = time.time() + 20
    while cluster.get(f"/v1/jobs/{llama.id}", headers=AUTH).json()["status"] != "running":
        assert time.time() < deadline, cluster.get(f"/v1/jobs/{llama.id}", headers=AUTH).json()["reason"]
        time.sleep(0.3)
    assert cluster.get(f"/v1/jobs/{rpc.id}", headers=AUTH).json()["status"] == "running"
    for j in (llama, rpc):
        cluster.post(f"/v1/jobs/{j.id}/stop", headers=AUTH)


@pytest.mark.skipif(os.name == "nt", reason="fake tools are shebang scripts")
def test_serving_group_waits_for_port_and_stops_when_half_dies(cluster):
    from nexus_cluster.models import Job
    sched = cluster.app.state.scheduler
    now = time.time()
    common = dict(kind="serve", project=None, project_name="", accelerator="cpu", gpu_memory_gb=0, cpus=1,
                  time_limit_hours=None, pull_outputs=False, notify=False, pin_node="mac", group="serve-port")
    rpc = sched.add(Job(id="j-rpc2", name="rpc-server", tool="rpc-server", args=[], command="rpc-server",
                        created_at=now, **common))
    llama = sched.add(Job(id="j-llama2", name="serve", tool="llama-server", args=[], command="llama-server",
                          after=rpc.id, meta={"wait_for": "127.0.0.1:9"}, created_at=now + 1e-6, **common))
    time.sleep(6)                                            # nothing listens on port 9: llama-server must wait
    j = cluster.get(f"/v1/jobs/{llama.id}", headers=AUTH).json()
    assert j["status"] == "queued" and "Waiting for rpc-server" in j["reason"]

    cluster.post(f"/v1/jobs/{rpc.id}/stop", headers=AUTH)   # one half ends → the group ends
    deadline = time.time() + 15
    while cluster.get(f"/v1/jobs/{llama.id}", headers=AUTH).json()["status"] in ("queued", "running"):
        assert time.time() < deadline
        time.sleep(0.3)


def test_ready_only_when_the_server_on_the_port_is_this_serve(tmp_path):
    """A server left running by an earlier agent answers /health too; it must not pass for this serve."""
    import asyncio
    from nexus_cluster.models import Job
    from nexus_cluster.server.app import NodeState
    from nexus_cluster.server.inference import Inference
    from nexus_cluster.server.store import JobStore

    answers = {"key": "old-key", "model": "Qwen3-8B"}               # what the server on the port is
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if req.url.path == "/v1/models":
            if req.headers.get("authorization") != f"Bearer {answers['key']}":
                return httpx.Response(401)
            return httpx.Response(200, json={"data": [{"id": answers["model"]}]})
        return httpx.Response(404)

    st = NodeState(NodeConfig("forge", "http://10.0.0.5:7421", "forge"))
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cluster = SimpleNamespace(nodes={"forge": st}, _client=lambda _st: client)
    store = JobStore(tmp_path / "jobs.db")
    store.put(Job(id="j-serve", name="serve gemma", command="llama-server", project=None, project_name="", accelerator="cuda",
                  gpu_memory_gb=15, cpus=2, time_limit_hours=None, pull_outputs=False, notify=False, kind="serve",
                  tool="llama-server", pin_node="forge", group="serve-1", status="running", node="forge", created_at=1,
                  meta={"model": "gemma-4-26B", "plan": "single:forge", "context": "131072", "api_key": "new-key"}))
    inf = Inference(cluster, SimpleNamespace(store=store))

    s = asyncio.run(inf.serving())
    assert s.status == "loading" and "another server is holding it" in s.detail
    answers.update(key="new-key", model="gemma-4-26B")             # now it is ours
    s = asyncio.run(inf.serving())
    assert s.status == "ready" and s.detail == "Serving gemma-4-26B on forge"


def test_measured_overhead_is_learned_kept_and_only_grows(tmp_path, monkeypatch):
    import nexus_cluster.server.inference as inf_mod
    from nexus_cluster.models import NodeMetrics
    from nexus_cluster.server.inference import Inference, compute_buffer_gb
    clock = [1000.0]
    monkeypatch.setattr(inf_mod.time, "time", lambda: clock[0])
    inf = Inference(SimpleNamespace(nodes={}), SimpleNamespace(), tmp_path)
    head = SimpleNamespace(id="j-1")

    def node(used):
        return SimpleNamespace(metrics=NodeMetrics(gpu_utilization=0.5, gpu_memory_used_gb=used, gpu_memory_total_gb=22.5,
                                                   cpu_utilization=0.1, ram_used_gb=8, ram_total_gb=64, temperature_c=None,
                                                   power_w=None, uptime_s=1))
    def serve_and_settle(used_after, baseline=1.2):
        inf._measuring = {"job_id": "j-1", "node": "forge", "model": "Qwen3.6-27B", "context": 8192,
                          "baseline_gb": baseline, "weights_gb": 15.66, "kv_gb": 0.65}
        inf._measure(head, node(used_after))        # ready: starts the settle clock
        clock[0] += inf_mod.SETTLE_S + 1
        inf._measure(head, node(used_after))

    assert inf.extra_gb("Qwen3.6-27B", 15.66) == compute_buffer_gb(15.66)          # nothing measured yet: the formula
    serve_and_settle(21.27)                                                         # forge, 2026-10-25: 21.27 GB in use
    assert abs(inf.extra_gb("Qwen3.6-27B", 15.66) - (21.27 - 1.2 - 15.66 - 0.65)) < 0.01
    serve_and_settle(18.0)                                                          # partly offloaded: measures low
    assert abs(inf.extra_gb("Qwen3.6-27B", 15.66) - 3.76) < 0.01                    # … and is ignored
    reloaded = Inference(SimpleNamespace(nodes={}), SimpleNamespace(), tmp_path)     # survives a coordinator restart
    assert abs(reloaded.extra_gb("Qwen3.6-27B", 15.66) - 3.76) < 0.01

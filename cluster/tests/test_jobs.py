"""Job scheduling: placement rules, the agent's runner, and a submit → run → logs → outputs round trip."""
import hashlib
import io
import json
import shutil
import sys
import tarfile
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from nexus_cluster.agent.app import create_app as create_agent
from nexus_cluster.agent.runner import Runner
from nexus_cluster.models import JobSpec, NodeInfo, RunRequest, Sweep, SweepParameter
from nexus_cluster.server.app import create_app as create_server
from nexus_cluster.server.config import ClusterConfig, NodeConfig
from nexus_cluster.server.placement import Reservation, place

TOKEN = "t0ken"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PY = sys.executable


def node(id, accel, gpu, threads=16, online=True):
    return NodeInfo(id=id, name=id, role="worker", accent="neutral", accelerator=accel, hardware=f"{id} chip · OS",
                    gpu_memory_gb=gpu, ram_gb=64, cpu_threads=threads, os="", agent_version="", online=online)


FORGE, MINI = node("forge", "cuda", 24), node("mini", "appleGPU", 10.7, threads=12)


def spec(accel="any", gpu=4.0, cpus=4, **kw):
    return JobSpec(name="t", command="true", accelerator=accel, gpu_memory_gb=gpu, cpus=cpus, **kw)


# ── placement ────────────────────────────────────────────────────────────
def test_place_prefers_cuda_and_explains_capacity():
    assert place(spec(), [FORGE, MINI], {}).node_id == "forge"
    p = place(spec("appleGPU", gpu=14), [FORGE, MINI], {})
    assert p.start == "never" and "10.7 GB" in p.reason
    assert place(spec("cuda", gpu=30), [FORGE, MINI], {}).start == "never"
    p = place(spec("any", gpu=16), [FORGE, MINI], {})
    assert p.node_id == "forge" and "only node that can hold" in p.reason


def test_place_queues_behind_reservations_and_offline_nodes():
    busy = {"forge": Reservation()}
    busy["forge"].add("big run", 20, 4, time.time() + 600)
    p = place(spec("any", gpu=8), [FORGE, MINI], busy)
    assert p.node_id == "mini" and p.start == "now"            # forge is full, mini can take it
    p = place(spec("cuda", gpu=8), [FORGE, MINI], busy)
    assert p.start == "queued" and "big run" in p.reason and 500 < p.wait_s <= 600
    p = place(spec("cuda"), [node("forge", "cuda", 24, online=False), MINI], {})
    assert p.start == "queued" and "offline" in p.reason
    assert place(spec("cpu", cpus=99), [FORGE, MINI], {}).start == "never"


def test_cpu_jobs_prefer_the_cpu_first_node_and_spill_over():
    pc, m6 = node("forge", "cuda", 24), node("atlas", "appleGPU", 10.7, threads=12).model_copy(update={"cpu_first": True, "ram_gb": 16})
    p = place(spec("cpu"), [pc, m6], {})
    assert p.node_id == "atlas" and p.start == "now" and "first choice" in p.reason
    full = Reservation()
    full.add("x", 0, 10, None)
    p = place(spec("cpu"), [pc, m6], {"atlas": full})
    assert p.node_id == "forge" and p.start == "now" and "atlas" in p.reason
    # without a preference, the most idle node as before
    assert place(spec("cpu"), [pc, m6.model_copy(update={"cpu_first": False})], {}).node_id == "forge"


def test_a_laptop_only_runs_what_is_pinned_to_it():
    laptop = node("quartz", "appleGPU", 10.7, threads=10).model_copy(update={"portable": True})
    pc = node("forge", "cuda", 24, online=False)
    assert place(spec("cpu"), [laptop, pc], {}).node_id == "forge"        # waits for forge rather than use the laptop
    assert place(spec("cpu"), [laptop, pc], {}, only="quartz").node_id == "quartz"


def test_ram_decides_where_a_job_fits():
    pc, m6 = node("forge", "cuda", 24), node("atlas", "appleGPU", 10.7, threads=12).model_copy(update={"cpu_first": True, "ram_gb": 16})
    big = JobSpec(name="t", command="true", accelerator="cpu", cpus=2, memory_gb=14)
    assert place(big, [pc, m6], {}).node_id == "forge"            # atlas keeps 4 of its 16 GB
    p = place(big, [m6], {})
    assert p.start == "never" and "12 GB of RAM" in p.reason
    held = Reservation()
    held.add("serve", 10, 2, None)                                 # unified memory: the GPU's share is RAM too
    small = JobSpec(name="t", command="true", accelerator="cpu", cpus=2, memory_gb=4)
    assert place(small, [m6], {"atlas": held}).start == "queued"


# ── runner ───────────────────────────────────────────────────────────────
def wait_for(runner, job_id, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        s = runner.status(job_id)
        if s.state != "running":
            return s
        time.sleep(0.1)
    raise AssertionError(f"{job_id} still running")


def test_runner_progress_metrics_and_logs(tmp_path):
    r = Runner(tmp_path)
    cmd = f'{PY} -c "print(\'hello\'); print(\'DUET_PROGRESS 3/4\'); print(\'DUET_METRIC loss=0.5\'); print(\'DUET_METRIC loss=0.25\')"'
    r.start(RunRequest(job_id="j-1", command=cmd))
    s = wait_for(r, "j-1")
    assert s.state == "finished" and s.exit_code == 0
    assert s.progress == 0.75 and s.progress_label == "3/4"
    assert s.metric_name == "loss" and s.metric_values == [0.5, 0.25]
    chunk = r.read_log("j-1", 0)
    assert "hello" in chunk.text and chunk.done
    assert r.read_log("j-1", chunk.next_offset).text == ""


def test_runner_failure_stop_and_time_limit(tmp_path):
    r = Runner(tmp_path)
    r.start(RunRequest(job_id="bad", command=f'{PY} -c "raise SystemExit(3)"'))
    s = wait_for(r, "bad")
    assert s.state == "failed" and s.exit_code == 3 and "code 3" in s.reason

    r.start(RunRequest(job_id="long", command=f'{PY} -c "import time; time.sleep(60)"'))
    time.sleep(0.5)
    r.stop("long")
    assert wait_for(r, "long", timeout=15).state == "cancelled"

    r.start(RunRequest(job_id="slow", command=f'{PY} -c "import time; time.sleep(60)"', time_limit_s=1))
    s = wait_for(r, "slow", timeout=20)
    assert s.state == "failed" and "time limit" in s.reason


def test_runner_survives_restart(tmp_path):
    r = Runner(tmp_path)
    r.start(RunRequest(job_id="done", command="echo ok"))
    wait_for(r, "done")
    again = Runner(tmp_path)
    assert again.status("done").state == "finished"


def snapshot(files: dict[str, str]) -> tuple[str, bytes]:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    body = buf.getvalue()
    return hashlib.sha256(body).hexdigest(), body


def test_runner_rejects_bad_snapshots(tmp_path):
    r = Runner(tmp_path)
    digest, body = snapshot({"a.txt": "x"})
    with pytest.raises(ValueError):
        r.store_project("0" * 64, io.BytesIO(body))
    r.store_project(digest, io.BytesIO(body))
    assert r.has_project(digest) and (r.project_dir(digest) / "a.txt").read_text() == "x"
    evil_digest, evil = snapshot({"../escape.txt": "x"})
    with pytest.raises(Exception):
        r.store_project(evil_digest, io.BytesIO(evil))
    assert not (tmp_path / "escape.txt").exists()


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv not installed")
def test_runner_uses_project_uv_environment(tmp_path):
    r = Runner(tmp_path / "work")
    digest, body = snapshot({
        "pyproject.toml": '[project]\nname = "demo"\nversion = "0"\nrequires-python = ">=3.12"\ndependencies = []\n',
        "main.py": "import os, sys\nprint('venv', sys.prefix)\nopen(os.path.join(os.environ['DUET_OUTPUT_DIR'], 'result.txt'), 'w').write('42')\n",
    })
    r.store_project(digest, io.BytesIO(body))
    r.start(RunRequest(job_id="uv", command="python main.py", project=digest))
    s = wait_for(r, "uv", timeout=120)
    text = r.read_log("uv", 0).text
    assert s.state == "finished", text
    assert "uv run" in text and ".venv" in text
    with tarfile.open(r.outputs_archive("uv")) as tar:
        assert "uv/result.txt" in tar.getnames()


# ── end to end: server → agent (in-process) ──────────────────────────────
@pytest.fixture
def cluster(tmp_path):
    agent_app = create_agent("mac", "mac", "worker", "lavender", TOKEN, work_dir=tmp_path / "agent")
    cfg = ClusterConfig(nodes=[NodeConfig("mac", "http://agent.test", "mac")], interconnect="loopback", token=TOKEN)
    server_app = create_server(cfg, data_dir=tmp_path / "server")
    server_app.state.cluster.transport = httpx.ASGITransport(app=agent_app)
    with TestClient(server_app) as client:
        deadline = time.time() + 10
        while not client.get("/healthz").json()["nodes"]["mac"]:
            assert time.time() < deadline, "agent never came online"
            time.sleep(0.2)
        yield client


def refuse(_request):
    raise httpx.ConnectError("the machine is off")


def test_a_job_waits_for_a_node_that_is_off_after_a_restart(tmp_path):
    agent_app = create_agent("mac", "mac", "worker", "lavender", TOKEN, work_dir=tmp_path / "agent")
    cfg = ClusterConfig(nodes=[NodeConfig("mac", "http://agent.test", "mac")], interconnect="loopback", token=TOKEN)
    data = tmp_path / "server"

    first = create_server(cfg, data_dir=data)                    # the coordinator sees the node once
    first.state.cluster.transport = httpx.ASGITransport(app=agent_app)
    with TestClient(first) as client:
        deadline = time.time() + 10
        while not (data / "nodes.json").exists():
            assert time.time() < deadline, "the node was never remembered"
            time.sleep(0.2)
        threads = client.get("/v1/cluster", headers=AUTH).json()["nodes"][0]["cpu_threads"]
    assert threads > 0

    second = create_server(cfg, data_dir=data)                   # it restarts while the node is off
    second.state.cluster.transport = httpx.MockTransport(refuse)
    with TestClient(second) as client:
        node = client.get("/v1/cluster", headers=AUTH).json()["nodes"][0]
        assert node["online"] is False and node["cpu_threads"] == threads
        s = {"name": "waits", "command": f"{PY} -c \"print('back')\"", "accelerator": "cpu", "cpus": 1}
        p = client.post("/v1/jobs/preview", headers=AUTH, json=s).json()
        assert p["start"] == "queued" and "offline" in p["reason"]
        [job] = client.post("/v1/jobs", headers=AUTH, json=s).json()
        assert job["status"] == "queued"
        time.sleep(1.5)
        assert client.get(f"/v1/jobs/{job['id']}", headers=AUTH).json()["status"] == "queued"

        second.state.cluster.transport = httpx.ASGITransport(app=agent_app)   # it comes back
        done = wait_job(client, job["id"])
        assert done["status"] == "finished" and done["node"] == "mac", done


@pytest.mark.parametrize("damage", ["not json", "[1, 2]", '{"mac": {"id": "mac"}}'])
def test_a_damaged_memory_of_nodes_is_ignored(tmp_path, damage):
    (tmp_path / "nodes.json").write_text(damage)
    cfg = ClusterConfig(nodes=[NodeConfig("mac", "http://agent.test", "mac")], interconnect="loopback", token=TOKEN)
    app = create_server(cfg, data_dir=tmp_path)
    app.state.cluster.transport = httpx.MockTransport(refuse)
    with TestClient(app) as client:
        assert client.get("/v1/cluster", headers=AUTH).json()["nodes"][0]["cpu_threads"] == 0
        s = {"name": "t", "command": "true", "accelerator": "cpu", "cpus": 1}
        assert client.post("/v1/jobs", headers=AUTH, json=s).status_code == 422     # a node it never saw can't be promised


def wait_job(client, job_id, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/v1/jobs/{job_id}", headers=AUTH).json()
        if job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.25)
    raise AssertionError(f"{job_id} did not finish: {job}")


def test_submit_runs_streams_logs_and_returns_outputs(cluster):
    digest, body = snapshot({"job.py": "import os\nprint('DUET_PROGRESS 1/1')\n"
                                       "open(os.path.join(os.environ['DUET_OUTPUT_DIR'], 'out.txt'), 'w').write('hi')\n"})
    assert cluster.get(f"/v1/projects/{digest}", headers=AUTH).status_code == 404
    assert cluster.put(f"/v1/projects/{'0' * 64}", headers=AUTH, content=body).status_code == 400
    assert cluster.put(f"/v1/projects/{digest}", headers=AUTH, content=body).status_code == 200

    s = {"name": "demo", "command": f"{PY} job.py", "project": digest, "accelerator": "cpu", "cpus": 1,
         "pull_outputs": True, "notify": True}
    assert cluster.post("/v1/jobs/preview", headers=AUTH, json=s).json()["start"] == "now"
    [job] = cluster.post("/v1/jobs", headers=AUTH, json=s).json()
    done = wait_job(cluster, job["id"])
    assert done["status"] == "finished" and done["node"] == "mac" and done["progress"] == 1.0, done

    with cluster.stream("GET", f"/v1/jobs/{job['id']}/logs", headers=AUTH) as r:
        lines = [json.loads(l[6:]) for l in r.iter_lines() if l.startswith("data: ")]
    assert any("DUET_PROGRESS" in l for l in lines) and any("job.py" in l for l in lines)

    r = cluster.get(f"/v1/jobs/{job['id']}/outputs", headers=AUTH)
    with tarfile.open(fileobj=io.BytesIO(r.content)) as tar:
        assert f"{job['id']}/out.txt" in tar.getnames()


def test_sweep_runs_trials_one_at_a_time_and_stop(cluster):
    s = JobSpec(name="sweep", command=f'{PY} -c "import sys, time; print(sys.argv); time.sleep(1)"', accelerator="cpu",
                cpus=1, sweep=Sweep(parameters=[SweepParameter(name="lr", values=["1", "2"]),
                                                SweepParameter(name="lora_r", values=["8"])]))
    jobs = cluster.post("/v1/jobs", headers=AUTH, json=s.model_dump()).json()
    assert [j["trial"] for j in jobs] == [{"lr": "1", "lora_r": "8"}, {"lr": "2", "lora_r": "8"}]
    assert jobs[0]["command"].endswith("--lr 1 --lora-r 8")
    time.sleep(1.5)
    states = {j["id"]: j["status"] for j in cluster.get("/v1/jobs", headers=AUTH).json()}
    assert sorted(states.values()) in (["queued", "running"], ["finished", "running"])
    for j in jobs:
        wait_job(cluster, j["id"])

    long = JobSpec(name="long", command=f'{PY} -c "import time; time.sleep(60)"', accelerator="cpu", cpus=1)
    [job] = cluster.post("/v1/jobs", headers=AUTH, json=long.model_dump()).json()
    deadline = time.time() + 10
    while cluster.get(f"/v1/jobs/{job['id']}", headers=AUTH).json()["status"] != "running":
        assert time.time() < deadline
        time.sleep(0.2)
    assert cluster.post(f"/v1/jobs/{job['id']}/stop", headers=AUTH).status_code == 200
    assert wait_job(cluster, job["id"], timeout=20)["status"] == "cancelled"


def test_submit_rejects_unplaceable_and_missing_project(cluster):
    r = cluster.post("/v1/jobs", headers=AUTH, json=spec("cpu", cpus=999).model_dump())
    assert r.status_code == 422 and "CPU threads" in r.json()["detail"]
    r = cluster.post("/v1/jobs", headers=AUTH, json=spec("cpu", project="a" * 64).model_dump())
    assert r.status_code == 422 and "Upload the project" in r.json()["detail"]


def test_a_pinned_job_only_considers_its_node():
    assert place(spec("any", gpu=4), [FORGE, MINI], {}).node_id == "forge"
    p = place(spec("any", gpu=4), [FORGE, MINI], {}, only="mini")
    assert p.node_id == "mini" and p.start == "now"
    assert place(spec("cuda", gpu=4), [FORGE, MINI], {}, only="mini").start == "never"   # mini has no CUDA


def test_submit_rejects_an_unknown_node(cluster):
    r = cluster.post("/v1/jobs", headers=AUTH, json=spec("cpu", node="nowhere").model_dump())
    assert r.status_code == 422 and "no node called nowhere" in r.json()["detail"]

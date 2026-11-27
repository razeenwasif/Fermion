"""Tickets: a held job waits for an answer, and the request-only token can't get round that."""
import sys
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from nexus_cluster import cli
from nexus_cluster.agent.app import create_app as create_agent
from nexus_cluster.server.app import create_app as create_server
from nexus_cluster.server.bridge import run_doc
from nexus_cluster.server.config import ClusterConfig, NodeConfig
from nexus_cluster.server.jobs import TICKET_TTL_S

TOKEN, REQUEST = "t0ken", "r3quest"
FULL, ASK = {"Authorization": f"Bearer {TOKEN}"}, {"Authorization": f"Bearer {REQUEST}"}
PY = sys.executable
SPEC = {"name": "t", "command": f"{PY} -c \"print('ran')\"", "accelerator": "cpu", "cpus": 1}


@pytest.fixture
def app(tmp_path):
    agent = create_agent("mac", "mac", "worker", "lavender", TOKEN, work_dir=tmp_path / "agent")
    cfg = ClusterConfig(nodes=[NodeConfig("mac", "http://agent.test", "mac")], interconnect="loopback", token=TOKEN, request_token=REQUEST)
    server = create_server(cfg, data_dir=tmp_path / "server")
    server.state.cluster.transport = httpx.ASGITransport(app=agent)
    return server


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        deadline = time.time() + 10
        while not c.get("/healthz").json()["nodes"]["mac"]:
            assert time.time() < deadline, "agent never came online"
            time.sleep(0.2)
        yield c


def status(client, job_id):
    return client.get(f"/v1/jobs/{job_id}", headers=FULL).json()


def wait_for(client, job_id, *states, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = status(client, job_id)
        if job["status"] in states:
            return job
        time.sleep(0.2)
    raise AssertionError(f"{job_id} never reached {states}: {job}")


def test_a_held_job_runs_only_after_it_is_accepted(client):
    [job] = client.post("/v1/jobs", headers=FULL, json={**SPEC, "hold": True, "requested_by": "me"}).json()
    assert job["status"] == "held" and job["requested_by"] == "me" and job["held_until"] > time.time()
    time.sleep(2.5)                                                  # several scheduler steps
    assert status(client, job["id"])["status"] == "held" and status(client, job["id"])["node"] is None
    assert client.post(f"/v1/jobs/{job['id']}/approve", headers=FULL).status_code == 200
    done = wait_for(client, job["id"], "finished", "failed")
    assert done["status"] == "finished" and done["node"] == "mac", done
    assert client.post(f"/v1/jobs/{job['id']}/approve", headers=FULL).status_code == 409   # not waiting any more


def test_accepted_tickets_run_oldest_first_whatever_order_they_were_accepted_in(client):
    threads = client.get("/v1/cluster", headers=FULL).json()["nodes"][0]["cpu_threads"]
    everything = SPEC | {"cpus": threads}
    busy = client.post("/v1/jobs", json=everything | {"command": f"{PY} -c \"import time; time.sleep(2)\""}, headers=FULL).json()[0]
    older, newer = (client.post("/v1/jobs", json=everything | {"hold": True}, headers=FULL).json()[0] for _ in range(2))
    wait_for(client, busy["id"], "running")
    assert client.post(f"/v1/jobs/{newer['id']}/approve", headers=FULL).status_code == 200
    assert client.post(f"/v1/jobs/{older['id']}/approve", headers=FULL).status_code == 200
    first, second = (wait_for(client, j["id"], "finished") for j in (older, newer))
    assert first["started_at"] <= second["started_at"]


def test_a_declined_job_never_starts_and_says_why(client):
    [job] = client.post("/v1/jobs", headers=FULL, json={**SPEC, "hold": True}).json()
    r = client.post(f"/v1/jobs/{job['id']}/decline", headers=FULL, params={"reason": "not now"})
    assert r.status_code == 200 and r.json()["status"] == "cancelled" and "not now" in r.json()["reason"]
    time.sleep(1.5)
    assert status(client, job["id"])["node"] is None
    assert client.post(f"/v1/jobs/{job['id']}/approve", headers=FULL).status_code == 409


def test_an_unanswered_ticket_expires(app, client):
    [job] = client.post("/v1/jobs", headers=FULL, json={**SPEC, "hold": True}).json()
    assert TICKET_TTL_S == 24 * 3600
    store = app.state.scheduler.store
    store.put(store.get(job["id"]).model_copy(update={"held_until": time.time() - 1}))
    done = wait_for(client, job["id"], "cancelled")
    assert "accepted" in done["reason"] and done["node"] is None


def test_a_sweep_cannot_be_a_ticket(client):
    sweep = {"parameters": [{"name": "lr", "values": ["1", "2"]}]}
    r = client.post("/v1/jobs", headers=FULL, json={**SPEC, "hold": True, "sweep": sweep})
    assert r.status_code == 422


def test_the_request_token_can_only_ask(client):
    [job] = client.post("/v1/jobs", headers=ASK, json={**SPEC, "requested_by": "claude"}).json()
    assert job["status"] == "held" and job["requested_by"] == "agent: claude"       # held, though it didn't ask to be
    assert client.post("/v1/jobs", headers=ASK, json={**SPEC, "hold": False}).json()[0]["status"] == "held"
    assert client.get(f"/v1/jobs/{job['id']}", headers=ASK).status_code == 200      # it can follow its ticket
    for method, path in [("POST", f"/v1/jobs/{job['id']}/approve"), ("POST", f"/v1/jobs/{job['id']}/decline"),
                         ("POST", f"/v1/jobs/{job['id']}/stop"), ("GET", "/v1/jobs"), ("GET", "/v1/inference")]:
        assert client.request(method, path, headers=ASK).status_code == 403, path
    assert status(client, job["id"])["status"] == "held"
    assert client.post("/v1/jobs", headers={"Authorization": "Bearer wrong"}, json=SPEC).status_code == 401


def test_the_request_token_sees_tickets_but_not_other_jobs(client):
    [other] = client.post("/v1/jobs", headers=FULL, json=SPEC).json()
    assert client.get(f"/v1/jobs/{other['id']}", headers=ASK).status_code == 403
    assert client.get(f"/v1/jobs/{other['id']}/logs", headers=ASK).status_code == 403
    assert client.get(f"/v1/jobs/{other['id']}/outputs", headers=ASK).status_code == 403


def test_without_a_request_token_nothing_else_opens(tmp_path):
    cfg = ClusterConfig(nodes=[NodeConfig("mac", "http://agent.test", "mac")], interconnect="loopback", token=TOKEN)
    with TestClient(create_server(cfg, data_dir=tmp_path)) as c:
        assert c.post("/v1/jobs", headers=ASK, json=SPEC).status_code == 401


def test_the_run_document_carries_what_the_popup_shows(app, client):
    [job] = client.post("/v1/jobs", headers=FULL, json={**SPEC, "hold": True, "requested_by": "me", "project_files": 7, "node": "mac"}).json()
    doc = run_doc(app.state.scheduler.store.get(job["id"]), lambda v: v)
    assert doc["status"] == "held" and doc["requested_by"] == "me" and doc["project_files"] == 7 and doc["pin_node"] == "mac"


def test_a_ticket_notifies_once(app, client):
    from nexus_cluster.server.notify import Notifier
    [job] = client.post("/v1/jobs", headers=FULL, json={**SPEC, "hold": True, "requested_by": "me"}).json()
    n = Notifier.__new__(Notifier)
    n.scheduler, n.tracking, n.cluster, n.offline_since = app.state.scheduler, None, app.state.cluster, {}
    [(key, note)] = [e for e in n.events() if e[0].startswith("ticket:")]
    assert key == f"ticket:{job['id']}" and note["kind"] == "ticket" and note["job_id"] == job["id"] and "me" in note["body"]


# ── nexus ─────────────────────────────────────────────────────────────────
def test_nexus_ask_waits_and_a_decline_is_an_error(client, tmp_path, capsys):
    client.headers.update(FULL)
    (tmp_path / "demo").mkdir()
    (tmp_path / "demo" / "job.py").write_text("print('ran')\n")
    assert cli.main(["cpu", "--ask", "--detach", "--from", "me", "--dir", str(tmp_path / "demo"), "--cpus", "1", PY, "job.py"], client=client) == 0
    job_id = capsys.readouterr().out.strip()
    held = status(client, job_id)
    assert held["status"] == "held" and held["requested_by"] == "me" and held["project_files"] == 1
    assert cli.main(["tickets"], client=client) == 0
    assert job_id in capsys.readouterr().out
    assert cli.main(["decline", job_id, "--reason", "no thanks"], client=client) == 0
    assert cli.main(["logs", job_id], client=client) == 1
    assert "no thanks" in capsys.readouterr().err


def test_nexus_approve_lets_it_run(client, capsys):
    client.headers.update(FULL)
    assert cli.main(["cpu", "--ask", "--detach", "--no-project", "--cpus", "1", PY, "-c", "print('ran')"], client=client) == 0
    job_id = capsys.readouterr().out.strip()
    assert cli.main(["approve", job_id], client=client) == 0
    assert cli.main(["logs", job_id], client=client) == 0
    assert "ran" in capsys.readouterr().out


def test_ask_never_runs_on_a_coordinator_that_cannot_hold(capsys):
    """An older coordinator ignores hold and queues the job: nexus takes it back rather than let it run unasked."""
    stopped = []

    def answer(request):
        path = request.url.path
        if path.endswith("/preview"):
            return httpx.Response(200, json={"title": "atlas", "start": "now", "reason": "fits"})
        if path == "/v1/jobs":
            return httpx.Response(200, json=[{"id": "j-1", "status": "queued"}])
        if path.endswith("/stop"):
            stopped.append(path)
            return httpx.Response(200, json={"id": "j-1", "status": "cancelled", "reason": ""})
        raise AssertionError(path)
    client = httpx.Client(base_url="http://coordinator", transport=httpx.MockTransport(answer))
    assert cli.main(["cpu", "--ask", "--no-project", "true"], client=client) == 1
    assert stopped and "can't hold" in capsys.readouterr().err

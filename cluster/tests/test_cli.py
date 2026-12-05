"""The nexus command: snapshots, quoting, and a cpu → logs → exit code → outputs round trip through a real coordinator."""
import gzip
import io
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from nexus_cluster import cli
from nexus_cluster.agent import app as agent_app_mod
from nexus_cluster.agent.app import create_app as create_agent
from nexus_cluster.server.app import create_app as create_server
from nexus_cluster.server.config import ClusterConfig, NodeConfig

TOKEN = "t0ken"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def names(body: bytes) -> dict[str, tarfile.TarInfo]:
    with tarfile.open(fileobj=io.BytesIO(body)) as tar:
        return {m.name: m for m in tar.getmembers()}


# ── snapshots ─────────────────────────────────────────────────────────────
def project(tmp_path: Path) -> Path:
    p = tmp_path / "proj"
    (p / "src").mkdir(parents=True)
    (p / "src" / "train.py").write_text("print('hi')\n")
    run = p / "run.sh"
    run.write_text("#!/bin/sh\n")
    run.chmod(0o755)
    (p / ".env").write_text("SECRET=1\n")
    (p / ".env.local").write_text("SECRET=2\n")
    (p / "node_modules").mkdir()
    (p / "node_modules" / "x.js").write_text("x\n")
    (p / "link").symlink_to("/etc/hosts")
    return p


def test_snapshot_leaves_out_secrets_caches_and_symlinks(tmp_path):
    body, digest, files = cli.build_snapshot(project(tmp_path))
    got = names(body)
    assert set(got) == {"run.sh", "src/train.py"} and files == 2
    assert got["run.sh"].mode == 0o755 and got["src/train.py"].mode == 0o644
    assert len(digest) == 64


def test_snapshot_is_deterministic(tmp_path):
    p = project(tmp_path)
    first = cli.build_snapshot(p)
    (p / "src" / "train.py").touch()     # a new mtime, the same project
    time.sleep(0.01)
    assert cli.build_snapshot(p)[1] == first[1]
    assert gzip.decompress(first[0])     # really a gzip of a tar
    (p / "src" / "train.py").write_text("print('changed')\n")
    assert cli.build_snapshot(p)[1] != first[1]


def test_snapshot_in_a_repo_follows_gitignore(tmp_path):
    p = project(tmp_path)
    (p / "data").mkdir()
    (p / "data" / "huge.bin").write_text("x")
    (p / ".gitignore").write_text("data/\n")
    subprocess.run(["git", "init", "-q"], cwd=p, check=True)
    got = names(cli.build_snapshot(p)[0])
    assert "data/huge.bin" not in got and "src/train.py" in got and ".env" not in got


def test_snapshot_refuses_what_it_should_not_send(tmp_path, monkeypatch):
    with pytest.raises(cli.CliError, match="home folder"):
        cli.build_snapshot(Path.home())
    (tmp_path / "empty").mkdir()
    with pytest.raises(cli.CliError, match="nothing to send"):
        cli.build_snapshot(tmp_path / "empty")
    p = project(tmp_path)
    monkeypatch.setattr(cli, "MAX_RAW_BYTES", 4)
    with pytest.raises(cli.CliError, match="largest files are src/train.py"):
        cli.build_snapshot(p)


def test_join_command_keeps_a_shell_string_and_quotes_words():
    assert cli.join_command(["python train.py | tee log"]) == "python train.py | tee log"
    assert cli.join_command(["python", "train.py", "--lr=3e-4"]) == "python train.py --lr=3e-4"
    assert cli.join_command(["python", "-c", "print('a b')"]) == 'python -c "print(\'a b\')"'
    assert cli.join_command(["echo", 'say "hi"']) == 'echo "say \\"hi\\""'


def test_arguments_after_the_command_belong_to_the_command():
    args = cli.parser().parse_args(["cpu", "--cpus", "8", "--mem", "6", "python", "sweep.py", "--cpus", "2"])
    assert args.cpus == 8 and args.memory_gb == 6 and args.command == ["python", "sweep.py", "--cpus", "2"]
    args = cli.parser().parse_args(["gpu", "--gpu-mem", "12", "--", "python", "train.py"])
    assert args.gpu_memory_gb == 12 and args.accelerator == "cuda" and args.command[-2:] == ["python", "train.py"]


# ── connecting ────────────────────────────────────────────────────────────
def test_the_coordinator_comes_from_the_flag_then_the_environment(monkeypatch):
    monkeypatch.setenv("NEXUS_COORDINATOR", "http://env:7420/")
    assert cli.coordinator_url(None) == "http://env:7420"
    assert cli.coordinator_url("http://flag:7420") == "http://flag:7420"


def test_a_named_token_file_never_falls_back_to_the_full_token(monkeypatch, tmp_path):
    monkeypatch.delenv("NEXUS_TOKEN", raising=False)
    monkeypatch.setenv("DUET_TOKEN", "full")
    token = tmp_path / "request-token"
    token.write_text("limited\n")
    monkeypatch.setenv("NEXUS_TOKEN_FILE", str(token))
    assert cli.read_token() == "limited"
    token.unlink()
    with pytest.raises(cli.CliError, match="doesn't exist"):
        cli.read_token()
    monkeypatch.setenv("NEXUS_TOKEN", "explicit")
    assert cli.read_token() == "explicit"


def test_unreachable_says_so(monkeypatch, capsys):
    def refuse(_):
        raise httpx.ConnectError("refused")
    client = httpx.Client(base_url="http://nowhere", transport=httpx.MockTransport(refuse))
    assert cli.main(["nodes"], client=client) == 1
    assert "Can't reach the coordinator" in capsys.readouterr().err


def test_a_queued_job_says_how_to_leave_it(capsys):
    def answer(request):
        path = request.url.path
        if path.endswith("/preview"):
            return httpx.Response(200, json={"title": "forge", "start": "queued", "reason": "forge is offline."})
        if path == "/v1/jobs":
            return httpx.Response(200, json=[{"id": "j-1"}])
        if path.endswith("/logs"):
            return httpx.Response(200, text='event: end\ndata: ""\n\n')
        return httpx.Response(200, json={"status": "cancelled", "reason": "Cancelled"})
    client = httpx.Client(base_url="http://coordinator", transport=httpx.MockTransport(answer))
    assert cli.main(["gpu", "--no-project", "nvidia-smi"], client=client) == 1
    assert "nexus stop j-1 cancels it" in capsys.readouterr().err


# ── a real coordinator and agent ──────────────────────────────────────────
PY = sys.executable
JOB = """import os, sys
print("working")
open(os.path.join(os.environ["DUET_OUTPUT_DIR"], "out.txt"), "w").write("hi")
sys.exit(int(sys.argv[1]) if len(sys.argv) > 1 else 0)
"""


@pytest.fixture
def client(tmp_path, monkeypatch):
    real_describe = agent_app_mod.describe
    monkeypatch.setattr(
        agent_app_mod,
        "describe",
        lambda *a, **kw: (info := real_describe(*a, **kw)).model_copy(update={"ram_gb": max(info.ram_gb, 16.0)}),
    )
    agent_app = create_agent("mac", "mac", "worker", "lavender", TOKEN, work_dir=tmp_path / "agent")
    cfg = ClusterConfig(nodes=[NodeConfig("mac", "http://agent.test", "mac", cpu_first=True)], interconnect="loopback", token=TOKEN)
    server_app = create_server(cfg, data_dir=tmp_path / "server")
    server_app.state.cluster.transport = httpx.ASGITransport(app=agent_app)
    with TestClient(server_app, headers=AUTH) as c:
        deadline = time.time() + 10
        while not c.get("/healthz").json()["nodes"]["mac"]:
            assert time.time() < deadline, "agent never came online"
            time.sleep(0.2)
        yield c


@pytest.fixture
def job_dir(tmp_path):
    p = tmp_path / "demo"
    p.mkdir()
    (p / "job.py").write_text(JOB)
    return p


def test_cpu_runs_the_folder_streams_the_log_and_fetches_outputs(client, job_dir, tmp_path, capsys):
    assert cli.main(["cpu", "--dir", str(job_dir), "--cpus", "1", "--mem", "1", PY, "job.py"], client=client) == 0
    got = capsys.readouterr()
    assert "working" in got.out and "first choice for CPU jobs" in got.err and "finished on mac" in got.err
    [job] = client.get("/v1/jobs").json()
    assert job["accelerator"] == "cpu" and job["memory_gb"] == 1 and job["project_name"] == "demo"
    assert cli.main(["outputs", job["id"], str(tmp_path / "out")], client=client) == 0
    assert (tmp_path / "out" / job["id"] / "out.txt").read_text() == "hi"


def test_a_failed_job_gives_its_exit_code(client, job_dir, capsys):
    assert cli.main(["cpu", "--dir", str(job_dir), "--cpus", "1", PY, "job.py", "3"], client=client) == 3
    assert "failed on mac" in capsys.readouterr().err


def test_dry_run_and_a_job_that_cannot_fit_submit_nothing(client, job_dir, capsys):
    assert cli.main(["cpu", "--dir", str(job_dir), "--dry-run", "--cpus", "1", PY, "job.py"], client=client) == 0
    assert "→ mac" in capsys.readouterr().err
    assert cli.main(["cpu", "--dir", str(job_dir), "--cpus", "1", "--mem", "1000000", PY, "job.py"], client=client) == 2
    assert "GB of RAM" in capsys.readouterr().err
    assert client.get("/v1/jobs").json() == []


def test_gpu_asks_for_cuda_rather_than_any_gpu(client, job_dir, capsys):
    assert cli.main(["gpu", "--dir", str(job_dir), "--gpu-mem", "2", PY, "job.py"], client=client) == 2   # the test node has no CUDA
    assert "No CUDA node" in capsys.readouterr().err


def test_detach_jobs_nodes_logs_and_stop(client, job_dir, capsys):
    assert cli.main(["cpu", "--dir", str(job_dir), "--cpus", "1", "--detach", "--name", "slow", PY, "-c", "import time; time.sleep(60)"], client=client) == 0
    job_id = capsys.readouterr().out.strip()
    assert cli.main(["jobs"], client=client) == 0
    assert job_id in capsys.readouterr().out and cli.main(["nodes"], client=client) == 0
    assert "CPU first" in capsys.readouterr().out
    assert cli.main(["stop", job_id], client=client) == 0
    deadline = time.time() + 30
    while client.get(f"/v1/jobs/{job_id}").json()["status"] not in cli.ENDED:
        assert time.time() < deadline
        time.sleep(0.2)
    assert cli.main(["logs", job_id], client=client) != 0     # stopped, so not a success


def test_an_unknown_job_says_so(client, capsys):
    assert cli.main(["logs", "j-nope"], client=client) == 1
    assert "no job j-nope" in capsys.readouterr().err
    assert cli.main(["outputs", "j-nope"], client=client) == 1

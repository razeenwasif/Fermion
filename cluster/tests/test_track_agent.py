"""The agent's side of tracking: the client on every job's path, DUET_METRIC as points, system samples."""

import json
import sys
import time

from nexus_cluster.agent.runner import Runner
from nexus_cluster.models import NodeMetrics, RunRequest

JOB = """
import fermion_track as wandb
wandb.init(project="smoke", config={"lr": 0.1})
for i in range(3):
    wandb.log({"train/loss": 1.0 / (i + 1)})
print("DUET_METRIC acc=0.5", flush=True)
print("DUET_METRIC acc=0.75", flush=True)
wandb.finish()
"""

LEGACY_JOB = """
import nexus_track as wandb
wandb.init(project="legacy-smoke")
wandb.log({"loss": 0.42})
wandb.finish()
"""


def fake_metrics() -> NodeMetrics:
    return NodeMetrics(gpu_utilization=0.5, gpu_memory_used_gb=2.0, gpu_memory_total_gb=24.0, cpu_utilization=0.25,
                       ram_used_gb=8.0, ram_total_gb=32.0, temperature_c=None, power_w=None, uptime_s=100.0)


def run_to_end(runner: Runner, job_id: str, command: str) -> None:
    runner.start(RunRequest(job_id=job_id, command=command))
    deadline = time.time() + 30
    while runner.status(job_id).state == "running":
        assert time.time() < deadline, "job did not finish"
        time.sleep(0.1)


def read_all(runner: Runner, job_id: str) -> tuple[list[dict], list[dict]]:
    job, agent, off, aoff = [], [], 0, 0
    while True:
        c = runner.read_track(job_id, off, aoff)
        job += [json.loads(l) for l in c.job.splitlines()]
        agent += [json.loads(l) for l in c.agent.splitlines()]
        if (c.next_offset, c.next_agent_offset) == (off, aoff):
            assert c.done
            return job, agent
        off, aoff = c.next_offset, c.next_agent_offset


def test_job_tracks_through_the_agent(tmp_path):
    script = tmp_path / "train.py"
    script.write_text(JOB)
    runner = Runner(tmp_path / "work", tmp_path / "models", sample=fake_metrics)
    run_to_end(runner, "j-track01", f'"{sys.executable}" "{script}"')
    assert runner.status("j-track01").state == "finished", (runner.runs["j-track01"].log.read_text())

    job, agent = read_all(runner, "j-track01")
    kinds = [r["k"] for r in job]
    assert kinds[0] == "init" and job[0]["id"] == "j-track01" and kinds[-1] == "finish"
    assert [r["data"]["train/loss"] for r in job if r["k"] == "log"] == [1.0, 0.5, 1 / 3]

    points = [(r["step"], r["data"]) for r in agent if r["k"] == "log"]
    assert points == [(0, {"acc": 0.5}), (1, {"acc": 0.75})]
    system = [r for r in agent if r["k"] == "system"]
    assert system and system[0]["data"] == {"gpu": 0.5, "gpu_memory_gb": 2.0, "cpu": 0.25, "ram_gb": 8.0}


def test_legacy_nexus_track_alias_works_through_agent(tmp_path):
    script = tmp_path / "legacy_train.py"
    script.write_text(LEGACY_JOB)
    runner = Runner(tmp_path / "work", tmp_path / "models", sample=fake_metrics)
    run_to_end(runner, "j-track-legacy", f'"{sys.executable}" "{script}"')
    assert runner.status("j-track-legacy").state == "finished", (runner.runs["j-track-legacy"].log.read_text())
    job, _ = read_all(runner, "j-track-legacy")
    assert [r["data"]["loss"] for r in job if r["k"] == "log"] == [0.42]


def test_offsets_hand_out_whole_lines_only(tmp_path):
    runner = Runner(tmp_path / "work", tmp_path / "models")
    run_to_end(runner, "j-track02", "echo hi")
    run = runner.runs["j-track02"]
    run.track.write_text('{"k":"log","step":0,"data":{"x":1}}\n{"k":"log","st')   # a line still being written
    c = runner.read_track("j-track02", 0, 0)
    assert c.job.count("\n") == 1 and not c.done
    assert c.next_offset == len('{"k":"log","step":0,"data":{"x":1}}\n')


def test_servers_are_not_sampled(tmp_path, monkeypatch):
    import nexus_cluster.agent.runner as runner_mod
    monkeypatch.setattr(runner_mod, "tool_argv", lambda name: [sys.executable, "-c", "pass"])
    runner = Runner(tmp_path / "work", tmp_path / "models", sample=fake_metrics)
    runner.start(RunRequest(job_id="j-track03", tool="llama-server", args=[]))
    deadline = time.time() + 30
    while runner.status("j-track03").state == "running":
        assert time.time() < deadline
        time.sleep(0.1)
    assert not runner.runs["j-track03"].agent_track.exists()     # a llama-server isn't a tracked run
    run_to_end(runner, "j-track04", "echo plain")
    assert runner.runs["j-track04"].agent_track.exists()         # a plain job is


def test_a_restarted_agent_stops_what_an_interrupted_job_left_running(tmp_path):
    import subprocess
    import psutil
    run_dir = tmp_path / "work" / "runs" / "j-orphan"
    run_dir.mkdir(parents=True)
    (run_dir / "log.txt").write_text("serving…\n")
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    try:
        (run_dir / "pid").write_text(f"{child.pid} {psutil.Process(child.pid).create_time()}")
        r = Runner(tmp_path / "work", tmp_path / "models")       # a new agent finds the interrupted run
        assert child.wait(timeout=15) is not None                # … and stopped its process
        assert r.status("j-orphan").state == "failed" and "stopped the 1 process" in r.status("j-orphan").reason
    finally:
        if child.poll() is None:
            child.kill()


def test_a_reused_pid_is_left_alone(tmp_path):
    import subprocess
    import psutil
    run_dir = tmp_path / "work" / "runs" / "j-old"
    run_dir.mkdir(parents=True)
    (run_dir / "log.txt").write_text("x\n")
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        (run_dir / "pid").write_text(f"{other.pid} {psutil.Process(other.pid).create_time() - 3600}")   # same id, older start
        Runner(tmp_path / "work", tmp_path / "models")
        time.sleep(0.5)
        assert other.poll() is None                               # not ours: still running
    finally:
        other.kill()

"""--cache: folders kept between a project's jobs, and never a stale build because of them."""
import io
import os
import shutil
import time
from pathlib import Path

import pytest

from nexus_cluster import cli
from nexus_cluster.agent import runner as runner_module
from nexus_cluster.agent.runner import Runner
from nexus_cluster.models import Job, JobSpec, RunRequest
from nexus_cluster.server.jobs import cache_key

# Reused from the CLI's own tests: a real coordinator and agent, in-process.
from test_cli import client  # noqa: F401
from test_cli import PY


@pytest.fixture
def runner(tmp_path):
    return Runner(tmp_path / "work")


def snapshot(runner, folder):
    body, digest, _ = cli.build_snapshot(folder)
    runner.store_project(digest, io.BytesIO(body))
    return digest


def run(runner, digest, command, job_id, key="demo-1", cache=("build",)):
    runner.start(RunRequest(job_id=job_id, command=command, project=digest, cache=list(cache), cache_key=key))
    return wait(runner, job_id)


def wait(runner, job_id):
    deadline = time.time() + 20
    while (s := runner.status(job_id)).state == "running":
        assert time.time() < deadline, f"{job_id} never finished"
        time.sleep(0.02)
    return s


def log(runner, job_id):
    return (runner.runs_dir / job_id / "log.txt").read_text()


def project(tmp_path, **files):
    folder = tmp_path / "demo"
    folder.mkdir(exist_ok=True)
    for name, text in files.items():
        (folder / name.replace("__", ".")).write_text(text)
    return folder


def test_a_folder_survives_into_the_next_snapshot_of_the_project(runner, tmp_path):
    first = snapshot(runner, project(tmp_path, app__py="1"))
    assert run(runner, first, "mkdir build && echo made > build/stamp", "j1").state == "finished"
    assert "nothing kept yet for build" in log(runner, "j1") and "kept build" in log(runner, "j1")
    assert not (runner.project_dir(first) / "build").exists()     # the old snapshot doesn't hold its own copy on disk

    second = snapshot(runner, project(tmp_path, app__py="2"))
    assert second != first
    assert run(runner, second, "cat build/stamp", "j2").state == "finished"
    assert "made" in log(runner, "j2") and "restored build" in log(runner, "j2")


def test_a_failed_job_keeps_what_it_built(runner, tmp_path):
    first = snapshot(runner, project(tmp_path, app__py="1"))
    assert run(runner, first, "mkdir build && echo partial > build/stamp; exit 3", "j1").state == "failed"
    second = snapshot(runner, project(tmp_path, app__py="2"))
    assert run(runner, second, "cat build/stamp", "j2").state == "finished"
    assert "partial" in log(runner, "j2")


@pytest.mark.skipif(not shutil.which("make"), reason="needs make")
def test_changed_code_is_always_rebuilt_by_a_date_comparing_tool(runner, tmp_path):
    """Snapshots unpack dated 1970. Without the guard, make calls the kept output up to date and ships the old code."""
    rule = "build/app: src.txt\n\tmkdir -p build\n\tcp src.txt build/app\n"
    folder = project(tmp_path, Makefile=rule, src__txt="old code\n")
    old = snapshot(runner, folder)
    assert run(runner, old, "make && cat build/app", "j1").state == "finished"

    new = snapshot(runner, project(tmp_path, src__txt="new code\n"))
    assert run(runner, new, "make && cat build/app", "j2").state == "finished"
    assert "new code" in log(runner, "j2") and "re-dated" in log(runner, "j2")

    # Going back to code that was built earlier is a change too: the kept output is from the newer code.
    assert run(runner, old, "make && cat build/app", "j3").state == "finished"
    assert "old code" in log(runner, "j3")


@pytest.mark.skipif(not shutil.which("make"), reason="needs make")
def test_the_same_code_reuses_the_cache_without_rebuilding(runner, tmp_path):
    rule = "build/app: src.txt\n\tmkdir -p build\n\tcp src.txt build/app\n\techo COMPILED\n"
    digest = snapshot(runner, project(tmp_path, Makefile=rule, src__txt="code\n"))
    run(runner, digest, "make", "j1")
    assert "COMPILED" in log(runner, "j1")
    assert run(runner, digest, "make", "j2").state == "finished"
    assert "COMPILED\n" not in log(runner, "j2").split("\n", 2)[2] and "re-dated" not in log(runner, "j2")


def test_two_checkouts_with_one_folder_name_get_separate_caches():
    job = dict(id="j", name="n", command="c", project=None, project_name="app", accelerator="cpu", gpu_memory_gb=0,
               cpus=1, status="queued", created_at=0.0, time_limit_hours=None, pull_outputs=False, notify=False)
    here, there = (cache_key(Job(**job, project_path=p)) for p in ("/a/app", "/b/app"))
    assert here != there and here.startswith("app-") and there.startswith("app-")
    assert RunRequest(job_id="j", cache_key=here).cache_key == here


def test_separate_keys_dont_share(runner, tmp_path):
    digest = snapshot(runner, project(tmp_path, app__py="1"))
    run(runner, digest, "mkdir build && echo one > build/stamp", "j1", key="one-1")
    assert run(runner, digest, "test ! -e build", "j2", key="two-2").state == "finished"


def test_jobs_of_one_snapshot_dont_lose_the_folder_while_another_is_using_it(runner, tmp_path):
    digest = snapshot(runner, project(tmp_path, app__py="1"))
    runner.start(RunRequest(job_id="slow", command="mkdir -p build; sleep 1; test -d build", project=digest,
                            cache=["build"], cache_key="demo-1"))
    time.sleep(0.2)
    assert run(runner, digest, "true", "quick").state == "finished"
    assert wait(runner, "slow").state == "finished"
    assert (runner.caches / "demo-1" / "kept" / "build").is_dir()


def refuse_to_move(monkeypatch, folder_name):
    """What Windows does when a leftover process holds a folder open."""
    real = Path.rename

    def rename(self, target):
        if self.name == folder_name and "projects" in self.parts:
            raise PermissionError("[WinError 5] Access is denied")
        return real(self, target)
    monkeypatch.setattr(Path, "rename", rename)


def test_a_folder_that_wont_move_is_collected_by_the_next_job(runner, tmp_path, monkeypatch):
    first = snapshot(runner, project(tmp_path, app__py="1"))
    run(runner, first, "mkdir build && echo good > build/stamp", "j1")
    second = snapshot(runner, project(tmp_path, app__py="2"))
    with monkeypatch.context() as m:
        refuse_to_move(m, "build")
        assert run(runner, second, "echo locked >> build/stamp", "j2").state == "finished"
    assert "couldn't keep build" in log(runner, "j2")

    third = snapshot(runner, project(tmp_path, app__py="3"))
    assert run(runner, third, "cat build/stamp", "j3").state == "finished"
    assert "good" in log(runner, "j3") and "locked" in log(runner, "j3")
    assert "restored build" in log(runner, "j3") and "re-dated" in log(runner, "j3")


def test_a_folder_still_held_open_doesnt_stop_the_next_job(runner, tmp_path, monkeypatch):
    first = snapshot(runner, project(tmp_path, app__py="1"))
    run(runner, first, "mkdir build", "j1")
    second = snapshot(runner, project(tmp_path, app__py="2"))
    third = snapshot(runner, project(tmp_path, app__py="3"))
    with monkeypatch.context() as m:
        refuse_to_move(m, "build")
        run(runner, second, "true", "j2")
        assert run(runner, third, "test ! -e build", "j3").state == "finished"
    assert "nothing kept yet for build" in log(runner, "j3")


@pytest.mark.skipif(not shutil.which("make"), reason="needs make")
def test_going_back_to_older_code_after_a_stranded_folder_still_rebuilds(runner, tmp_path, monkeypatch):
    rule = "build/app: src.txt\n\tmkdir -p build\n\tcp src.txt build/app\n"
    old = snapshot(runner, project(tmp_path, Makefile=rule, src__txt="old code\n"))
    run(runner, old, "make", "j1")
    new = snapshot(runner, project(tmp_path, src__txt="new code\n"))
    with monkeypatch.context() as m:
        refuse_to_move(m, "build")
        run(runner, new, "make", "j2")
    assert run(runner, old, "make && cat build/app", "j3").state == "finished"
    assert "old code" in log(runner, "j3")


def test_a_failed_move_puts_back_a_cache_it_set_aside(runner, tmp_path, monkeypatch):
    digest = snapshot(runner, project(tmp_path, app__py="1"))
    run(runner, digest, "mkdir build && echo good > build/stamp", "j1")
    (runner.project_dir(digest) / "build").mkdir()    # the snapshot's folder already has one, so the kept copy stays put
    with monkeypatch.context() as m:
        refuse_to_move(m, "build")
        run(runner, digest, "true", "j2")
    assert (runner.caches / "demo-1" / "kept" / "build" / "stamp").read_text().strip() == "good"


def test_a_half_kept_cache_never_claims_to_match_the_code(runner, tmp_path, monkeypatch):
    """One folder moved and one didn't: they're from different code, so the next job must re-date even on this code."""
    both = ["build", "other"]
    first = snapshot(runner, project(tmp_path, app__py="1"))
    run(runner, first, "mkdir build other", "j1", cache=both)
    second = snapshot(runner, project(tmp_path, app__py="2"))
    with monkeypatch.context() as m:
        refuse_to_move(m, "other")
        run(runner, second, "mkdir -p other; true", "j2", cache=both)
    assert not (runner.caches / "demo-1" / "snapshot").exists()
    assert run(runner, first, "test -d build", "j3", cache=both).state == "finished"
    assert "re-dated" in log(runner, "j3")


@pytest.mark.parametrize("bad", ["/etc", "../up", "a/../../b", "..", ".", "", "C:\\x", "a\\b", ".duet-complete"])
def test_a_cache_folder_must_stay_inside_the_project(bad):
    with pytest.raises(ValueError, match="inside the project"):
        RunRequest(job_id="j", cache=[bad])
    with pytest.raises(ValueError, match="inside the project"):
        JobSpec(name="n", command="c", cache=[bad])


@pytest.mark.parametrize("bad", ["../x", "a/b", "/x", ".hidden", "a b"])
def test_a_cache_key_is_one_plain_folder(bad):
    with pytest.raises(ValueError, match="bad cache key"):
        RunRequest(job_id="j", cache_key=bad)


def test_paths_are_tidied_and_repeats_dropped():
    assert JobSpec(name="n", command="c", cache=["./node_modules/", "node_modules", "a//b"]).cache == ["node_modules", "a/b"]


def test_caches_unused_for_a_month_are_removed_and_recent_ones_stay(runner, tmp_path):
    digest = snapshot(runner, project(tmp_path, app__py="1"))
    run(runner, digest, "mkdir build", "j1", key="old-1")
    old = runner.caches / "old-1"
    long_ago = time.time() - runner_module.CACHE_UNUSED_S - 60
    os.utime(old, (long_ago, long_ago))
    run(runner, digest, "mkdir build", "j2", key="new-1")
    deadline = time.time() + 5
    while old.exists():
        assert time.time() < deadline, "the old cache was never removed"
        time.sleep(0.02)
    assert (runner.caches / "new-1" / "kept" / "build").is_dir()


def test_the_cli_sends_cache_folders_through_to_the_agent(client, tmp_path, capsys):  # noqa: F811
    folder = project(tmp_path, job__py="print('working')\n")
    args = ["cpu", "--dir", str(folder), "--cpus", "1", "--cache", "./build/", PY, "job.py"]
    assert cli.main(args, client=client) == 0
    [job] = client.get("/v1/jobs").json()
    assert job["cache"] == ["build"]


def test_the_cli_refuses_a_folder_the_snapshot_holds(client, tmp_path, capsys):  # noqa: F811
    folder = project(tmp_path, job__py="print('working')\n")
    (folder / "src").mkdir()
    (folder / "src" / "a.py").write_text("1")
    assert cli.main(["cpu", "--dir", str(folder), "--cache", "src", PY, "job.py"], client=client) != 0
    assert "part of the snapshot" in capsys.readouterr().err


def test_the_cli_refuses_a_cache_without_a_project(client, capsys):  # noqa: F811
    assert cli.main(["cpu", "--no-project", "--cache", "x", "echo", "hi"], client=client) != 0
    assert "needs a project" in capsys.readouterr().err


def test_the_cli_refuses_a_path_outside_the_project(client, tmp_path, capsys):  # noqa: F811
    folder = project(tmp_path, job__py="print('working')\n")
    assert cli.main(["cpu", "--dir", str(folder), "--cache", "../up", PY, "job.py"], client=client) != 0
    assert "inside the project" in capsys.readouterr().err

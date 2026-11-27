"""Starting a stopped agent (server/revive.py), with a stand-in for SSH."""
import asyncio
import time
from types import SimpleNamespace

from nexus_cluster.server import revive
from nexus_cluster.server.revive import Reviver


def cluster(**online):
    urls = {"forge": "http://192.0.2.200:7421", "atlas": "http://127.0.0.1:7421", "quartz": "http://laptop.local:7421"}
    return SimpleNamespace(nodes={n: SimpleNamespace(cfg=SimpleNamespace(url=urls[n]), online=up) for n, up in online.items()})


def runner(answers, c=None, comes_back=True):
    """answers: node → (exit code, stdout, stderr). Records the argv of each call."""
    calls = []

    async def run(argv):
        calls.append(argv)
        node = "atlas" if argv[0] == "/bin/sh" else argv[-2].removeprefix("nexus-")
        code, out, err = answers[node]
        if c is not None and comes_back and out.startswith("started"):
            c.nodes[node].online = True
        return code, out, err
    return run, calls


def test_ssh_for_remote_nodes_and_the_script_for_the_coordinators_own():
    c = cluster(forge=False, atlas=False)
    rv = Reviver(c)
    assert rv.argv("forge")[-2:] == ["nexus-forge", "start"] and rv.argv("forge")[0] == "ssh"
    assert rv.argv("atlas") == ["/bin/sh", str(revive.SCRIPTS / "start-agent.sh")]
    assert (revive.SCRIPTS / "start-agent.sh").exists() and (revive.SCRIPTS / "start-agent.ps1").exists()


def test_start_waits_for_the_node_to_come_back():
    c = cluster(forge=False)
    run, calls = runner({"forge": (0, "started (its task had been disabled; re-enabled)\n", "")}, c)
    ok, msg = asyncio.run(Reviver(c, run=run).start("forge"))
    assert ok and msg == "Started forge's agent: its task had been disabled; re-enabled." and len(calls) == 1


def test_what_each_failure_says():
    c = cluster(forge=False, quartz=False, atlas=False)
    run, _ = runner({
        "quartz": (255, "", "ssh: connect to host laptop.local port 22: Operation timed out"),
        "forge": (255, "", "user@192.0.2.200: Permission denied (publickey)."),
        "atlas": (1, "error: nobody is logged in, and the agent runs in your login session\n", ""),
    }, c)
    rv = Reviver(c, run=run)
    assert asyncio.run(rv.start("quartz")) == (False, "quartz doesn't answer over SSH: it's asleep, off or off the network.")
    assert "deploy.sh revive-keys" in asyncio.run(rv.start("forge"))[1]
    assert asyncio.run(rv.start("atlas")) == (False, "Nobody is logged in, and the agent runs in your login session")
    assert rv.last["quartz"].startswith("quartz doesn't answer")


def test_already_running_means_the_network_not_the_agent():
    c = cluster(forge=False)
    run, _ = runner({"forge": (0, "already running\n", "")}, c)
    ok, msg = asyncio.run(Reviver(c, run=run).start("forge"))
    assert not ok and "can't reach it" in msg


def test_online_nodes_are_left_alone():
    c = cluster(forge=True)
    run, calls = runner({}, c)
    assert asyncio.run(Reviver(c, run=run).start("forge")) == (True, "forge is online.") and calls == []


def test_auto_tries_after_a_while_a_few_times_and_says_when_it_worked():
    c = cluster(forge=False, quartz=False)
    sent = []

    async def emit(note):
        sent.append(note)
    run, calls = runner({"forge": (0, "started\n", ""), "quartz": (255, "", "Operation timed out")}, c)
    rv = Reviver(c, emit=emit, run=run)
    asyncio.run(rv.auto_step())
    assert calls == []                                            # just went offline: wait
    for n in ("forge", "quartz"):
        rv.down_since[n] = time.time() - revive.AUTO_AFTER_S - 1
    asyncio.run(rv.auto_step())
    assert len(calls) == 2 and c.nodes["forge"].online
    assert [s["title"] for s in sent] == ["Nexus restarted forge's agent"]
    asyncio.run(rv.auto_step())
    assert len(calls) == 2                                        # quartz: not again until AUTO_EVERY_S
    for i in range(5):                                            # … and at most AUTO_TRIES times
        rv.tries["quartz"] = (rv.tries["quartz"][0], 0.0)
        asyncio.run(rv.auto_step())
    assert sum(a[-2] == "nexus-quartz" for a in calls) == revive.AUTO_TRIES
    c.nodes["quartz"].online = True
    asyncio.run(rv.auto_step())
    assert "quartz" not in rv.tries and "quartz" not in rv.last   # back: the next outage starts fresh

"""Start a node's agent when it has stopped (docs/PHASE5.md, 5d): from Start agent on an offline Fleet card, and on
its own when a node has been offline AUTO_AFTER_S.

The coordinator can't reach a stopped agent over HTTP, so it goes over SSH: `ssh nexus-<id>` with a key that
`deploy.sh revive-keys` installs on each node with a forced command, so the key can only run that node's
scripts/start-agent.{sh,ps1} (start the agent if it isn't running). The node the coordinator itself runs on (an
agent at 127.0.0.1) runs the script directly. A machine that is asleep, off or away doesn't answer SSH: nothing
happens and the node stays offline.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import urlparse

if TYPE_CHECKING:
    from .app import Cluster

log = logging.getLogger("nexus.revive")

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
SSH_PREFIX = "nexus-"            # the coordinator's ~/.ssh/config: Host nexus-<id> (deploy.sh revive-keys)
SSH_TIMEOUT_S = 8
SCRIPT_TIMEOUT_S = 45
ONLINE_WAIT_S = 30               # after "started": until the coordinator's own poll sees the agent
AUTO_AFTER_S = 180               # offline this long → try starting its agent
AUTO_EVERY_S = 600               # … again after this long
AUTO_TRIES = 3                   # … at most this many times per time offline


def _is_local(url: str) -> bool:
    host = urlparse(url).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class Reviver:
    def __init__(self, cluster: Cluster, emit: Callable[[dict[str, Any]], Any] | None = None,
                 run: Callable[[list[str]], Any] | None = None) -> None:
        self.cluster = cluster
        self.emit = emit                     # async: a notification (an agent Nexus brought back by itself)
        self._run_cmd = run or _run          # tests: a stand-in for the subprocess
        self.down_since: dict[str, float] = {}
        self.tries: dict[str, tuple[int, float]] = {}
        self.last: dict[str, str] = {}       # node → what the last try said, for the offline notification
        self.busy: set[str] = set()

    def argv(self, node_id: str) -> list[str]:
        st = self.cluster.nodes[node_id]
        if _is_local(st.cfg.url):
            return ["/bin/sh", str(SCRIPTS / "start-agent.sh")]
        return ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={SSH_TIMEOUT_S}", f"{SSH_PREFIX}{node_id}", "start"]

    async def start(self, node_id: str) -> tuple[bool, str]:
        """Start the node's agent. (True, what happened) once the coordinator sees the node online again."""
        st = self.cluster.nodes.get(node_id)
        if st is None:
            return False, f"There is no node {node_id}."
        if st.online:
            return True, f"{node_id} is online."
        if node_id in self.busy:
            return False, f"Already starting {node_id}'s agent."
        self.busy.add(node_id)
        try:
            ok, message = await self._start(node_id)
        finally:
            self.busy.discard(node_id)
        self.last[node_id] = message
        log.warning("start agent on %s: %s", node_id, message)
        return ok, message

    async def _start(self, node_id: str) -> tuple[bool, str]:
        st = self.cluster.nodes[node_id]
        try:
            code, out, err = await self._run_cmd(self.argv(node_id))
        except asyncio.TimeoutError:
            return False, f"{node_id} didn't finish starting its agent within {SCRIPT_TIMEOUT_S} s."
        line = next((x.strip() for x in reversed(out.splitlines()) if x.strip()), "")
        if code == 255 or (not line and code != 0):          # ssh itself failed
            if ("Could not resolve hostname" in err and SSH_PREFIX in err) or "Permission denied" in err:
                return False, (f"atlas isn't set up to start agents on {node_id} yet. "
                               "Run scripts/deploy.sh revive-keys from your Mac.")
            return False, f"{node_id} doesn't answer over SSH: it's asleep, off or off the network."
        if line.startswith("error:"):
            why = line[len("error:"):].strip()
            return False, why[:1].upper() + why[1:]
        if line == "already running":
            return False, (f"{node_id}'s agent is running, but the coordinator can't reach it on its port. "
                           "Check the firewall and the network.")
        if not line.startswith("started"):
            return False, f"Unexpected answer from {node_id}: {line or err.strip()[:200]}"
        detail = line[len("started"):].strip(" ()")
        deadline = time.monotonic() + ONLINE_WAIT_S
        while time.monotonic() < deadline:
            if st.online:
                return True, f"Started {node_id}'s agent" + (f": {detail}." if detail else ".")
            await asyncio.sleep(1)
        return False, f"{node_id}'s agent started, but the coordinator doesn't hear from it yet."

    async def auto_step(self) -> None:
        """Start the agent of any node that has been offline a while, a few times, and say so when it worked."""
        now = time.time()
        for node_id, st in list(self.cluster.nodes.items()):
            if st.online:
                self.down_since.pop(node_id, None)
                self.tries.pop(node_id, None)
                self.last.pop(node_id, None)
                continue
            since = self.down_since.setdefault(node_id, now)
            n, last = self.tries.get(node_id, (0, 0.0))
            if now - since < AUTO_AFTER_S or n >= AUTO_TRIES or now - last < AUTO_EVERY_S or node_id in self.busy:
                continue
            self.tries[node_id] = (n + 1, now)
            ok, message = await self.start(node_id)
            if ok and self.emit:
                await self.emit({"kind": "node", "level": "info", "title": f"Nexus restarted {node_id}'s agent",
                                 "body": f"It had stopped {int((now - since) // 60)} min earlier. {message}", "node": node_id})


async def _run(argv: list[str]) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), SCRIPT_TIMEOUT_S)
    except asyncio.TimeoutError:
        proc.kill()
        raise
    return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")

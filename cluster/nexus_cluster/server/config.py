"""cluster.toml: which agents duet-server polls."""
from __future__ import annotations

import logging
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from ..accents import ACCENTS, NEUTRAL, next_accent

log = logging.getLogger(__name__)


@dataclass
class NodeConfig:
    id: str
    url: str
    name: str
    role: str = "worker"
    accent: str = "neutral"
    cpu_first: bool = False
    machine: str = ""                   # the computer's own name, shown beside the node's


@dataclass
class ClusterConfig:
    nodes: list[NodeConfig]
    interconnect: str
    token: str | None
    # Google accounts allowed to submit jobs through the Firestore bridge. Empty: accept anyone the
    # Firestore rules let through (the rules already require the owner; this is a second lock).
    owners: list[str] = field(default_factory=list)
    # Can only ask for jobs (tickets) and follow them: for agents. None: no such token.
    request_token: str | None = None


def load(path: str | Path, token_file: str | Path | None = None) -> ClusterConfig:
    doc = tomllib.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    nodes = [NodeConfig(id=n["id"], url=n["url"], name=n.get("name", n["id"]), role=n.get("role", "worker"),
                        accent=n.get("accent", ""), cpu_first=bool(n.get("cpu_first", False)), machine=n.get("machine", "")) for n in doc.get("node", [])]
    if not nodes:
        raise SystemExit(f"{path}: no [[node]] entries")
    for n in nodes:
        if n.accent and n.accent not in (*ACCENTS, NEUTRAL):
            raise SystemExit(f"{path}: node {n.id}: unknown accent {n.accent!r} (one of {', '.join(ACCENTS)})")
    # A node without an accent takes the next colour nobody has pinned yet.
    for n in nodes:
        if not n.accent:
            n.accent = next_accent(m.accent for m in nodes if m.accent)
            log.warning('node %s has no accent; using %r. Add accent = "%s" to %s to keep it.', n.id, n.accent, n.accent, path)
    token = os.environ.get("DUET_TOKEN")
    tf = Path(token_file or Path.home() / ".duet" / "token").expanduser()
    if not token and tf.exists():
        token = tf.read_text().strip()
    owners = [str(e).strip().lower() for e in doc.get("owners", []) if str(e).strip()]
    request_token = os.environ.get("NEXUS_REQUEST_TOKEN")
    rf = tf.with_name("request-token")
    if not request_token and rf.exists():
        request_token = rf.read_text().strip()
    return ClusterConfig(nodes=nodes, interconnect=doc.get("interconnect", "unknown"), token=token, owners=owners,
                         request_token=request_token or None)

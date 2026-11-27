"""Notifications (docs/PHASE5.md, 5d): what is worth telling the owner, written to /notifications and pushed.

  job        failed (always), finished (when the job asked: JobSpec.notify)
  sweep      once, when every trial of a sweep has ended
  serve      a model serve that failed (not one you stopped)
  alert      nexus_track's wandb.alert(title, text)
  node       offline for NODE_OFFLINE_S, and back again (not laptops: they sleep and leave; a job cut off still fails)

Each event has a key kept in bridge.db, so it is sent once, across coordinator restarts. On its first run the
notifier marks everything that already happened as sent, so a fresh deploy doesn't replay history. Push goes
through Firebase Cloud Messaging to the browsers the owners registered (/push_tokens); the Mac app shows them
natively from /notifications.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from .app import Cluster
    from .jobs import Scheduler
    from .track import Tracking

log = logging.getLogger("nexus.notify")

NODE_OFFLINE_S = 600
LOOKBACK_S = 24 * 3600         # only jobs that ended this recently are considered
KEEP_S = 30 * 24 * 3600        # notifications are deleted after this


class Sent:
    """The keys of events already notified, on disk."""

    def __init__(self, path: Path) -> None:
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.lock = threading.Lock()
        with self.lock, self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS notified (key TEXT PRIMARY KEY, at REAL)")
            self.db.execute("CREATE TABLE IF NOT EXISTS notify_meta (k TEXT PRIMARY KEY, v TEXT)")

    def has(self, key: str) -> bool:
        with self.lock:
            return self.db.execute("SELECT 1 FROM notified WHERE key = ?", (key,)).fetchone() is not None

    def add(self, key: str) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT OR IGNORE INTO notified VALUES (?, ?)", (key, time.time()))

    def seeded(self) -> bool:
        with self.lock:
            return self.db.execute("SELECT 1 FROM notify_meta WHERE k = 'seeded'").fetchone() is not None

    def mark_seeded(self) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO notify_meta VALUES ('seeded', '1')")


class Notifier:
    def __init__(self, cluster: Cluster, scheduler: Scheduler, tracking: Tracking | None, data_dir: Path,
                 emit: Callable[[dict[str, Any]], Any]) -> None:
        self.cluster, self.scheduler, self.tracking = cluster, scheduler, tracking
        self.sent = Sent(data_dir / "bridge.db")
        self.emit = emit                                # async: writes /notifications and pushes
        self.offline_since: dict[str, float] = {}
        self.why_offline: Callable[[str], str | None] = lambda _node: None   # the last try at starting its agent

    # ── what happened ─────────────────────────────────────────────────────
    def events(self) -> list[tuple[str, dict[str, Any]]]:
        """(key, notification) for everything worth telling, sent or not; the caller drops what was sent."""
        now = time.time()
        out: list[tuple[str, dict[str, Any]]] = []
        jobs = [j for j in self.scheduler.store.recent(300)]
        ended = [j for j in jobs if j.status in ("finished", "failed", "cancelled") and (j.finished_at or 0) > now - LOOKBACK_S]
        groups: dict[str, list] = {}
        for j in jobs:
            if j.kind == "job" and j.group:
                groups.setdefault(j.group, []).append(j)
        for j in jobs:
            if j.status == "held":
                out.append((f"ticket:{j.id}", {"kind": "ticket", "level": "warn", "title": f"{j.name} is asking to run",
                                               "body": f"From {j.requested_by or 'someone unnamed'}. Accept or decline it in Nexus.",
                                               "job_id": j.id}))
        for j in ended:
            if j.kind == "serve":
                if j.status == "failed":
                    out.append((f"serve:{j.id}", {"kind": "serve", "level": "error", "title": f"Serving {j.meta.get('model', j.name)} failed",
                                                  "body": j.reason or "The server stopped.", "job_id": j.id, "node": j.node}))
            elif not j.group:
                if j.status == "failed":
                    out.append((f"job:{j.id}", {"kind": "job", "level": "error", "title": f"{j.name} failed",
                                                "body": f"{j.reason or 'It failed'} on {j.node or 'the cluster'}.", "job_id": j.id, "node": j.node}))
                elif j.status == "finished" and j.notify:
                    took = _took(j)
                    out.append((f"job:{j.id}", {"kind": "job", "level": "success", "title": f"{j.name} finished",
                                                "body": f"On {j.node}{took}.", "job_id": j.id, "node": j.node}))
        for group, trials in groups.items():
            if any(t.status in ("queued", "running") for t in trials):
                continue
            last = max((t.finished_at or 0) for t in trials)
            if last < now - LOOKBACK_S:
                continue
            done = sum(t.status == "finished" for t in trials)
            failed = sum(t.status == "failed" for t in trials)
            name = trials[0].name.split(" · ")[0]
            out.append((f"sweep:{group}", {"kind": "sweep", "level": "error" if failed and not done else "success",
                                            "title": f"Sweep {name} ended",
                                            "body": f"{done} of {len(trials)} trials finished" + (f", {failed} failed." if failed else "."),
                                            "sweep_id": group}))
        if self.tracking:
            for j in ended + [j for j in jobs if j.status == "running"]:
                meta = self.tracking.store.meta(j.id)
                for a in (meta or {}).get("alerts", []):
                    level = {"WARN": "warn", "ERROR": "error"}.get(str(a.get("level")).upper(), "info")
                    out.append((f"alert:{j.id}:{a['seq']}", {"kind": "alert", "level": level, "title": a["title"],
                                                             "body": a.get("text") or f"From {j.name}.", "job_id": j.id, "node": j.node}))
        for node_id, st in self.cluster.nodes.items():
            if st.info is not None and st.info.portable:
                self.offline_since.pop(node_id, None)
                continue
            if st.online:
                since = self.offline_since.pop(node_id, None)
                if since is not None and self.sent.has(f"offline:{node_id}:{int(since)}"):
                    out.append((f"back:{node_id}:{int(since)}", {"kind": "node", "level": "success", "title": f"{node_id} is back",
                                                                 "body": f"After {_mins(now - since)} offline.", "node": node_id}))
            else:
                since = self.offline_since.setdefault(node_id, now)
                if now - since >= NODE_OFFLINE_S:
                    why = self.why_offline(node_id)
                    out.append((f"offline:{node_id}:{int(since)}", {"kind": "node", "level": "warn", "title": f"{node_id} is offline",
                                                                    "body": f"For {_mins(now - since)}: asleep, off, or its agent stopped. "
                                                                            "Jobs pinned to it wait."
                                                                            + (f" Nexus couldn't start its agent: {why}" if why else ""),
                                                                    "node": node_id}))
        return out

    async def step(self) -> int:
        """Send what hasn't been sent. Returns how many were sent."""
        events = self.events()
        if not self.sent.seeded():                     # first run: history is not news
            for key, _ in events:
                self.sent.add(key)
            self.sent.mark_seeded()
            return 0
        n = 0
        for key, note in events:
            if self.sent.has(key):
                continue
            self.sent.add(key)                         # before sending: a failed push is not retried forever
            try:
                await self.emit(note)
                n += 1
            except Exception:
                log.exception("notification %s failed", key)
        return n


def _took(job) -> str:
    if job.started_at and job.finished_at:
        return f" after {_mins(job.finished_at - job.started_at)}"
    return ""


def _mins(s: float) -> str:
    s = max(0, int(s))
    return f"{s // 60} min" if s < 3600 else f"{s / 3600:.1f} h"

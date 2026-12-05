"""Experiment tracking on the coordinator (docs/PHASE5.md, 5a).

Jobs log with fermion_track (cluster/client, plus nexus_track alias) into a file the agent serves at /v1/runs/{job}/track,
alongside the agent's own records (DUET_METRIC points, system samples). `Tracking` pulls those
records from every node and `TrackStore` keeps all of them in ~/.duet/track.db, so nothing is lost
to Firestore's quotas: the bridge publishes a downsampled copy (`series`).

Record kinds (one JSON object per line, `t` = epoch seconds):
  init      {id, name, project, tags, notes, group, job_type, client}
  config    {data}                      merged into the run's config
  log       {step, data: {name: value}} points; from the agent with "src": "stdout"
  system    {data: {gpu, cpu, ram_gb, …}}  stored as system/<name>, step = seconds since the first record
  summary   {data, auto?}               set by hand, or the client's final last/best values (auto)
  define    {name, step_metric, summary}
  artifact  {name, type, description, metadata, aliases, dir, digest, size, files: [{path, size, sha256}]}
            versioned here: name:v0, v1, … by content digest (the same files keep their version)
  use       {name, alias}               the run used this artifact (lineage)
  media     {key, step, files: [{path, caption, width, height, size}]}   images (fermion_track.Image)
  alert     {title, text, level}
  finish    {exit_code, steps}
"""
from __future__ import annotations

import asyncio
import json
import secrets
import logging
import math
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from ..models import TrackChunk

if TYPE_CHECKING:
    from .app import Cluster
    from .jobs import Scheduler

log = logging.getLogger("nexus.track")

PULL_EVERY_S = 3
LINK_TTL_S = 15 * 60          # a download link from the app works this long (LAN only; see download_link)
FOLLOW_ENDED_S = 600          # keep pulling an ended job this long until its files are read to the end
POINT_BUDGET = 20_000         # points across all metrics in one published series (Firestore's 1 MiB document limit)
MAX_POINTS = 1_000            # per metric
MIN_POINTS = 100
RANGE_POINTS = 2_000          # most one zoomed-in range answers with before thinning it too
MEDIA_PER_KEY = 200          # images per key in the published index (all of them stay on the node)
SYSTEM_PREFIX = "system/"


def json_safe(obj: Any) -> Any:
    """NaN and infinities as None, for JSON that has to be strict (the HTTP API)."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [json_safe(v) for v in obj]
    return obj


def _empty_meta() -> dict[str, Any]:
    return {"config": {}, "summary": {}, "auto_summary": {}, "defines": {}, "artifacts": [], "alerts": [],
            "tags": [], "notes": None, "project": None, "name": None, "group": None, "job_type": None,
            "client": None, "finished": False, "t0": None}


def _float(v: Any) -> float | None:
    """A number from a record (NaN and infinities included: a diverging loss is worth seeing), else None."""
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str) and v.lower() in ("nan", "inf", "-inf", "infinity", "-infinity"):
        return float(v)
    return None


def _thin(pts: list[tuple[float, float, float]], per: int) -> dict[str, list]:
    """Points as {step, value}, or when there are more than `per`, equal-count buckets: each bucket's mean, its min and
    max (so spikes stay visible) and its last step."""
    if len(pts) <= per:
        return {"step": [p[0] for p in pts], "value": [p[2] for p in pts]}
    size = math.ceil(len(pts) / per)
    step, value, lo, hi = [], [], [], []
    for i in range(0, len(pts), size):
        b = [p[2] for p in pts[i:i + size]]
        fin = [x for x in b if math.isfinite(x)]
        step.append(pts[min(i + size, len(pts)) - 1][0])
        value.append(sum(fin) / len(fin) if fin else b[-1])
        lo.append(min(fin) if fin else b[-1])
        hi.append(max(fin) if fin else b[-1])
    return {"step": step, "value": value, "min": lo, "max": hi}


class TrackStore:
    def __init__(self, path: Path | str) -> None:
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.lock = threading.Lock()
        self.changed_artifacts: set[str] = set()   # names with a new version or alias since the bridge looked
        with self.lock, self.db:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("""CREATE TABLE IF NOT EXISTS runs (
                job_id TEXT PRIMARY KEY, job_offset INTEGER NOT NULL DEFAULT 0, agent_offset INTEGER NOT NULL DEFAULT 0,
                done INTEGER NOT NULL DEFAULT 0, meta TEXT NOT NULL, rows INTEGER NOT NULL DEFAULT 0, updated REAL)""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS points (
                job_id TEXT NOT NULL, metric TEXT NOT NULL, step REAL NOT NULL, t REAL, value REAL)""")
            self.db.execute("CREATE INDEX IF NOT EXISTS points_job ON points(job_id, metric, step)")
            self.db.execute("""CREATE TABLE IF NOT EXISTS artifacts (
                name TEXT NOT NULL, version INTEGER NOT NULL, type TEXT, digest TEXT NOT NULL, job_id TEXT NOT NULL,
                created REAL, dir TEXT, size INTEGER, description TEXT, metadata TEXT, files TEXT,
                PRIMARY KEY (name, version))""")
            self.db.execute("CREATE TABLE IF NOT EXISTS aliases (name TEXT, alias TEXT, version INTEGER, PRIMARY KEY (name, alias))")
            self.db.execute("CREATE TABLE IF NOT EXISTS uses (job_id TEXT, name TEXT, alias TEXT, t REAL)")
            self.db.execute("""CREATE TABLE IF NOT EXISTS media (job_id TEXT NOT NULL, key TEXT NOT NULL, step REAL NOT NULL,
                idx INTEGER NOT NULL, path TEXT NOT NULL, caption TEXT, width INTEGER, height INTEGER, size INTEGER,
                PRIMARY KEY (job_id, key, step, idx))""")

    # ── reading ───────────────────────────────────────────────────────────
    def cursor(self, job_id: str) -> tuple[int, int, bool]:
        with self.lock:
            row = self.db.execute("SELECT job_offset, agent_offset, done FROM runs WHERE job_id = ?", (job_id,)).fetchone()
        return (row[0], row[1], bool(row[2])) if row else (0, 0, False)

    def meta(self, job_id: str) -> dict[str, Any] | None:
        with self.lock:
            row = self.db.execute("SELECT meta FROM runs WHERE job_id = ?", (job_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def version(self, job_id: str) -> int:
        """Grows whenever the run's records change; the bridge republishes on a new version."""
        with self.lock:
            row = self.db.execute("SELECT rows FROM runs WHERE job_id = ?", (job_id,)).fetchone()
        return row[0] if row else 0

    def metric_names(self, job_id: str) -> list[str]:
        with self.lock:
            rows = self.db.execute("SELECT DISTINCT metric FROM points WHERE job_id = ? ORDER BY metric", (job_id,)).fetchall()
        return [r[0] for r in rows]

    def last_values(self, job_id: str) -> dict[str, float]:
        with self.lock:
            rows = self.db.execute(
                """SELECT metric, value FROM points WHERE rowid IN (
                     SELECT MAX(rowid) FROM points WHERE job_id = ? GROUP BY metric)""", (job_id,)).fetchall()
        return {m: (math.nan if v is None else v) for m, v in rows if not m.startswith(SYSTEM_PREFIX)}

    def summary(self, job_id: str) -> dict[str, Any]:
        """Each metric's last value, the client's final values (best where define_metric asked), then yours."""
        meta = self.meta(job_id) or _empty_meta()
        return {**self.last_values(job_id), **meta["auto_summary"], **meta["summary"]}

    def points(self, job_id: str, metric: str, lo: float | None = None, hi: float | None = None) -> list[tuple[float, float, float]]:
        q, args = "SELECT step, t, value FROM points WHERE job_id = ? AND metric = ?", [job_id, metric]
        if lo is not None:
            q, args = q + " AND step >= ?", [*args, lo]
        if hi is not None:
            q, args = q + " AND step <= ?", [*args, hi]
        with self.lock:
            rows = self.db.execute(q + " ORDER BY step, rowid", args).fetchall()
        return [(s, t, math.nan if v is None else v) for s, t, v in rows]   # SQLite stores NaN as NULL

    def series(self, job_id: str, budget: int = POINT_BUDGET) -> dict[str, dict[str, list]]:
        """Every metric, downsampled so the whole run fits `budget` points: {name: {step, value[, min, max]}}."""
        names = self.metric_names(job_id)
        if not names:
            return {}
        per = max(MIN_POINTS, min(MAX_POINTS, budget // len(names)))
        return {name: _thin(self.points(job_id, name), per) for name in names}

    def points_in(self, job_id: str, metric: str, lo: float, hi: float, budget: int = RANGE_POINTS) -> dict[str, Any]:
        """One metric between two steps, for a chart zoomed in on them: every point when they fit `budget`, otherwise
        thinned as `series` is, and `exact` says which. `total` is how many points the range holds."""
        pts = self.points(job_id, metric, lo, hi)
        return {**_thin(pts, budget), "total": len(pts), "exact": len(pts) <= budget}

    def media_index(self, job_id: str, per_key: int = MEDIA_PER_KEY) -> dict[str, list[dict[str, Any]]]:
        """The run's images by key: {key: [{step, index, caption, width, height, size}]}, the last `per_key` of each."""
        with self.lock:
            rows = self.db.execute("SELECT key, step, idx, caption, width, height, size FROM media WHERE job_id = ? ORDER BY key, step, idx",
                                   (job_id,)).fetchall()
        out: dict[str, list[dict[str, Any]]] = {}
        for key, step, idx, caption, w, h, size in rows:
            out.setdefault(key, []).append({"step": step, "index": idx, "caption": caption, "width": w, "height": h, "size": size})
        return {k: v[-per_key:] for k, v in out.items()}

    def media_path(self, job_id: str, key: str, step: float, index: int) -> str | None:
        with self.lock:
            row = self.db.execute("SELECT path FROM media WHERE job_id = ? AND key = ? AND step = ? AND idx = ?",
                                  (job_id, key, step, index)).fetchone()
        return row[0] if row else None

    def view(self, job_id: str, budget: int = POINT_BUDGET) -> dict[str, Any] | None:
        """What the HTTP API and the bridge show for one run."""
        meta = self.meta(job_id)
        if meta is None:
            return None
        return {"meta": {k: v for k, v in meta.items() if k not in ("auto_summary", "t0")},
                "summary": self.summary(job_id), "series": self.series(job_id, budget), "media": self.media_index(job_id)}

    # ── writing ───────────────────────────────────────────────────────────
    def ingest(self, job_id: str, chunk: TrackChunk) -> int:
        """Store a chunk of records and advance the run's cursor. Returns how many records it held."""
        meta = self.meta(job_id) or _empty_meta()
        rows: list[tuple] = []
        arts: list[dict[str, Any]] = []
        uses: list[dict[str, Any]] = []
        media: list[tuple] = []
        n = 0
        for source, text in (("job", chunk.job), ("agent", chunk.agent)):
            for line in text.splitlines():
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(r, dict):
                    continue
                n += 1
                if r.get("k") == "artifact" and source == "job":
                    arts.append(r)
                elif r.get("k") == "use" and source == "job":
                    uses.append(r)
                elif r.get("k") == "media" and source == "job" and isinstance(r.get("files"), list):
                    step = _float(r.get("step"))
                    for i, f in enumerate(r["files"]):
                        if isinstance(f, dict) and f.get("path") and step is not None:
                            media.append((job_id, str(r.get("key")), step, i, str(f["path"]), f.get("caption"),
                                          int(f.get("width") or 0), int(f.get("height") or 0), int(f.get("size") or 0)))
                else:
                    self._apply(meta, r, rows, source)
        with self.lock, self.db:
            for r in arts:
                art = self._version(job_id, r)
                if art:
                    meta["artifacts"].append(art)
                    self.changed_artifacts.add(art["name"])
            if media:
                self.db.executemany("INSERT OR REPLACE INTO media VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", media)
            for r in uses:
                if r.get("name"):
                    self.db.execute("INSERT INTO uses VALUES (?, ?, ?, ?)", (job_id, str(r["name"]), str(r.get("alias") or "latest"), _float(r.get("t"))))
                    meta.setdefault("used", []).append({"name": str(r["name"]), "alias": str(r.get("alias") or "latest")})
            self.db.execute(
                """INSERT INTO runs (job_id, job_offset, agent_offset, done, meta, rows, updated) VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(job_id) DO UPDATE SET job_offset = excluded.job_offset, agent_offset = excluded.agent_offset,
                     done = excluded.done, meta = excluded.meta, rows = runs.rows + excluded.rows, updated = excluded.updated""",
                (job_id, chunk.next_offset, chunk.next_agent_offset, int(chunk.done), json.dumps(meta, default=str), n,
                 time.time()))
            if rows:
                self.db.executemany("INSERT INTO points (job_id, metric, step, t, value) VALUES (?, ?, ?, ?, ?)",
                                    [(job_id, *row) for row in rows])
        return n

    @staticmethod
    def _apply(meta: dict[str, Any], r: dict[str, Any], rows: list[tuple], source: str) -> None:
        kind, t = r.get("k"), _float(r.get("t"))
        if t is not None and meta.get("t0") is None:
            meta["t0"] = t
        if kind == "init":
            for k in ("project", "name", "notes", "group", "job_type", "client"):
                if r.get(k) is not None:
                    meta[k] = r[k]
            if isinstance(r.get("tags"), list):
                meta["tags"] = [str(x) for x in r["tags"]]
        elif kind == "config" and isinstance(r.get("data"), dict):
            meta["config"].update(r["data"])
        elif kind == "log" and isinstance(r.get("data"), dict):
            step = _float(r.get("step"))
            if step is None or not math.isfinite(step):
                return
            for name, v in r["data"].items():
                if (x := _float(v)) is not None:
                    rows.append((str(name), step, t, x))
        elif kind == "system" and isinstance(r.get("data"), dict) and t is not None:
            step = round(t - (meta.get("t0") or t), 1)
            for name, v in r["data"].items():
                if (x := _float(v)) is not None:
                    rows.append((SYSTEM_PREFIX + str(name), step, t, x))
        elif kind == "summary" and isinstance(r.get("data"), dict):
            meta["auto_summary" if r.get("auto") else "summary"].update(r["data"])
        elif kind == "define" and r.get("name"):
            meta["defines"][str(r["name"])] = {"step_metric": r.get("step_metric"), "summary": r.get("summary")}
        elif kind == "alert" and r.get("title"):
            meta["alerts"].append({"seq": len(meta["alerts"]) + 1, "title": str(r["title"])[:200],
                                   "text": str(r.get("text") or "")[:2000], "level": r.get("level") or "INFO", "t": t})
        elif kind == "finish":
            meta["finished"] = True

    # ── artifacts ─────────────────────────────────────────────────────────
    def _version(self, job_id: str, r: dict[str, Any]) -> dict[str, Any] | None:
        """Give a logged artifact its version (the caller holds the lock, in a transaction)."""
        name, digest = str(r.get("name") or ""), str(r.get("digest") or "")
        if not name or not digest or not isinstance(r.get("files"), list):
            return None
        row = self.db.execute("SELECT version FROM artifacts WHERE name = ? AND digest = ?", (name, digest)).fetchone()
        if row:
            version = row[0]                     # the same files: the version they already have
        else:
            top = self.db.execute("SELECT MAX(version) FROM artifacts WHERE name = ?", (name,)).fetchone()[0]
            version = 0 if top is None else top + 1
            files = [{"path": str(f.get("path")), "size": int(f.get("size") or 0), "sha256": str(f.get("sha256") or "")}
                     for f in r["files"] if isinstance(f, dict)]
            self.db.execute("INSERT INTO artifacts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (name, version, str(r.get("type") or "dataset"), digest, job_id, _float(r.get("t")) or time.time(),
                             str(r.get("dir") or ""), int(r.get("size") or 0), r.get("description"),
                             json.dumps(r.get("metadata") or {}, default=str), json.dumps(files)))
            self.db.execute("INSERT OR REPLACE INTO aliases VALUES (?, 'latest', ?)", (name, version))
        for alias in r.get("aliases") or []:
            alias = str(alias)
            if alias and alias != "latest" and not re.fullmatch(r"v\d+", alias):   # latest moves by itself; v3 is a version
                self.db.execute("INSERT OR REPLACE INTO aliases VALUES (?, ?, ?)", (name, alias, version))
        return {"name": name, "version": version, "type": str(r.get("type") or "dataset"), "size": int(r.get("size") or 0)}

    def _artifact_row(self, row: tuple) -> dict[str, Any]:
        name, version, type_, digest, job_id, created, dir_, size, description, metadata, files = row
        return {"name": name, "version": version, "type": type_, "digest": digest, "job_id": job_id, "created": created,
                "dir": dir_, "size": size, "description": description, "metadata": json.loads(metadata or "{}"),
                "files": json.loads(files or "[]")}

    def artifact(self, name: str, ref: str | int = "latest") -> dict[str, Any] | None:
        """One version: by number (3 or "v3") or alias ("latest", "best")."""
        with self.lock:
            if isinstance(ref, int) or str(ref).lstrip("v").isdigit():
                version = int(str(ref).lstrip("v"))
            else:
                hit = self.db.execute("SELECT version FROM aliases WHERE name = ? AND alias = ?", (name, str(ref))).fetchone()
                if not hit:
                    return None
                version = hit[0]
            row = self.db.execute("SELECT * FROM artifacts WHERE name = ? AND version = ?", (name, version)).fetchone()
            aliases = [a for (a,) in self.db.execute("SELECT alias FROM aliases WHERE name = ? AND version = ?", (name, version))]
        return {**self._artifact_row(row), "aliases": sorted(aliases)} if row else None

    def artifacts(self, name: str | None = None) -> list[dict[str, Any]]:
        """Artifacts by name, each with its versions newest first and the aliases pointing at them."""
        with self.lock:
            q = "SELECT * FROM artifacts" + (" WHERE name = ?" if name else "") + " ORDER BY name, version DESC"
            rows = self.db.execute(q, (name,) if name else ()).fetchall()
            aliases = self.db.execute("SELECT name, alias, version FROM aliases").fetchall()
            used = self.db.execute("SELECT name, alias, job_id FROM uses").fetchall()
        by: dict[str, dict[str, Any]] = {}
        for row in rows:
            v = self._artifact_row(row)
            a = by.setdefault(v["name"], {"name": v["name"], "type": v["type"], "versions": [], "aliases": {}, "used_by": []})
            a["versions"].append(v)
        for n, alias, version in aliases:
            if n in by:
                by[n]["aliases"][alias] = version
        for n, alias, job in used:
            if n in by:
                by[n]["used_by"].append({"job_id": job, "alias": alias})
        return list(by.values())

    def close(self) -> None:
        self.db.close()


class Tracking:
    """Pulls every running job's tracking records from its node into the TrackStore."""

    def __init__(self, cluster: Cluster, scheduler: Scheduler, data_dir: Path) -> None:
        self.cluster = cluster
        self.scheduler = scheduler
        self.store = TrackStore(data_dir / "track.db")
        self.changed: set[str] = set()     # jobs with new records since the bridge last looked
        self.links: dict[str, tuple[str, int, float]] = {}   # download token → (artifact, version, expires)

    # ── artifact files, on request ───────────────────────────────────────
    def artifact_target(self, name: str, ref: str) -> tuple[Any, str, dict[str, Any]]:
        """Where an artifact version's files are: the node, the agent URL that packs them, and the version."""
        from .jobs import JobError
        art = self.store.artifact(name, ref)
        if art is None:
            raise KeyError(f"{name}:{ref}")
        job = self.scheduler.store.get(art["job_id"])
        st = self.cluster.nodes.get(job.node if job else "")
        if st is None:
            raise JobError(f"The node that made {name}:v{art['version']} isn't in the cluster any more.")
        if not st.online:
            raise JobError(f"{st.cfg.id} has {name}:v{art['version']}, and it is offline.")
        url = st.cfg.url.rstrip("/") + f"/v1/runs/{art['job_id']}/artifact"
        return st, f"{url}?{httpx.QueryParams({'dir': art['dir']})}", art

    def media_target(self, job_id: str, key: str, step: float, index: int) -> tuple[Any, str]:
        """Where one logged image is: its node and the agent URL that serves it."""
        from .jobs import JobError
        path = self.store.media_path(job_id, key, step, index)
        if path is None:
            raise KeyError(f"{job_id} {key}@{step}")
        job = self.scheduler.store.get(job_id)
        st = self.cluster.nodes.get(job.node if job else "")
        if st is None or not st.online:
            raise JobError(f"{job.node if job else 'Its node'} is offline.")
        return st, st.cfg.url.rstrip("/") + f"/v1/runs/{job_id}/media?" + str(httpx.QueryParams({"path": path}))

    def download_link(self, name: str, version: int) -> str:
        """A random token for GET /v1/download/{token}. Whoever holds it can download this version for
        LINK_TTL_S without the cluster token, so the bridge hands it only to the owner (/output_requests)."""
        now = time.time()
        self.links = {t: v for t, v in self.links.items() if v[2] > now}
        token = secrets.token_urlsafe(24)
        self.links[token] = (name, version, now + LINK_TTL_S)
        return token

    def resolve_link(self, token: str) -> tuple[str, int] | None:
        hit = self.links.get(token)
        return (hit[0], hit[1]) if hit and hit[2] > time.time() else None

    async def run(self) -> None:
        while True:
            try:
                await self.step()
            except Exception:
                log.exception("tracking step failed")
            await asyncio.sleep(PULL_EVERY_S)

    def _to_follow(self) -> list:
        now = time.time()
        jobs = self.scheduler.store.with_status("running")
        for j in self.scheduler.store.recent(100):
            if j.status in ("finished", "failed", "cancelled") and j.finished_at and now - j.finished_at < FOLLOW_ENDED_S:
                jobs.append(j)
        return [j for j in jobs if j.kind == "job" and j.node and j.started_at]

    async def step(self) -> None:
        await asyncio.gather(*(self.pull(j) for j in self._to_follow()))

    async def pull(self, job) -> None:
        offset, agent_offset, done = self.store.cursor(job.id)
        if done:
            return
        st = self.cluster.nodes.get(job.node or "")
        if st is None or not st.online:
            return
        for _ in range(20):                  # catch up on a backlog, 512 KB per file at a time
            url = st.cfg.url.rstrip("/") + f"/v1/runs/{job.id}/track"
            try:
                r = await self.cluster._client(st).get(url, params={"offset": offset, "agent_offset": agent_offset},
                                                       timeout=10)
            except httpx.HTTPError:
                return
            if r.status_code == 404:         # an agent from before tracking, or a run it no longer has
                self.store.ingest(job.id, TrackChunk(job="", agent="", next_offset=offset,
                                                     next_agent_offset=agent_offset, done=job.status != "running"))
                return
            if r.status_code != 200:
                return
            chunk = TrackChunk.model_validate(r.json())
            n = self.store.ingest(job.id, chunk)
            if n:
                self.changed.add(job.id)
            if chunk.done or (chunk.next_offset, chunk.next_agent_offset) == (offset, agent_offset):
                return
            offset, agent_offset = chunk.next_offset, chunk.next_agent_offset

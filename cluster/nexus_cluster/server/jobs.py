"""The job scheduler: accepts submissions, places queued jobs on agents, and follows them until they end."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import itertools
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

import httpx

from ..models import Job, JobSpec, LogChunk, Placement, RunRequest, RunStatus
from .placement import Reservation, place
from .store import JobStore

if TYPE_CHECKING:
    from .app import Cluster, NodeState

log = logging.getLogger("duet.server")
RETRY_AFTER_S = 15          # after a failed dispatch, before trying that job again
AFTER_GRACE_S = 3           # give an rpc-server a moment to listen before its llama-server connects
UPLOAD_TIMEOUT_S = 600
TICKET_TTL_S = 24 * 3600   # how long a ticket waits for an answer


class JobError(Exception):
    """A request the scheduler refuses; the message is shown to the user."""


class Scheduler:
    def __init__(self, cluster: Cluster, data_dir: Path) -> None:
        self.cluster = cluster
        self.projects = data_dir / "projects"
        self.projects.mkdir(parents=True, exist_ok=True)
        self.store = JobStore(data_dir / "jobs.db")
        self.retry_at: dict[str, float] = {}
        self.changed = asyncio.Event()     # set whenever a job changes, so loops can react quickly

    # ── projects ──────────────────────────────────────────────────────────
    def project_path(self, digest: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise JobError("project ids are sha256 hex digests")
        return self.projects / f"{digest}.tar.gz"

    def has_project(self, digest: str) -> bool:
        return self.project_path(digest).exists()

    def store_project(self, digest: str, body: BinaryIO) -> None:
        dest = self.project_path(digest)
        tmp = dest.with_suffix(".part")
        h = hashlib.sha256()
        with tmp.open("wb") as f:
            while chunk := body.read(1 << 20):
                h.update(chunk)
                f.write(chunk)
        if h.hexdigest() != digest:
            tmp.unlink(missing_ok=True)
            raise JobError("the uploaded snapshot does not match its sha256")
        tmp.replace(dest)

    # ── submission ────────────────────────────────────────────────────────
    def reservations(self) -> dict[str, Reservation]:
        out: dict[str, Reservation] = {}
        for job in self.store.with_status("running"):
            if job.node:
                ends = job.started_at + job.time_limit_hours * 3600 if job.started_at and job.time_limit_hours else None
                out.setdefault(job.node, Reservation()).add(job.name, gpu_of(job), job.cpus, ends, job.memory_gb)
        return out

    def preview(self, spec: JobSpec) -> Placement:
        return place(spec, self.cluster.node_infos(), self.reservations(), only=spec.node)

    def add(self, job: Job) -> Job:
        """Queue a job built elsewhere (inference serving)."""
        self.store.put(job)
        self.changed.set()
        return job

    def submit(self, spec: JobSpec) -> list[Job]:
        if not spec.command.strip():
            raise JobError("The command is empty.")
        if spec.project and not self.has_project(spec.project):
            raise JobError("Upload the project snapshot before submitting (PUT /v1/projects/{sha256}).")
        if spec.node and spec.node not in self.cluster.nodes:
            raise JobError(f"There is no node called {spec.node} in this cluster.")
        p = self.preview(spec)
        if p.start == "never":
            raise JobError(p.reason)
        now = time.time()
        base = dict(command=spec.command, project=spec.project, project_name=spec.project_name,
                    project_path=spec.project_path, cache=spec.cache,
                    accelerator=spec.accelerator, gpu_memory_gb=spec.gpu_memory_gb if spec.accelerator != "cpu" else 0,
                    memory_gb=spec.memory_gb, requested_by=spec.requested_by, project_files=spec.project_files, cpus=spec.cpus, time_limit_hours=spec.time_limit_hours, pull_outputs=spec.pull_outputs,
                    notify=spec.notify, reason=p.reason, pin_node=spec.node)
        params = [q for q in (spec.sweep.parameters if spec.sweep else []) if q.values]
        if spec.hold:
            if params:
                raise JobError("A ticket is one job, so a sweep can't be one.")
            job = Job(id=new_id(), name=spec.name, created_at=now, status="held", held_until=now + TICKET_TTL_S,
                      **{**base, "reason": "Waiting for your answer"})
            self.store.put(job)
            self.changed.set()
            return [job]
        if not params:
            return [self.store.put(Job(id=new_id(), name=spec.name, created_at=now, **base))]
        group = new_id("s")
        jobs = []
        for i, values in enumerate(itertools.product(*(q.values for q in params))):
            trial = {q.name: v for q, v in zip(params, values)}
            flags = " ".join(f"--{k.replace('_', '-')} {v}" for k, v in trial.items())
            label = " ".join(f"{k}={v}" for k, v in trial.items())
            jobs.append(self.store.put(Job(
                id=new_id(), name=f"{spec.name} · {label}", group=group, trial=trial,
                max_concurrent=max(1, spec.sweep.max_concurrent), created_at=now + i * 1e-6,
                **{**base, "command": f"{spec.command} {flags}"})))
        self.changed.set()
        return jobs

    async def stop(self, job_id: str) -> Job:
        job = self.store.get(job_id)
        if job is None:
            raise KeyError(job_id)
        if job.status in ("held", "queued"):
            job = self._end(job, "cancelled", "Cancelled before it started")
        elif job.status == "running" and job.node:
            st = self.cluster.nodes.get(job.node)
            if st is None or not st.online:
                raise JobError(f"{job.node} is offline, so the job cannot be stopped right now.")
            r = await self.cluster._client(st).post(self._url(st, f"/v1/runs/{job.id}/stop"), timeout=10)
            if r.status_code == 404:
                job = self._end(job, "cancelled", "Stopped by you")
            else:
                r.raise_for_status()
                job.reason = "Stopping…"
                self.store.put(job)
        return job

    # ── tickets ───────────────────────────────────────────────────────────
    def _held(self, job_id: str) -> Job:
        job = self.store.get(job_id)
        if job is None:
            raise KeyError(job_id)
        if job.status != "held":
            raise JobError(f"{job_id} isn't waiting for an answer: it's {job.status}.")
        return job

    def approve(self, job_id: str) -> Job:
        job = self.store.put(self._held(job_id).model_copy(update={"status": "queued", "reason": "Accepted"}))
        self.changed.set()
        return job

    def decline(self, job_id: str, reason: str = "") -> Job:
        return self._end(self._held(job_id), "cancelled", f"Declined: {reason}" if reason else "Declined")

    def _expire_tickets(self) -> None:
        now = time.time()
        for job in self.store.with_status("held"):
            if job.held_until and job.held_until < now:
                self._end(job, "cancelled", "Nobody accepted it within 24 hours")

    # ── the loop ──────────────────────────────────────────────────────────
    async def run(self) -> None:
        while True:
            try:
                await self.step()
            except Exception:   # never let one bad poll stop scheduling
                log.exception("scheduler step failed")
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.changed.wait(), timeout=1.0)
            self.changed.clear()

    async def step(self) -> None:
        await asyncio.gather(*(self._follow(j) for j in self.store.with_status("running")))
        await self._end_broken_serving()
        self._expire_tickets()
        await self._dispatch_queued()

    async def _end_broken_serving(self) -> None:
        """A serving group is one service: when one half ends (llama-server crashed, rpc-server stopped), stop the rest."""
        active = [j for j in self.store.with_status("queued", "running") if j.kind == "serve" and j.group]
        for group in {j.group for j in active}:
            ended = [j for j in self.store.recent(100) if j.group == group and j.status in ("failed", "cancelled", "finished")]
            if not ended:
                continue
            for j in (a for a in active if a.group == group):
                try:
                    await self.stop(j.id)
                except (JobError, httpx.HTTPError):
                    continue
                stopped = self.store.get(j.id)
                if stopped and stopped.status == "running":
                    self.store.put(stopped.model_copy(update={"reason": f"Stopping: {ended[0].name} ended ({ended[0].reason})"}))

    async def _follow(self, job: Job) -> None:
        st = self.cluster.nodes.get(job.node or "")
        if st is None or not st.online:
            return   # keep the job running; it is reconciled when the node is back
        try:
            r = await self.cluster._client(st).get(self._url(st, f"/v1/runs/{job.id}"))
        except httpx.HTTPError:
            return
        if r.status_code == 404:
            if job.started_at and time.time() - job.started_at > 30:
                self._end(job, "failed", f"duet-agent on {job.node} lost track of this job")
            return
        if r.status_code != 200:
            return
        s = RunStatus.model_validate(r.json())
        update = dict(progress=s.progress, progress_label=s.progress_label, metric_name=s.metric_name,
                      metric_values=s.metric_values, exit_code=s.exit_code)
        if s.state == "running":
            if any(getattr(job, k) != v for k, v in update.items()):
                self.store.put(job.model_copy(update=update))
        else:
            self._end(job.model_copy(update=update), s.state, s.reason or "", finished_at=s.finished_at)

    async def _dispatch_queued(self) -> None:
        queued = self.store.with_status("queued")
        if not queued:
            return
        reserved = self.reservations()
        running_by_group: dict[str, int] = {}
        for j in self.store.with_status("running"):
            if j.group and j.kind == "job":
                running_by_group[j.group] = running_by_group.get(j.group, 0) + 1
        nodes = self.cluster.node_infos()
        now = time.time()
        for job in queued:
            if self.retry_at.get(job.id, 0) > now:
                continue
            if job.after:
                dep = self.store.get(job.after)
                if dep is None or dep.status in ("finished", "failed", "cancelled"):
                    self._end(job, "cancelled", f"{dep.name if dep else 'The job it needs'} stopped before this could start")
                    continue
                listening = True
                if dep.status == "running" and (target := job.meta.get("wait_for")):
                    host, _, port = target.rpartition(":")
                    listening = await port_open(host, int(port))   # rpc-server initialises CUDA before it listens
                if dep.status != "running" or not listening or (dep.started_at or now) > now - AFTER_GRACE_S:
                    msg = f"Waiting for {dep.name} on {dep.node or dep.pin_node}"
                    if job.reason != msg:
                        self.store.put(job.model_copy(update={"reason": msg}))
                    continue
            # sweep trials take turns; a serving group's rpc-server and llama-server run together
            if job.group and job.kind == "job" and running_by_group.get(job.group, 0) >= job.max_concurrent:
                if job.reason != (msg := "Waiting for the previous trial to finish"):
                    self.store.put(job.model_copy(update={"reason": msg}))
                continue
            p = place(spec_of(job), nodes, reserved, now, only=job.pin_node)
            if p.start != "now" or not p.node_id:
                if p.reason != job.reason:
                    self.store.put(job.model_copy(update={"reason": p.reason}))
                continue
            if await self._dispatch(job, p.node_id):
                ends = now + job.time_limit_hours * 3600 if job.time_limit_hours else None
                reserved.setdefault(p.node_id, Reservation()).add(job.name, gpu_of(job), job.cpus, ends, job.memory_gb)
                if job.group and job.kind == "job":
                    running_by_group[job.group] = running_by_group.get(job.group, 0) + 1

    async def _dispatch(self, job: Job, node_id: str) -> bool:
        st = self.cluster.nodes[node_id]
        client = self.cluster._client(st)
        try:
            if job.project:
                r = await client.get(self._url(st, f"/v1/projects/{job.project}"))
                if r.status_code == 404:
                    body = await asyncio.to_thread(self.project_path(job.project).read_bytes)
                    r = await client.put(self._url(st, f"/v1/projects/{job.project}"), content=body,
                                         timeout=UPLOAD_TIMEOUT_S)
                r.raise_for_status()
            env = ({"NEXUS_DIFFUSE_SECRET": job.meta["secret"], "NEXUS_DIFFUSE_ALLOW": job.meta.get("allow", "")}
                   if job.tool == "nexus-diffuse" and job.meta.get("secret") else {})
            req = RunRequest(job_id=job.id, command=job.command, project=job.project, tool=job.tool, args=job.args, env=env,
                             cache=job.cache, cache_key=cache_key(job),
                             time_limit_s=job.time_limit_hours * 3600 if job.time_limit_hours else None)
            r = await client.post(self._url(st, "/v1/runs"), json=req.model_dump(), timeout=30)
            r.raise_for_status()
            s = RunStatus.model_validate(r.json())
        except (httpx.HTTPError, OSError, ValueError) as e:
            self.retry_at[job.id] = time.time() + RETRY_AFTER_S
            detail = e.response.text[:200] if isinstance(e, httpx.HTTPStatusError) else f"{type(e).__name__}: {e}"
            self.store.put(job.model_copy(update={"reason": f"Could not start on {node_id}: {detail}"}))
            log.warning("dispatch %s to %s failed: %s", job.id, node_id, detail)
            return False
        self.retry_at.pop(job.id, None)
        self.store.put(job.model_copy(update={"status": "running", "node": node_id, "started_at": s.started_at,
                                              "reason": f"Running on {node_id}"}))
        log.warning("%s started on %s", job.id, node_id)
        return True

    def _end(self, job: Job, status: str, reason: str, finished_at: float | None = None) -> Job:
        job = job.model_copy(update={"status": status, "reason": reason, "finished_at": finished_at or time.time()})
        self.store.put(job)
        self.changed.set()
        return job

    def _url(self, st: NodeState, path: str) -> str:
        return st.cfg.url.rstrip("/") + path

    # ── logs and outputs ──────────────────────────────────────────────────
    async def log_events(self, job_id: str) -> AsyncIterator[str]:
        """Server-sent events: one `data:` JSON string per log line, then `event: end`."""
        offset, idle = 0, 0
        while True:
            job = self.store.get(job_id)
            if job is None:
                return
            st = self.cluster.nodes.get(job.node or "")
            if job.status == "queued" or st is None:
                if job.status in ("cancelled", "failed") and st is None:
                    yield f"data: {json.dumps('# ' + job.reason)}\n\nevent: end\ndata: \"\"\n\n"
                    return
                yield ": waiting for the job to start\n\n"
                await asyncio.sleep(2)
                continue
            try:
                r = await self.cluster._client(st).get(self._url(st, f"/v1/runs/{job.id}/log"),
                                                       params={"offset": offset}, timeout=10)
                r.raise_for_status()
                chunk = LogChunk.model_validate(r.json())
            except httpx.HTTPError:
                yield ": node unreachable, retrying\n\n"
                await asyncio.sleep(3)
                continue
            for line in chunk.text.splitlines():
                yield f"data: {json.dumps(line)}\n\n"
            offset = chunk.next_offset
            if chunk.done:
                yield "event: end\ndata: \"\"\n\n"
                return
            if not chunk.text:
                idle += 1
                if idle % 30 == 0:
                    yield ": keep-alive\n\n"
                await asyncio.sleep(0.5)
            else:
                idle = 0

    def outputs_target(self, job_id: str) -> tuple[NodeState, str]:
        job = self.store.get(job_id)
        if job is None:
            raise KeyError(job_id)
        st = self.cluster.nodes.get(job.node or "")
        if st is None:
            raise JobError("This job never ran, so it has no outputs.")
        if not st.online:
            raise JobError(f"{job.node} is offline.")
        return st, self._url(st, f"/v1/runs/{job.id}/outputs")


async def port_open(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    return True


def new_id(prefix: str = "j") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def gpu_of(job: Job) -> float:
    return job.gpu_memory_gb if job.accelerator != "cpu" else 0.0


def cache_key(job: Job) -> str:
    """One cache per checkout: two folders that share a name never share build outputs."""
    name = re.sub(r"[^\w.-]", "_", job.project_name).lstrip(".-") or "project"
    return f"{name}-{hashlib.sha256(job.project_path.encode()).hexdigest()[:10]}"


def spec_of(job: Job) -> JobSpec:
    return JobSpec(name=job.name, command=job.command, project=job.project, accelerator=job.accelerator,
                   gpu_memory_gb=job.gpu_memory_gb, memory_gb=job.memory_gb, cpus=job.cpus,
                   time_limit_hours=job.time_limit_hours)


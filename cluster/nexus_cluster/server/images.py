"""Diffuse's image server as a Nexus serve (the Diffuse Design doc, N1): started and stopped from the Inference tab,
run by the GPU node's agent from its diffuse environment (deploy.sh diffuse), and reached only through the gateway
at /img/v1 (server/app.py), which adds a secret header the server checks. It holds GPU memory like any serve, so
it queues behind work that needs the card and an LLM serve can't take memory it holds.
"""
from __future__ import annotations

import secrets
import time
import uuid
from typing import TYPE_CHECKING, Any

import httpx

from ..models import Job
from .jobs import JobError

if TYPE_CHECKING:
    from .inference import Inference
    from .jobs import Scheduler

TOOL = "nexus-diffuse"
PORT = 7430
# What the server may use of the node's GPU, so an LLM serve beside it can't run it out of memory: Ideogram 4's nf4
# build sits at about 18 GB on forge (SDXL peaks near 14 GB decoding in fp32). The server evicts models itself when a
# graph needs more than it has. While images are served, an LLM on the node gets what's left, or queues.
SERVE_GPU_GB = 20.0
RECENT_FAILURE_S = 600


class Images:
    def __init__(self, scheduler: Scheduler, inference: Inference) -> None:
        self.scheduler, self.inference = scheduler, inference
        self.cluster = inference.cluster
        self._ready: tuple[str, float, bool] = ("", 0.0, False)   # (job id, when checked, answered)
        self.magic = None                         # server/magic_prompt.py, set by the app

    def jobs(self) -> list[Job]:
        return [j for j in self.scheduler.store.with_status("queued", "running") if j.tool == TOOL]

    def nodes(self) -> list[str]:
        """The nodes that can run it: deploy.sh diffuse has set them up."""
        return [i for i, nm in self.inference.node_models.items() if nm.tools.get(TOOL)]

    async def serve(self, node_id: str, gpu_memory_gb: float = SERVE_GPU_GB) -> Job:
        if self.jobs():
            raise JobError("Images are already being served. Stop them first.")
        st = self.cluster.nodes.get(node_id)
        if st is None or not st.online or st.info is None:
            raise JobError(f"{node_id} is not online.")
        await self.inference.refresh(force=True)
        if node_id not in self.nodes():
            raise JobError(f"{node_id} has no image server environment: run scripts/deploy.sh diffuse {node_id}.")
        if st.info.accelerator == "none":
            raise JobError(f"{node_id} has no GPU.")
        # Where the coordinator's requests come from, as the node sees them: its address on the route there, and
        # its Tailscale one. The server accepts no one else.
        from ..net import tailscale_ip
        from .inference import lan_ip
        allow = ",".join(a for a in {lan_ip([self.inference.reach_host(st)]), tailscale_ip() or ""} if a and a[0].isdigit())
        job = Job(id=f"j-{uuid.uuid4().hex[:8]}", name="serve images", kind="serve", tool=TOOL,
                  args=["--port", str(PORT), "--models", "{models}"], command=f"{TOOL} --port {PORT}", project=None,
                  project_name="", accelerator=st.info.accelerator, gpu_memory_gb=round(min(gpu_memory_gb, st.info.gpu_memory_gb), 1),
                  cpus=2, time_limit_hours=None, pull_outputs=False, notify=False, pin_node=node_id,
                  meta={"service": "images", "secret": secrets.token_urlsafe(24), "allow": allow}, created_at=time.time(),
                  reason="Queued for serving images")
        self.scheduler.add(job)
        return job

    async def stop(self) -> None:
        for j in self.jobs():
            await self.scheduler.stop(j.id)

    def target(self) -> tuple[str, str] | None:
        """(base URL, secret) of the running image server, for the gateway."""
        job = next((j for j in self.jobs() if j.status == "running"), None)
        st = self.cluster.nodes.get(job.pin_node or "") if job else None
        if job is None or st is None:
            return None
        return f"http://{self.inference.reach_host(st)}:{PORT}", job.meta.get("secret", "")

    async def state(self) -> dict[str, Any]:
        """For /inference/state.images: what's served, where it could be, and each node's image models."""
        jobs = self.jobs()
        serving: dict[str, Any] | None = None
        if jobs:
            j = jobs[0]
            if j.status == "queued":
                serving = {"status": "queued", "node": j.pin_node, "detail": j.reason, "job_ids": [j.id]}
            else:
                ready = await self._answers(j)
                serving = {"status": "ready" if ready else "loading", "node": j.pin_node, "job_ids": [j.id],
                           "detail": f"Serving images on {j.pin_node}" if ready else f"Starting the image server on {j.pin_node}…"}
        else:
            failed = next((j for j in self.scheduler.store.recent(40) if j.tool == TOOL and j.status == "failed"
                           and (j.finished_at or 0) > time.time() - RECENT_FAILURE_S), None)
            if failed:
                serving = {"status": "failed", "node": failed.pin_node, "detail": failed.reason or "The image server stopped.",
                           "job_ids": [failed.id]}
        return {"serving": serving, "nodes": self.nodes(), "port": PORT,
                "magic_prompt": self.magic.state() if self.magic else None,
                "models": {i: nm.images for i, nm in self.inference.node_models.items() if nm.images}}

    async def _answers(self, job: Job) -> bool:
        """Ready once the server answers on its port, checked at most every few seconds."""
        jid, when, ok = self._ready
        if jid == job.id and (ok or time.monotonic() - when < 3):
            return ok
        t = self.target()
        ok = False
        if t:
            st = self.cluster.nodes.get(job.pin_node or "")
            try:
                r = await self.cluster._client(st).get(f"{t[0]}/healthz", headers={"X-Nexus-Gateway": t[1]}, timeout=2)
                ok = r.status_code == 200
            except httpx.HTTPError:
                ok = False
        self._ready = (job.id, time.monotonic(), ok)
        return ok

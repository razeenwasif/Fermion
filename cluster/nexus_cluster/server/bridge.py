"""Zero-Firebase document serialization helpers for Fermion Direct Mode UI and tests.

The proprietary Firestore bridge (`FirestoreBridge`) lives in Fermion-Pro; Fermion Open Core
keeps only the pure-Python payload builders (`pod_doc`, `run_doc`, `digest`, `_clip`,
`INFERENCE_CONTEXTS`) shared by the Direct Mode UI (`server/ui.py`) and test suite.
"""
from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import urlparse

from ..agent.runner import redact_key
from .track import json_safe

if TYPE_CHECKING:
    from ..models import Job
    from .app import NodeState

INFERENCE_CONTEXTS: tuple[int, ...] = (4096, 8192, 16384, 32768, 65536, 131072)

_ACCEL_KIND = {
    "cuda": "cuda",
    "appleGPU": "mps",
    "none": "cpu",
}


def _clip(data: dict[str, Any] | None, limit: int = 200) -> dict[str, Any]:
    """Keep at most `limit` top-level keys from a dict, safely handling None or non-dicts."""
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in list(data.items())[:limit]}


def digest(obj: Any) -> str:
    """Stable SHA-256 digest used to suppress duplicate SSE / UI updates."""
    raw = json.dumps(json_safe(obj), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def pod_doc(st: NodeState, running: list[Job], now_ms: Any) -> dict[str, Any]:
    """Serialize one coordinator `NodeState` into the UI `/pods` document shape."""
    info = st.info or st.placeholder()
    m = st.metrics
    running_ids = [j.id for j in running if j.node == st.cfg.id]
    accel_kind = _ACCEL_KIND.get(info.accelerator, "cpu")
    status = "offline" if not st.online else ("busy" if running_ids else "online")

    utilisation = None
    system = None
    if st.online and m is not None:
        utilisation = {
            "gpu_util_pct": round((m.gpu_utilization or 0.0) * 100.0, 1),
            "vram_used_gb": round(m.gpu_memory_used_gb or 0.0, 2),
            "temperature_c": m.temperature_c,
            "power_w": m.power_w,
        }
        system = {
            "cpu_util_pct": round((m.cpu_utilization or 0.0) * 100.0, 1),
            "ram_used_gb": round(m.ram_used_gb, 2),
            "ram_total_gb": round(m.ram_total_gb, 2),
            "uptime_s": round(m.uptime_s, 1),
        }

    health = [c.model_dump() for c in st.health.checks] if st.health else []
    mem_gb = (
        round(m.gpu_memory_total_gb, 2)
        if (m is not None and m.gpu_memory_total_gb)
        else round(info.gpu_memory_gb, 2)
    )

    return {
        "pod_id": st.cfg.id,
        "display_name": st.cfg.name or info.name or st.cfg.id,
        "machine": st.cfg.machine or "",
        "managed_by": "nexus-coordinator",
        "status": status,
        "current_run_id": running_ids[0] if running_ids else None,
        "last_heartbeat": now_ms if st.online else 0,
        "agent_version": info.agent_version,
        "capabilities": [accel_kind],
        "accelerator": {
            "kind": accel_kind,
            "device_count": 1 if info.accelerator != "none" else 0,
            "sku": info.hardware,
            "memory_gb": mem_gb,
        },
        "utilisation": utilisation,
        "utilisation_history": list(st.history),
        "host": {
            "hostname": urlparse(st.cfg.url).hostname or st.cfg.id,
            "role": st.cfg.role,
            "tailscale_ip": info.tailscale_ip,
        },
        "accent": st.cfg.accent or info.accent or "neutral",
        "role": st.cfg.role,
        "hardware": info.hardware,
        "os": info.os,
        "cpu_threads": info.cpu_threads,
        "ram_gb": info.ram_gb,
        "cpu_first": bool(st.cfg.cpu_first or info.cpu_first),
        "portable": bool(info.portable),
        "gpu_memory_gb": info.gpu_memory_gb,
        "running_job_ids": running_ids,
        "health": health,
        "system": system,
    }


def run_doc(
    job: Job,
    ts: Callable[[float], Any],
    track: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Serialize one coordinator `Job` into the UI `/runs` document shape."""
    status = "completed" if job.status == "finished" else job.status
    tracked = None
    config: dict[str, Any] = {}
    summary: dict[str, Any] = {}
    if track is not None:
        meta = track.get("meta") or {}
        tracked = {
            "project": meta.get("project"),
            "name": meta.get("name"),
            "group": meta.get("group"),
            "tags": list(meta.get("tags") or []),
            "notes": meta.get("notes"),
            "metric_names": list(track.get("metric_names") or []),
            "artifacts": len(meta.get("artifacts") or []),
            "alerts": len(meta.get("alerts") or []),
        }
        config = _clip(meta.get("config"), 200)
        summary = _clip(track.get("summary"), 200)

    return {
        "run_id": job.id,
        "pod_id": job.node or "queue",
        "managed_by": "nexus-coordinator",
        "request_id": None,
        "sweep_id": job.group,
        "created_by_uid": None,
        "spec": {"name": job.name, "phase": job.kind},
        "status": status,
        "queued_at": ts(job.created_at),
        "started_at": ts(job.started_at) if job.started_at is not None else ts(job.created_at),
        "finished_at": ts(job.finished_at) if job.finished_at is not None else None,
        "exit_code": job.exit_code,
        "cancel_requested": False,
        "command": redact_key(job.command) if job.command else None,
        "kind": job.kind,
        "reason": job.reason,
        "progress": job.progress,
        "progress_label": job.progress_label,
        "metric": {"name": job.metric_name, "values": list(job.metric_values)} if job.metric_name else None,
        "accelerator": job.accelerator,
        "gpu_memory_gb": job.gpu_memory_gb,
        "memory_gb": job.memory_gb,
        "requested_by": job.requested_by,
        "project_files": job.project_files,
        "pin_node": job.pin_node,
        "cpus": job.cpus,
        "time_limit_hours": job.time_limit_hours,
        "project_name": job.project_name,
        "trial": job.trial,
        "tracked": tracked,
        "config": config,
        "summary": summary,
    }


class FirestoreBridge:
    """Stub in Fermion Open Core; full Firestore bridge ships with Fermion-Pro."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError(
            "FirestoreBridge is not bundled in Fermion Open Core. "
            "Run Direct Mode without --firebase-credentials, or install Fermion-Pro."
        )

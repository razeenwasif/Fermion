"""Wire models shared by duet-agent and duet-server (RESEARCH_PLAN.md §3)."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, field_validator

Accent = Literal["copper", "lavender", "sky", "teal", "rose", "gold", "coral", "pine", "orchid", "sand", "steel", "ruby",
                 "neutral"]   # = accents.ACCENTS + NEUTRAL
Role = Literal["head", "worker"]
AcceleratorKind = Literal["cuda", "appleGPU", "none"]
CheckStatus = Literal["pass", "warn", "fail"]


def clean_cache_paths(paths: list[str]) -> list[str]:
    """Folders a job keeps between runs. An agent moves them around, so each must stay inside the project."""
    cleaned = []
    for raw in paths:
        parts = [p for p in raw.split("/") if p not in ("", ".")]
        if not parts or raw.startswith("/") or "\\" in raw or ":" in raw or ".." in parts or parts[0] == ".duet-complete":
            raise ValueError(f"cache folder {raw!r} isn't inside the project: give a relative path, like node_modules")
        cleaned.append("/".join(parts))
    return list(dict.fromkeys(cleaned))


class NodeInfo(BaseModel):
    id: str
    name: str
    role: Role
    accent: Accent
    accelerator: AcceleratorKind
    hardware: str
    gpu_memory_gb: float          # what the scheduler may hand out (Apple: the GPU wired limit)
    ram_gb: float
    cpu_threads: int
    os: str
    agent_version: str
    online: bool = True
    tailscale_ip: str | None = None     # its Tailscale address, when Tailscale is connected there
    portable: bool = False              # a laptop (it has a battery): sleeping and leaving are normal for it
    cpu_first: bool = False             # CPU jobs try this node first (cluster.toml; the coordinator sets it)


class NodeMetrics(BaseModel):
    gpu_utilization: float | None      # 0..1
    gpu_memory_used_gb: float | None
    gpu_memory_total_gb: float | None  # physical: VRAM, or unified memory on Apple
    cpu_utilization: float             # 0..1
    ram_used_gb: float
    ram_total_gb: float
    temperature_c: float | None        # GPU temperature where the OS exposes it without root
    power_w: float | None
    uptime_s: float


class HealthCheck(BaseModel):
    id: str
    title: str
    detail: str
    status: CheckStatus = "pass"
    detail_is_code: bool = False
    fix: str | None = None


class NodeHealth(BaseModel):
    node_id: str
    checks: list[HealthCheck]


class ClusterSnapshot(BaseModel):
    nodes: list[NodeInfo]
    metrics: dict[str, NodeMetrics]
    utilization_history: dict[str, list[float]]   # per-minute mean GPU utilisation, oldest first, ≤ 60 points
    interconnect: str
    server_host: str


# ── jobs ────────────────────────────────────────────────────────────────────
JobAccelerator = Literal["any", "cuda", "appleGPU", "cpu"]
JobState = Literal["held", "queued", "running", "finished", "failed", "cancelled"]   # held: a ticket, waiting for an answer
RunState = Literal["running", "finished", "failed", "cancelled"]


class SweepParameter(BaseModel):
    name: str
    values: list[str]


class Sweep(BaseModel):
    parameters: list[SweepParameter]
    max_concurrent: int = 1


class JobSpec(BaseModel):
    """What the app submits. `project` is the sha256 of a snapshot uploaded with PUT /v1/projects/{hash}."""
    name: str
    command: str
    project: str | None = None
    project_name: str = ""
    project_path: str = ""              # where the project lives on the Mac that submitted it
    accelerator: JobAccelerator = "any"
    gpu_memory_gb: float = 0
    memory_gb: float = 0                # RAM it needs; 0 says nothing, and nothing is reserved
    cpus: int = 1
    time_limit_hours: float | None = None
    sweep: Sweep | None = None
    pull_outputs: bool = False
    notify: bool = False
    node: str | None = None             # run only here (e.g. light jobs on a laptop); None lets placement choose
    hold: bool = False                  # a ticket: wait for an answer before queueing (the request-only token forces it)
    requested_by: str = ""              # who is asking, for the ticket
    project_files: int = 0              # how many files the snapshot holds, for the ticket
    cache: list[str] = []               # folders to keep for this project's next job on the node

    _clean_cache = field_validator("cache")(clean_cache_paths)


class Placement(BaseModel):
    node_id: str | None
    title: str
    start: Literal["now", "queued", "never"]
    reason: str
    wait_s: float | None = None        # known only when the blocking job has a time limit


class Job(BaseModel):
    id: str
    name: str
    command: str
    project: str | None
    project_name: str
    project_path: str = ""
    accelerator: JobAccelerator
    gpu_memory_gb: float
    memory_gb: float = 0
    cpus: int
    time_limit_hours: float | None
    pull_outputs: bool
    notify: bool
    kind: Literal["job", "serve"] = "job"
    tool: str | None = None             # run this llama.cpp binary with `args` instead of a shell command
    args: list[str] = []
    pin_node: str | None = None         # serving jobs must run where the model or the head is
    after: str | None = None            # start only once this job is running (rpc-server before llama-server)
    meta: dict[str, str] = {}           # serving: model, plan, context
    group: str | None = None            # sweep id shared by its trials
    max_concurrent: int = 1
    trial: dict[str, str] | None = None
    requested_by: str = ""
    project_files: int = 0
    cache: list[str] = []
    held_until: float | None = None     # a ticket expires then; set on every job that was one
    status: JobState = "queued"
    node: str | None = None
    reason: str = ""
    created_at: float
    started_at: float | None = None
    finished_at: float | None = None
    exit_code: int | None = None
    progress: float | None = None
    progress_label: str | None = None
    metric_name: str | None = None
    metric_values: list[float] = []


class RunRequest(BaseModel):
    """duet-server → duet-agent: start this job here."""
    job_id: str
    command: str = ""
    project: str | None = None
    time_limit_s: float | None = None
    tool: str | None = None             # llama-server | rpc-server | nexus-diffuse, run with `args` ({models} = the model folder)
    args: list[str] = []
    env: dict[str, str] = {}            # the tool's own environment (a secret it shouldn't take as an argument); never logged
    cache: list[str] = []               # folders kept between this project's jobs on this node
    cache_key: str = ""                 # which project's cache: a folder name, so never a path

    _clean_cache = field_validator("cache")(clean_cache_paths)

    @field_validator("cache_key")
    @classmethod
    def _one_folder(cls, key: str) -> str:
        if key and not re.fullmatch(r"\w[\w.-]*", key):
            raise ValueError(f"bad cache key {key!r}")
        return key


class RunStatus(BaseModel):
    job_id: str
    state: RunState
    exit_code: int | None = None
    started_at: float
    finished_at: float | None = None
    reason: str = ""
    progress: float | None = None
    progress_label: str | None = None
    metric_name: str | None = None
    metric_values: list[float] = []


class LogChunk(BaseModel):
    text: str
    next_offset: int
    done: bool              # the run has ended and nothing is left to read


class TrackChunk(BaseModel):
    """New tracking records of a run: JSON lines from the job (nexus_track) and from the agent
    (DUET_METRIC points, system samples), each read from its own offset."""
    job: str
    agent: str
    next_offset: int
    next_agent_offset: int
    done: bool              # the run has ended and both files are read to the end


# ── inference ───────────────────────────────────────────────────────────
class AttentionGroup(BaseModel):
    """Layers that cache keys and values the same way (from the GGUF header)."""
    layers: int
    kv_heads: int
    key_length: int
    value_length: int
    window: int | None = None           # sliding-window layers keep at most this many tokens


class LocalModel(BaseModel):
    """A GGUF model file on one node, described from its header."""
    id: str
    file: str
    name: str
    architecture: str
    quantization: str
    size_gb: float
    layers: int
    context_length: int
    embedding_length: int
    kv_heads: int
    key_length: int
    value_length: int
    attention: list[AttentionGroup] = []    # how each kind of layer caches context; empty: every layer, full context
    state_gb: float = 0.0                   # fixed per-sequence state of recurrent (linear-attention) layers
    active_gb: float = 0.0                  # weights read per token: a mixture of experts reads only its routed experts; 0 unknown


class ModelDownload(BaseModel):
    file: str
    url: str
    state: Literal["downloading", "done", "failed"]
    done_gb: float = 0
    total_gb: float | None = None
    error: str = ""
    started_at: float
    finished_at: float | None = None


class NodeModels(BaseModel):
    """GET /v1/models on an agent."""
    models: list[LocalModel]
    downloads: list[ModelDownload]
    tools: dict[str, str | None]        # llama-server / rpc-server / nexus-diffuse → path, or None when not installed
    images: dict[str, list[dict]] = {}  # Diffuse's image models: checkpoints, loras, vaes, upscalers (diffuse/library.py)


class CatalogModel(LocalModel):
    nodes: list[str]                    # where the file is


class MemoryUse(BaseModel):
    node_id: str
    weights_gb: float
    kv_cache_gb: float
    capacity_gb: float


class LayerSpan(BaseModel):
    node_id: str
    first: int
    last: int


class InferencePlan(BaseModel):
    id: str                             # single:<node> | split:<head>+<worker>
    kind: Literal["single", "split"]
    title: str
    quantization: str
    weights_gb: float
    rationale: str
    fits: bool
    recommended: bool = False
    tokens_per_second: float            # provisional until VERDICT.md's latency model
    time_to_first_token_s: float
    layers: list[LayerSpan]
    memory: list[MemoryUse]
    missing_tools: list[str] = []       # e.g. "rpc-server on quartz"


class ServingState(BaseModel):
    status: Literal["queued", "loading", "ready", "failed"]
    model: str
    plan_id: str
    endpoint: str
    endpoint_tailscale: str = ""        # the same over Tailscale, for away from home (when the node has it)
    api_key: str = ""                   # this serve's own key for the endpoint (not the cluster token)
    detail: str
    job_ids: list[str]
    context: int


class ServeRequest(BaseModel):
    model: str
    plan: str
    context: int = 8192


class DownloadRequest(BaseModel):
    node: str
    url: str
    into: str | None = None             # an image model folder (checkpoints, loras, vaes, upscalers)


class InferenceSnapshot(BaseModel):
    models: list[CatalogModel]
    model: CatalogModel | None
    context: int
    plans: list[InferencePlan]
    serving: ServingState | None
    downloads: dict[str, list[ModelDownload]]
    tools: dict[str, dict[str, str | None]]

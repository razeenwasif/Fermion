"""Runs jobs on this node: project snapshots, uv environments, logs, stop, time limits and outputs.

Layout under ~/.duet/work:
  projects/<sha256>/      an extracted project snapshot, shared by every job that uses it
  caches/<key>/kept/      a project's --cache folders, between its jobs; snapshot says which code built them
  caches/<key>/stranded.json   folders a leftover process kept from moving: {folder: the snapshot they're still in}
  runs/<job>/log.txt      combined stdout and stderr
  runs/<job>/outputs/     $DUET_OUTPUT_DIR: what "copy outputs back" pulls to the Mac
  runs/<job>/status.json  written when the run ends, so results survive an agent restart
  runs/<job>/track.jsonl        what the job logs with fermion_track ($FERMION_TRACK_FILE / $NEXUS_TRACK_FILE)
  runs/<job>/track-agent.jsonl  what the agent adds: DUET_METRIC points and system samples
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import signal
import subprocess
import tarfile
import tempfile
import threading
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Callable

from ..models import LogChunk, NodeMetrics, RunRequest, RunStatus, TrackChunk
from .models import tool_argv

WINDOWS = os.name == "nt"
STOP_GRACE_S = 10
LOG_CHUNK = 256 * 1024
METRIC_POINTS = 500
TRACK_CHUNK = 512 * 1024
SYSTEM_EVERY_S = 10
CACHE_UNUSED_S = 30 * 86400
REDATE_GAP_S = 2.1
# fermion_track (and nexus_track compat alias), the jobs' tracking client: on every job's PYTHONPATH (stdlib only).
CLIENT_DIR = Path(__file__).resolve().parents[2] / "client"

# Lines a job prints to report progress and a metric:
#   DUET_PROGRESS 0.42 | 42% | 7/12
#   DUET_METRIC loss=0.731
PROGRESS = re.compile(r"^DUET_PROGRESS[\s:=]+(?:(?P<num>\d+)\s*/\s*(?P<den>\d+)|(?P<pct>[\d.]+)\s*%|(?P<frac>[\d.]+))\s*$")
METRIC = re.compile(r"^DUET_METRIC[\s:]+(?P<name>[\w./-]+)\s*=\s*(?P<value>[-+\d.eE]+)\s*$")


def find_uv() -> str | None:
    """uv's real path. launchd and WMI start the agent with a bare PATH, and WinGet's uv is a symlink."""
    home = Path.home()
    candidates = [shutil.which("uv"), home / ".local/bin/uv", home / ".cargo/bin/uv",
                  "/opt/homebrew/bin/uv", "/usr/local/bin/uv"]
    if WINDOWS:
        candidates += [home / ".local/bin/uv.exe",
                       Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/WinGet/Links/uv.exe"]
    for c in candidates:
        if c and Path(c).exists():
            return str(Path(c).resolve())
    return None



def redact_key(command: str) -> str:
    """Hide an endpoint's --api-key in anything shown or stored."""
    import re
    return re.sub(r"(--api-key\s+)\S+", r"\1•••", command)


def _read_lines(path: Path, offset: int) -> tuple[str, int, bool]:
    """Whole lines of `path` from `offset` (at most TRACK_CHUNK bytes): text, next offset, at the end."""
    if not path.exists():
        return "", 0, True
    size = path.stat().st_size
    offset = max(0, min(offset, size))
    with path.open("rb") as f:
        f.seek(offset)
        data = f.read(TRACK_CHUNK)
    cut = data.rfind(b"\n") + 1
    data = data[:cut]
    end = offset + len(data)
    return data.decode("utf-8", errors="replace"), end, end >= size


def _write_pid(run: "Run") -> None:
    """Record the job's process (id and start time), so a restarted agent can stop what this one leaves running."""
    try:
        import psutil
        p = psutil.Process(run.proc.pid)
        (run.dir / "pid").write_text(f"{p.pid} {p.create_time()}")
    except Exception:                                # best effort: psutil missing or the process already gone
        pass


def _redate(folder: Path, skip: list[str]) -> None:
    """Give a project's files today's date, leaving its restored cache folders alone."""
    now = time.time()
    for root, dirs, files in os.walk(folder):
        rel = Path(root).relative_to(folder)
        dirs[:] = [d for d in dirs if (rel / d).as_posix() not in skip]
        for name in files:
            if (rel / name).as_posix() not in skip:
                with contextlib.suppress(OSError):
                    os.utime(Path(root) / name, (now, now))


def _stop_leftover(run_dir: Path) -> int:
    """Stop a job's process tree that outlived the agent that started it. Only the exact process recorded at start
    (same id, same start time) is touched, never one that later reused the id. Returns how many were stopped."""
    try:
        import psutil
        pid, started = (run_dir / "pid").read_text().split()
        p = psutil.Process(int(pid))
        if abs(p.create_time() - float(started)) > 1:
            return 0
        procs = [*p.children(recursive=True), p]
    except Exception:                                # no record, already gone, or not ours
        return 0
    for q in procs:
        with contextlib.suppress(Exception):
            q.terminate()
    _, alive = psutil.wait_procs(procs, timeout=STOP_GRACE_S)
    for q in alive:
        with contextlib.suppress(Exception):
            q.kill()
    return len(procs)

@dataclass
class Run:
    job_id: str
    dir: Path
    command: str
    started_at: float
    time_limit_s: float | None = None
    proc: subprocess.Popen | None = None
    state: str = "running"
    exit_code: int | None = None
    finished_at: float | None = None
    reason: str = ""
    stopping: bool = False
    timed_out: bool = False
    progress: float | None = None
    progress_label: str | None = None
    metric_name: str | None = None
    metric_values: list[float] = field(default_factory=list)
    scanned: int = 0                   # log bytes already scanned for DUET_ lines
    metric_steps: dict[str, int] = field(default_factory=dict)   # next step of each DUET_METRIC series
    tracked: bool = True               # sample system metrics (not for llama.cpp servers)
    cwd: Path | None = None
    project: str = ""
    cache: list[str] = field(default_factory=list)
    cache_dir: Path | None = None

    @property
    def log(self) -> Path:
        return self.dir / "log.txt"

    @property
    def track(self) -> Path:
        return self.dir / "track.jsonl"

    @property
    def agent_track(self) -> Path:
        return self.dir / "track-agent.jsonl"

    def status(self) -> RunStatus:
        return RunStatus(job_id=self.job_id, state=self.state, exit_code=self.exit_code, started_at=self.started_at,
                         finished_at=self.finished_at, reason=self.reason, progress=self.progress,
                         progress_label=self.progress_label, metric_name=self.metric_name,
                         metric_values=self.metric_values[-METRIC_POINTS:])


class ToolMissing(FileNotFoundError):
    pass


class Runner:
    def __init__(self, root: Path | None = None, models: Path | None = None, token: str | None = None,
                 sample: Callable[[], NodeMetrics] | None = None) -> None:
        self.root = (root or Path.home() / ".duet" / "work").expanduser()
        self.models = (models or Path.home() / ".duet" / "models").expanduser()
        self.token = token
        self.projects = self.root / "projects"
        self.runs_dir = self.root / "runs"
        self.caches = self.root / "caches"
        self.projects.mkdir(parents=True, exist_ok=True)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.uv = find_uv()
        self.sample = sample                 # node telemetry, for each job's system metrics
        self.lock = threading.Lock()
        self.track_lock = threading.Lock()
        self.runs: dict[str, Run] = {}
        self._recover()

    # ── projects ──────────────────────────────────────────────────────────
    def project_dir(self, digest: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("project ids are sha256 hex digests")
        return self.projects / digest

    def has_project(self, digest: str) -> bool:
        return (self.project_dir(digest) / ".duet-complete").exists()

    def store_project(self, digest: str, body: BinaryIO) -> None:
        """Save a .tar.gz snapshot, check it matches its digest, and unpack it."""
        dest = self.project_dir(digest)
        if self.has_project(digest):
            return
        with tempfile.TemporaryDirectory(dir=self.projects) as tmp:
            archive = Path(tmp) / "snapshot.tar.gz"
            h = hashlib.sha256()
            with archive.open("wb") as f:
                while chunk := body.read(1 << 20):
                    h.update(chunk)
                    f.write(chunk)
            if h.hexdigest() != digest:
                raise ValueError("snapshot does not match its sha256")
            unpacked = Path(tmp) / "tree"
            with tarfile.open(archive) as tar:
                tar.extractall(unpacked, filter="data")   # refuses absolute paths, .. and device files
            (unpacked / ".duet-complete").touch()
            shutil.rmtree(dest, ignore_errors=True)
            unpacked.rename(dest)

    # ── runs ──────────────────────────────────────────────────────────────
    def start(self, req: RunRequest) -> RunStatus:
        with self.lock:
            existing = self.runs.get(req.job_id)
            if existing:
                return existing.status()   # duet-server retried a dispatch that already went through
            if req.project and not self.has_project(req.project):
                raise FileNotFoundError(f"project {req.project[:12]} is not on this node")
            run_dir = self.runs_dir / req.job_id
            (run_dir / "outputs").mkdir(parents=True, exist_ok=True)
            cwd = self.project_dir(req.project) if req.project else run_dir
            run = Run(job_id=req.job_id, dir=run_dir, command=req.command, started_at=time.time(),
                      time_limit_s=req.time_limit_s, tracked=not req.tool)
            env = self._env(run)
            if req.tool:
                binary = tool_argv(req.tool)
                if binary is None:
                    how_to = "diffuse" if req.tool == "nexus-diffuse" else "llama"
                    raise ToolMissing(f"{req.tool} is not installed on this node (scripts/deploy.sh {how_to} <host>)")
                env.update(req.env)
                argv = [*binary, *(a.replace("{models}", str(self.models)) for a in req.args)]
                shown, how = redact_key(" ".join([req.tool, *req.args])), " ".join(binary)
                if req.tool == "llama-server" and self.token and "--api-key" not in req.args:
                    env["LLAMA_API_KEY"] = self.token   # no key of its own: the endpoint takes the cluster token
            else:
                argv, how = self._argv(req.command, cwd)
                shown = req.command
                if req.project and req.cache and req.cache_key:
                    run.cwd, run.project, run.cache = cwd, req.project, req.cache
                    run.cache_dir = self.caches / req.cache_key
            with run.log.open("ab") as log:
                log.write(f"$ {shown}\n# {how} · in {cwd}\n".encode())
                if run.cache:
                    log.write(f"# cache: {self._restore_cache(run)}\n".encode())
                log.flush()
                run.proc = subprocess.Popen(
                    argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                    start_new_session=not WINDOWS,
                    creationflags=(subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW) if WINDOWS else 0)
            _write_pid(run)
            self.runs[req.job_id] = run
        threading.Thread(target=self._watch, args=(run,), daemon=True, name=f"run-{req.job_id}").start()
        return run.status()

    def _argv(self, command: str, cwd: Path) -> tuple[list[str] | str, str]:
        """Run inside the project's uv environment when it has one, else in a plain shell."""
        uv_args: list[str] = []
        how = "shell"
        if self.uv and (cwd / "pyproject.toml").exists():
            uv_args, how = ["run"], "uv run (project environment)"
        elif self.uv and (cwd / "requirements.txt").exists():
            uv_args, how = ["run", "--no-project", "--with-requirements", "requirements.txt"], "uv run --with-requirements"
        if WINDOWS:
            # A string, not a list: list2cmdline's \" escaping is not what cmd.exe expects.
            shell = f'cmd.exe /d /s /c "{command}"'
            return (f'"{self.uv}" {" ".join(uv_args)} -- {shell}' if uv_args else shell), how
        shell = ["/bin/sh", "-c", command]
        return ([self.uv, *uv_args, "--", *shell] if uv_args else shell), how

    def _env(self, run: Run) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH")}
        extra = [str(Path(self.uv).parent)] if self.uv else []
        if not WINDOWS:
            extra += [str(Path.home() / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin"]
        env["PATH"] = os.pathsep.join([*extra, env.get("PATH", "")])
        env.update(DUET_JOB_ID=run.job_id, DUET_OUTPUT_DIR=str(run.dir / "outputs"),
                   FERMION_TRACK_FILE=str(run.track),
                   NEXUS_TRACK_FILE=str(run.track),
                   PYTHONUNBUFFERED="1", PYTHONUTF8="1", UV_NO_PROGRESS="1")
        if CLIENT_DIR.is_dir():
            env["PYTHONPATH"] = str(CLIENT_DIR)
        return env

    def _watch(self, run: Run) -> None:
        assert run.proc is not None
        deadline = run.started_at + run.time_limit_s if run.time_limit_s else None
        sampled = 0.0
        while True:
            if run.tracked and time.monotonic() - sampled >= SYSTEM_EVERY_S:
                sampled = time.monotonic()
                self._sample_system(run)
            try:
                code = run.proc.wait(timeout=1)
                break
            except subprocess.TimeoutExpired:
                if deadline and time.time() > deadline and not run.stopping:
                    run.timed_out = True
                    self._terminate(run)
        if run.cache:
            self._keep_cache(run)
        with self.lock:
            run.exit_code, run.finished_at = code, time.time()
            if run.timed_out:
                hours = run.time_limit_s / 3600
                run.state, run.reason = "failed", f"Stopped at its {hours:g} h time limit"
            elif run.stopping:
                run.state, run.reason = "cancelled", "Stopped by you"
            elif code == 0:
                run.state = "finished"
            else:
                run.state, run.reason = "failed", f"Exited with code {code}"
            with run.log.open("ab") as log:
                log.write(f"\n# {run.reason or 'finished'} (exit code {code})\n".encode())
            self._scan(run)
            (run.dir / "status.json").write_text(run.status().model_dump_json())
        if run.cache:
            self._tidy_caches()

    # ── caches ────────────────────────────────────────────────────────────
    def _restore_cache(self, run: Run) -> str:
        """Move this project's kept folders into the job's copy. Moving is instant, and two builds at once can't share one."""
        kept = run.cache_dir / "kept"
        stranded = self._stranded(run)
        restored = []
        for rel in run.cache:
            target = run.cwd / rel
            source = kept / rel
            if not os.path.lexists(source) and rel in stranded:
                source = self.project_dir(stranded[rel]) / rel
            if os.path.lexists(source) and not os.path.lexists(target):
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    source.rename(target)
                    restored.append(rel)
                except OSError:   # still held open: this job builds it from nothing, and a later one can try again
                    pass
        if not restored:
            return f"nothing kept yet for {', '.join(run.cache)}"
        built_from = run.cache_dir / "snapshot"
        changed = not built_from.exists() or built_from.read_text() != run.project
        if changed:   # snapshots unpack dated 1970, so make or cargo would call the old outputs up to date and skip the new code
            # And macOS make compares whole seconds: the code must be clearly newer than the outputs, saved when the cache was last touched.
            time.sleep(max(0.0, run.cache_dir.stat().st_mtime + REDATE_GAP_S - time.time()))
            _redate(run.cwd, run.cache)
        return f"restored {', '.join(restored)}" + (", and re-dated the project's files because its code changed" if changed else "")

    def _keep_cache(self, run: Run) -> None:
        """Move the job's folders back, whether it passed or not: a failed build's work is still worth keeping."""
        with self.lock:   # jobs of one snapshot share its folder: the last to finish takes what they were using
            in_use = {rel for other in self.runs.values() if other is not run and other.state == "running"
                      and other.cwd == run.cwd for rel in other.cache}
            built_from = run.cache_dir / "snapshot"
            stranded = self._stranded(run)
            kept, failed = [], []
            for rel in run.cache:
                target, dest = run.cwd / rel, run.cache_dir / "kept" / rel
                if rel in in_use or not os.path.lexists(target):
                    continue
                built_from.unlink(missing_ok=True)   # no record says old outputs match new code if this stops halfway
                old = None
                try:
                    if os.path.lexists(dest):
                        old = Path(tempfile.mkdtemp(prefix="trash-", dir=run.cache_dir)) / "old"
                        dest.rename(old)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    target.rename(dest)
                    kept.append(rel)
                    stranded.pop(rel, None)
                except OSError as e:   # Windows won't move a folder a leftover process still has open
                    failed.append(f"{rel} ({e})")
                    stranded[rel] = run.project
                    if old and os.path.lexists(old):   # the last good cache is still worth having
                        with contextlib.suppress(OSError):
                            old.rename(dest)
            # With no record, the next job re-dates its files: always safe. Only a clean result can claim to match some code.
            if kept and not failed:
                built_from.write_text(run.project)
            if kept or failed:
                run.cache_dir.mkdir(parents=True, exist_ok=True)
                (run.cache_dir / "stranded.json").write_text(json.dumps(stranded))
                os.utime(run.cache_dir)
        with run.log.open("ab") as log:
            if kept:
                log.write(f"# cache: kept {', '.join(kept)}\n".encode())
            if failed:
                log.write(f"# cache: couldn't keep {', '.join(failed)}\n".encode())

    @staticmethod
    def _stranded(run: Run) -> dict[str, str]:
        with contextlib.suppress(OSError, ValueError):
            return json.loads((run.cache_dir / "stranded.json").read_text())
        return {}

    def _tidy_caches(self) -> None:
        """Delete what the moves set aside, and caches no job has used for a month. Slow on big folders, so outside the lock."""
        now = time.time()
        with self.lock:
            active = {r.cache_dir for r in self.runs.values() if r.state == "running"}
        for cache in self.caches.iterdir() if self.caches.is_dir() else ():
            if cache in active:
                continue
            with contextlib.suppress(OSError):   # another finished job may be tidying the same folder
                if now - cache.stat().st_mtime > CACHE_UNUSED_S:
                    shutil.rmtree(cache, ignore_errors=True)
                    continue
                for trash in cache.glob("trash-*"):
                    shutil.rmtree(trash, ignore_errors=True)

    def _terminate(self, run: Run) -> None:
        proc = run.proc
        if proc is None or proc.poll() is not None:
            return
        run.stopping = True
        if WINDOWS:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            return

        def kill_later() -> None:
            time.sleep(STOP_GRACE_S)
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        threading.Thread(target=kill_later, daemon=True).start()

    def stop(self, job_id: str) -> RunStatus:
        run = self._get(job_id)
        if run.state == "running":
            self._terminate(run)
        return run.status()

    def status(self, job_id: str) -> RunStatus:
        run = self._get(job_id)
        with self.lock:
            self._scan(run)
            return run.status()

    def all(self) -> list[RunStatus]:
        with self.lock:
            return [r.status() for r in self.runs.values()]

    def read_log(self, job_id: str, offset: int) -> LogChunk:
        run = self._get(job_id)
        ended = run.state != "running"
        size = run.log.stat().st_size if run.log.exists() else 0
        offset = max(0, min(offset, size))
        with run.log.open("rb") as f:
            f.seek(offset)
            data = f.read(LOG_CHUNK)
        end = offset + len(data)
        if end < size or not ended:
            cut = data.rfind(b"\n") + 1      # hand out whole lines only while more may follow
            if cut:
                data, end = data[:cut], offset + cut
            elif len(data) < LOG_CHUNK:
                data, end = b"", offset
        return LogChunk(text=data.decode("utf-8", errors="replace"), next_offset=end, done=ended and end >= size)

    def read_track(self, job_id: str, offset: int, agent_offset: int) -> TrackChunk:
        """Tracking records written since the given offsets, whole lines only."""
        run = self._get(job_id)
        ended = run.state != "running"
        if ended:
            with self.lock:
                self._scan(run)                  # the last DUET_METRIC lines
        job, next_job, job_done = _read_lines(run.track, offset)
        agent, next_agent, agent_done = _read_lines(run.agent_track, agent_offset)
        return TrackChunk(job=job, agent=agent, next_offset=next_job, next_agent_offset=next_agent,
                          done=ended and job_done and agent_done)

    def outputs_archive(self, job_id: str) -> Path:
        """Pack $DUET_OUTPUT_DIR into a .tar.gz next to the run and return its path."""
        run = self._get(job_id)
        archive = run.dir / "outputs.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(run.dir / "outputs", arcname=job_id)
        return archive

    def media_file(self, job_id: str, path: str) -> Path:
        """An image the run logged (under runs/<job>/media)."""
        run = self._get(job_id)
        root = (run.dir / "media").resolve()
        f = Path(path).resolve()
        if f.parent != root or not f.is_file():
            raise PermissionError(f"{path} is not an image of {job_id}")
        return f

    def artifact_archive(self, job_id: str, folder: str) -> Path:
        """Pack one of the run's logged artifacts (a folder under runs/<job>/artifacts) into a .tar.gz."""
        run = self._get(job_id)
        root = (run.dir / "artifacts").resolve()
        src = Path(folder).resolve()
        if src.parent != root or not src.is_dir():
            raise PermissionError(f"{folder} is not an artifact of {job_id}")
        archive = run.dir / f".{src.name}.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            for f in sorted(src.rglob("*")):
                if f.is_file():
                    tar.add(f, arcname=f.relative_to(src).as_posix())
        return archive

    # ── internals ─────────────────────────────────────────────────────────
    def _get(self, job_id: str) -> Run:
        run = self.runs.get(job_id)
        if run is None:
            raise KeyError(job_id)
        return run

    def _scan(self, run: Run) -> None:
        """Pick up DUET_PROGRESS and DUET_METRIC lines printed since the last scan."""
        if not run.log.exists():
            return
        with run.log.open("rb") as f:
            f.seek(run.scanned)
            data = f.read()
        cut = data.rfind(b"\n") + 1
        run.scanned += cut
        for raw in data[:cut].decode("utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line.startswith("DUET_"):
                continue
            if m := PROGRESS.match(line):
                if m["den"]:
                    num, den = int(m["num"]), max(int(m["den"]), 1)
                    run.progress, run.progress_label = min(num / den, 1.0), f"{num}/{den}"
                else:
                    frac = float(m["pct"]) / 100 if m["pct"] else float(m["frac"])
                    run.progress = min(max(frac, 0.0), 1.0)
                    run.progress_label = f"{run.progress * 100:.0f}%"
            elif m := METRIC.match(line):
                if run.metric_name != m["name"]:
                    run.metric_name, run.metric_values = m["name"], []
                run.metric_values.append(float(m["value"]))
                del run.metric_values[:-METRIC_POINTS]
                step = run.metric_steps.get(m["name"], 0)
                run.metric_steps[m["name"]] = step + 1
                self._append_track(run, {"k": "log", "step": step, "data": {m["name"]: float(m["value"])},
                                         "src": "stdout"})

    def _sample_system(self, run: Run) -> None:
        if self.sample is None:
            return
        try:
            m = self.sample()
        except Exception:                       # telemetry is best effort
            return
        data = {"gpu": m.gpu_utilization, "gpu_memory_gb": m.gpu_memory_used_gb, "cpu": m.cpu_utilization,
                "ram_gb": m.ram_used_gb, "gpu_temp_c": m.temperature_c, "gpu_power_w": m.power_w}
        data = {k: round(v, 4) for k, v in data.items() if v is not None}
        if data:
            self._append_track(run, {"k": "system", "data": data})

    def _append_track(self, run: Run, record: dict) -> None:
        line = json.dumps({"t": round(time.time(), 3), **record}, separators=(",", ":")) + "\n"
        with self.track_lock, run.agent_track.open("a", encoding="utf-8") as f:
            f.write(line)

    def _recover(self) -> None:
        """Reload finished runs. A run that was live when the agent stopped can't be followed any more: it is marked
        failed, and whatever it left running (a llama-server holding the GPU and its port, say) is stopped."""
        for status_file in self.runs_dir.glob("*/status.json"):
            with contextlib.suppress(ValueError, OSError):   # skip a corrupt status.json
                s = RunStatus.model_validate_json(status_file.read_text())
                run = Run(job_id=s.job_id, dir=status_file.parent, command="", started_at=s.started_at,
                          state=s.state, exit_code=s.exit_code, finished_at=s.finished_at, reason=s.reason,
                          progress=s.progress, progress_label=s.progress_label, metric_name=s.metric_name,
                          metric_values=s.metric_values)
                run.scanned = run.log.stat().st_size if run.log.exists() else 0
                self.runs[s.job_id] = run
        for run_dir in self.runs_dir.iterdir():
            if run_dir.is_dir() and run_dir.name not in self.runs and (run_dir / "log.txt").exists():
                left = _stop_leftover(run_dir)
                run = Run(job_id=run_dir.name, dir=run_dir, command="", started_at=run_dir.stat().st_mtime,
                          state="failed", finished_at=time.time(),
                          reason="nexus-agent restarted while this job was running"
                                 + (f"; it stopped the {left} process(es) the job had left running" if left else ""))
                run.scanned = run.log.stat().st_size
                self.runs[run.job_id] = run
                (run_dir / "status.json").write_text(run.status().model_dump_json())


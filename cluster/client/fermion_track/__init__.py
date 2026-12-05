"""Experiment tracking for jobs on the Fermion cluster: a free stand-in for wandb's core API.

    import fermion_track as fermion       # or: import fermion_track as wandb
    fermion.init(project="lora", config={"lr": 3e-4}, tags=["qwen3"])
    for step in range(100):
        fermion.log({"train/loss": loss, "eval/acc": acc}, step=step)
    fermion.summary["best_acc"] = best
    art = fermion.Artifact("lora-adapter", type="model")
    art.add_dir("out/adapter")
    fermion.log_artifact(art, aliases=["best"])      # copied into the run's folder, versioned by the coordinator
    fermion.finish()

Records are JSON lines appended to $FERMION_TRACK_FILE (or legacy $NEXUS_TRACK_FILE), which the node's
agent sets for every cluster job; the coordinator collects them. Off the cluster they go to
./fermion-runs/<id>/track.jsonl. Standard library only, so it imports in any project's environment.
"""
from __future__ import annotations

import atexit
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import struct
import sys
import threading
import time
import zlib
from pathlib import Path
from typing import Any, Iterator, Mapping

__all__ = ["init", "log", "finish", "save", "alert", "define_metric", "progress", "watch", "log_artifact",
           "use_artifact", "config", "summary", "run", "Run", "Config", "Summary", "Artifact", "Image", "AlertLevel"]
__version__ = "0.1.0"

FORMAT = 1


class AlertLevel:
    INFO, WARN, ERROR = "INFO", "WARN", "ERROR"


def _flatten(data: Mapping[str, Any], prefix: str = "") -> Iterator[tuple[str, Any]]:
    for k, v in data.items():
        key = f"{prefix}{k}"
        if isinstance(v, Mapping):
            yield from _flatten(v, key + "/")
        else:
            yield key, v


def _number(v: Any) -> float | None:
    """A loggable scalar: bools and numbers (numpy and torch scalars too), else None."""
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)):
        return float(v)
    item = getattr(v, "item", None)                 # numpy / torch 0-d values
    if callable(item) and getattr(v, "ndim", 0) == 0:
        try:
            x = item()
        except Exception:
            return None
        return float(x) if isinstance(x, (int, float, bool)) else None
    return None


def _plain(v: Any) -> Any:
    """Config values as JSON: numbers, strings, lists and dicts; anything else as its repr."""
    if v is None or isinstance(v, (str, bool, int)):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else str(v)
    if (n := _number(v)) is not None:
        return n
    if isinstance(v, Mapping):
        return {str(k): _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_plain(x) for x in v]
    return repr(v)


_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _inside(path: str) -> str:
    """A path inside an artifact: forward slashes, no leading slash, no .. parts."""
    parts = [p for p in path.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise ValueError(f"not a path inside an artifact: {path!r}")
    return "/".join(parts)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Artifact:
    """A versioned set of files, as in wandb: a model, a dataset, predictions.

    Add files and folders, then `log_artifact` it. The files are copied into the run's folder on its
    node (so a later write to the originals can't change the logged version), hashed, and the
    coordinator gives the artifact its next version: name:v0, name:v1, … Identical contents get the
    version they already have. Files stay on the node; Fermion downloads them on request."""

    def __init__(self, name: str, type: str = "dataset", description: str | None = None,
                 metadata: Mapping[str, Any] | None = None, **_ignored: Any) -> None:
        if not _NAME.match(name):
            raise ValueError("artifact names are letters, digits, '.', '_' and '-' (up to 128), starting with a letter or digit")
        self.name, self.type, self.description = name, type, description
        self.metadata: dict[str, Any] = dict(metadata or {})
        self.aliases: list[str] = []
        self._entries: dict[str, Path] = {}       # path inside the artifact → the file to copy

    def add_file(self, local_path: str | os.PathLike, name: str | None = None, **_ignored: Any) -> None:
        p = Path(local_path)
        if not p.is_file():
            raise FileNotFoundError(f"no file at {p}")
        self._entries[_inside(name or p.name)] = p

    def add_dir(self, local_path: str | os.PathLike, name: str | None = None, **_ignored: Any) -> None:
        root = Path(local_path)
        if not root.is_dir():
            raise FileNotFoundError(f"no folder at {root}")
        for f in sorted(root.rglob("*")):
            if f.is_file():
                rel = f.relative_to(root).as_posix()
                self._entries[_inside(f"{name}/{rel}" if name else rel)] = f

    def download(self, *_a: Any, **_k: Any) -> str:
        raise RuntimeError("fermion_track artifacts stay on the node that made them: download them from Fermion (Models → Artifacts)")


MEDIA_MAX_BYTES = 10 * 1024 * 1024


def _png(pixels: list, width: int, height: int, channels: int) -> bytes:
    """Encode 8-bit rows ([[v, …], …] for grey, [[(r, g, b), …], …] for colour) as a PNG, with the standard library."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    rows = []
    for row in pixels:
        flat = bytearray()
        for px in row:
            flat.extend(px if channels > 1 else (px,))
        rows.append(b"\x00" + bytes(flat))
    colour = {1: 0, 3: 2, 4: 6}[channels]
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, colour, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 6)) + chunk(b"IEND", b""))


class Image:
    """An image to log, as in wandb: `log({"samples": Image(x, caption="…")})` or a list of them.

    Takes a path to an image file, a PIL image, or pixels (a numpy array, torch tensor or nested
    lists): height × width, × 3 or 4 for colour (channels first works too), 0–255 or 0–1."""

    def __init__(self, data: Any, caption: str | None = None, mode: str | None = None, **_ignored: Any) -> None:
        self.caption = caption
        self._file: Path | None = None
        self._png: bytes | None = None
        self.width = self.height = 0
        if isinstance(data, (str, os.PathLike)):
            self._file = Path(data)
            if not self._file.is_file():
                raise FileNotFoundError(f"no image at {self._file}")
            return
        if hasattr(data, "save") and hasattr(data, "size"):          # PIL
            import io
            buf = io.BytesIO()
            data.save(buf, format="PNG")
            self._png, (self.width, self.height) = buf.getvalue(), data.size
            return
        for step in ("detach", "cpu", "numpy"):                         # torch → numpy
            if hasattr(data, step) and not isinstance(data, list):
                data = getattr(data, step)()
        if hasattr(data, "tolist"):
            data = data.tolist()
        rows = data
        if rows and isinstance(rows[0], list) and rows[0] and isinstance(rows[0][0], list):
            if len(rows) in (1, 3, 4) and len(rows[0][0]) not in (1, 3, 4):     # channels first: C × H × W
                rows = [[[rows[c][y][x] for c in range(len(rows))] for x in range(len(rows[0][0]))] for y in range(len(rows[0]))]
            channels = len(rows[0][0])
        else:
            channels = 1
        flat = [v for row in rows for px in row for v in (px if channels > 1 else [px])]
        top = max((abs(float(v)) for v in flat), default=0)
        scale = 255.0 if top <= 1.0 else 1.0
        clamp = lambda v: max(0, min(255, int(round(float(v) * scale))))  # noqa: E731
        if channels == 1 or (channels > 1 and len(rows[0][0]) == 1):
            pixels = [[clamp(px[0] if isinstance(px, list) else px) for px in row] for row in rows]
            channels = 1
        else:
            pixels = [[tuple(clamp(c) for c in px) for px in row] for row in rows]
        self.height, self.width = len(pixels), len(pixels[0]) if pixels else 0
        self._png = _png(pixels, self.width, self.height, channels)

    def _save(self, dest: Path) -> dict[str, Any]:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if self._file is not None:
            dest = dest.with_suffix(self._file.suffix.lower() or ".png")
            shutil.copy2(self._file, dest)
        else:
            dest.write_bytes(self._png or b"")
        return {"path": str(dest), "caption": self.caption, "width": self.width, "height": self.height,
                "size": dest.stat().st_size}


class Config(dict):
    """wandb.config: a dict that also allows attribute access, and records every change."""

    def __init__(self, run: "Run | None" = None) -> None:
        super().__init__()
        object.__setattr__(self, "_run", run)

    def __getattr__(self, key: str) -> Any:
        try:
            return self[key]
        except KeyError:
            raise AttributeError(key) from None

    def __setattr__(self, key: str, value: Any) -> None:
        self[key] = value

    def __setitem__(self, key: str, value: Any) -> None:
        super().__setitem__(key, value)
        self._changed({key: value})

    def update(self, other: Mapping[str, Any] | None = None, allow_val_change: bool = True, **kw: Any) -> None:
        if other is not None and not isinstance(other, Mapping):
            other = vars(other)                     # argparse.Namespace and the like
        values = {**(other or {}), **kw}
        for k, v in values.items():
            super().__setitem__(k, v)
        self._changed(values)

    def setdefaults(self, values: Mapping[str, Any]) -> None:
        self.update({k: v for k, v in values.items() if k not in self})

    def _changed(self, values: Mapping[str, Any]) -> None:
        run = object.__getattribute__(self, "_run")
        if run is not None and values:
            run._write({"k": "config", "data": _plain(dict(values))})


class Summary(dict):
    """wandb.summary: each metric's last value unless you set one; set values are recorded."""

    def __init__(self, run: "Run | None" = None) -> None:
        super().__init__()
        self._run = run

    def __setitem__(self, key: str, value: Any) -> None:
        super().__setitem__(key, value)
        if self._run is not None:
            self._run._set_summary({key: value})

    def update(self, other: Mapping[str, Any] | None = None, **kw: Any) -> None:
        values = {**(other or {}), **kw}
        for k, v in values.items():
            super().__setitem__(k, v)
        if self._run is not None and values:
            self._run._set_summary(values)


class Run:
    """One tracked run. Most code uses the module functions, which act on the current run."""

    def __init__(self, project: str | None = None, name: str | None = None, config: Any = None,
                 tags: list[str] | tuple[str, ...] | None = None, notes: str | None = None,
                 group: str | None = None, job_type: str | None = None, id: str | None = None,
                 dir: str | os.PathLike | None = None, mode: str | None = None, **_ignored: Any) -> None:
        self.disabled = (
            mode
            or os.environ.get("FERMION_TRACK_MODE")
            or os.environ.get("NEXUS_TRACK_MODE")
            or os.environ.get("WANDB_MODE")
        ) == "disabled"
        self.id = id or os.environ.get("DUET_JOB_ID") or time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
        self.name = name or os.environ.get("DUET_JOB_NAME") or self.id
        self.project = project or Path.cwd().name
        self.tags, self.notes, self.group, self.job_type = list(tags or []), notes, group, job_type
        self.step = 0                       # the next step log() uses when it isn't given one
        self._pending: dict[str, float] = {}
        self._pending_media: dict[str, list[Image]] = {}
        self._pending_step: int | None = None
        self._last: dict[str, float] = {}   # each metric's last value, for the summary
        self._goal: dict[str, str] = {}     # define_metric(summary="min"|"max")
        self._best: dict[str, float] = {}
        self._set: set[str] = set()         # summary keys set by hand: not overwritten by the last value
        self._logged: dict[str, int] = {}   # artifacts logged by this run, by name
        self._lock = threading.Lock()
        self._finished = False
        self._file = None
        if not self.disabled:
            path = os.environ.get("FERMION_TRACK_FILE") or os.environ.get("NEXUS_TRACK_FILE")
            if path:
                self.path = Path(path)
            else:
                self.path = Path(dir or ".") / "fermion-runs" / self.id / "track.jsonl"
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._file = open(self.path, "a", encoding="utf-8", buffering=1)
        self.config = Config(self)
        self.summary = Summary(self)
        self._write({"k": "init", "format": FORMAT, "id": self.id, "name": self.name, "project": self.project,
                     "tags": self.tags, "notes": self.notes, "group": self.group, "job_type": self.job_type,
                     "client": f"fermion_track {__version__}", "python": sys.version.split()[0]})
        if config is not None:
            self.config.update(config)

    # ── writing ──────────────────────────────────────────────────────────
    def _write(self, record: dict[str, Any]) -> None:
        if self._file is None:
            return
        record = {"t": round(time.time(), 3), **record}
        line = json.dumps(record, separators=(",", ":"), default=repr)
        with self._lock:
            self._file.write(line + "\n")    # one write per line, so lines never interleave

    def _commit(self) -> None:
        if not self._pending and not self._pending_media:
            self._pending_step = None
            return
        step = self.step if self._pending_step is None else self._pending_step
        for key, images in self._pending_media.items():
            files = []
            if self._file is not None:
                safe = re.sub(r"[^A-Za-z0-9._-]", "_", key)
                for i, im in enumerate(images):
                    f = im._save(self.path.parent / "media" / f"{safe}_{step}_{i}.png")
                    if f["size"] <= MEDIA_MAX_BYTES:
                        files.append(f)
            if files:
                self._write({"k": "media", "key": key, "step": step, "files": files})
        self._pending_media = {}
        if not self._pending:
            self._pending_step = None
            self.step = step + 1
            return
        self._write({"k": "log", "step": step, "data": self._pending})
        for k, v in self._pending.items():
            self._last[k] = v
            goal = self._goal.get(k)
            if goal and math.isfinite(v):
                b = self._best.get(k)
                if b is None or (v < b if goal == "min" else v > b):
                    self._best[k] = v
        self._pending, self._pending_step = {}, None
        self.step = step + 1

    # ── the API ──────────────────────────────────────────────────────────
    def log(self, data: Mapping[str, Any], step: int | None = None, commit: bool | None = None) -> None:
        """Log scalars at a step. Nested dicts become "a/b" names; non-numbers are skipped.

        As in wandb: without `step` each call is the next step; `commit=False` adds to the
        current step without finishing it; a smaller step than the current one is dropped."""
        if self._finished:
            return
        if step is not None:
            step = int(step)
            current = self.step if self._pending_step is None else self._pending_step
            if self._pending and step > current:
                self._commit()
            if step < self.step and not (self._pending_step == step):
                print(f"fermion_track: step {step} is behind the current step {self.step}; dropped", file=sys.stderr)
                return
            self._pending_step = step
        for k, v in _flatten(data):
            if isinstance(v, Image) or (isinstance(v, (list, tuple)) and v and all(isinstance(x, Image) for x in v)):
                self._pending_media[k] = list(v) if isinstance(v, (list, tuple)) else [v]
            elif (n := _number(v)) is not None:
                self._pending[k] = n
        if commit is None:
            commit = True
        if commit:
            self._commit()

    def define_metric(self, name: str, step_metric: str | None = None, summary: str | None = None,
                      goal: str | None = None, **_ignored: Any) -> None:
        """Record how a metric should be shown; summary="min"/"max" makes its summary the best value."""
        want = summary or {"minimize": "min", "maximize": "max"}.get(goal or "")
        if want in ("min", "max"):
            self._goal[name] = want
        self._write({"k": "define", "name": name, "step_metric": step_metric, "summary": want})

    def _set_summary(self, values: Mapping[str, Any]) -> None:
        self._set.update(values)
        self._write({"k": "summary", "data": _plain(dict(values))})

    def log_artifact(self, artifact: Artifact | str | os.PathLike, name: str | None = None, type: str | None = None,
                     aliases: list[str] | None = None, **_ignored: Any) -> Artifact:
        """Log an Artifact, or a file or folder as one (named after it unless you give a name)."""
        if not isinstance(artifact, Artifact):
            p = Path(artifact)
            safe = re.sub(r"[^A-Za-z0-9._-]", "-", name or p.name).lstrip("-._") or "artifact"
            art = Artifact(safe[:128], type=type or ("dataset" if p.is_dir() else "file"))
            (art.add_dir if p.is_dir() else art.add_file)(p)
            artifact = art
        artifact.aliases = [str(a) for a in (aliases or artifact.aliases)]
        if self._file is None:                  # disabled: nothing is copied or recorded
            return artifact
        self._logged[artifact.name] = n = self._logged.get(artifact.name, 0) + 1
        root = self.path.parent / "artifacts" / f"{artifact.name}-{n}"
        files = []
        for inside, src in sorted(artifact._entries.items()):
            dest = root / inside
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            files.append({"path": inside, "size": dest.stat().st_size, "sha256": _sha256(dest)})
        digest = hashlib.sha256("\n".join(f"{f['path']}\t{f['sha256']}" for f in files).encode()).hexdigest()
        self._write({"k": "artifact", "name": artifact.name, "type": artifact.type, "description": artifact.description,
                     "metadata": _plain(artifact.metadata), "aliases": artifact.aliases, "dir": str(root),
                     "digest": digest, "size": sum(f["size"] for f in files), "files": files})
        return artifact

    def use_artifact(self, ref: str, type: str | None = None, **_ignored: Any) -> Artifact:
        """Record that this run used an artifact ("name", "name:v3" or "name:best"), for its lineage."""
        name, _, alias = ref.partition(":")
        self._write({"k": "use", "name": name, "alias": alias or "latest"})
        art = Artifact(name if _NAME.match(name) else "artifact", type=type or "dataset")
        return art

    def save(self, path: str | os.PathLike, name: str | None = None, type: str = "file", **_ignored: Any) -> None:
        """Keep a file or folder with this run: logged as an artifact named after it."""
        self.log_artifact(path, name=name, type=type)

    def alert(self, title: str, text: str = "", level: str = AlertLevel.INFO, **_ignored: Any) -> None:
        """Send yourself a notification through Fermion."""
        self._write({"k": "alert", "title": str(title), "text": str(text), "level": str(level)})

    def progress(self, fraction: float, label: str | None = None) -> None:
        """Report how far along the job is (also printed as DUET_PROGRESS for the Fleet card)."""
        f = min(max(float(fraction), 0.0), 1.0)
        print(f"DUET_PROGRESS {f:.4f}", flush=True)
        self._write({"k": "progress", "value": f, "label": label})

    def watch(self, *_a: Any, **_k: Any) -> None:
        """wandb.watch (gradient histograms) isn't tracked; accepted so scripts run unchanged."""

    def finish(self, exit_code: int | None = None, quiet: bool | None = None) -> None:
        if self._finished:
            return
        self._commit()
        final = {k: v for k, v in self._last.items() if k not in self._set}
        final.update({k: v for k, v in self._best.items() if k not in self._set})
        if final:
            dict.update(self.summary, final)
            self._write({"k": "summary", "data": final, "auto": True})
        self._write({"k": "finish", "exit_code": exit_code, "steps": self.step})
        self._finished = True
        if self._file is not None:
            self._file.close()
            self._file = None

    def __enter__(self) -> "Run":
        return self

    def __exit__(self, exc_type, *_: Any) -> None:
        self.finish(exit_code=1 if exc_type else 0)


# ── the module-level API, acting on the current run ───────────────────────
run: Run | None = None
config: Config = Config()
summary: Summary = Summary()


def init(**kwargs: Any) -> Run:
    """Start a run (finishing any earlier one). Accepts wandb.init's arguments; unknown ones are ignored."""
    global run, config, summary
    if run is not None:
        run.finish()
    run = Run(**kwargs)
    config, summary = run.config, run.summary
    return run


def _current() -> Run:
    return run if run is not None else init()


def log(data: Mapping[str, Any], step: int | None = None, commit: bool | None = None) -> None:
    _current().log(data, step=step, commit=commit)


def define_metric(name: str, **kw: Any) -> None:
    _current().define_metric(name, **kw)


def save(path: str | os.PathLike, **kw: Any) -> None:
    _current().save(path, **kw)


def log_artifact(artifact: Artifact | str | os.PathLike, **kw: Any) -> Artifact:
    return _current().log_artifact(artifact, **kw)


def use_artifact(ref: str, **kw: Any) -> Artifact:
    return _current().use_artifact(ref, **kw)


def alert(title: str, text: str = "", level: str = AlertLevel.INFO, **kw: Any) -> None:
    _current().alert(title, text, level, **kw)


def progress(fraction: float, label: str | None = None) -> None:
    _current().progress(fraction, label)


def watch(*a: Any, **k: Any) -> None:
    """Accepted for wandb compatibility; does nothing."""


def finish(exit_code: int | None = None, quiet: bool | None = None) -> None:
    if run is not None:
        run.finish(exit_code=exit_code)


@atexit.register
def _finish_at_exit() -> None:
    if run is not None and not run._finished:
        run.finish()

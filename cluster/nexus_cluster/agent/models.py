"""The node's model library: GGUF files in ~/.duet/models, their metadata, downloads, and the llama.cpp tools.

Only the GGUF header is read (key/value metadata), never the tensors, so listing a 20 GB model is instant.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import struct
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import BinaryIO

from ..models import AttentionGroup, LocalModel, ModelDownload
from . import ollama

DOWNLOAD_ATTEMPTS = 30           # resumes after a dropped connection before a download is called failed
# A whole Hugging Face repo (a diffusers pipeline, such as FLUX.2 klein), for Diffuse's checkpoints folder.
HF_REPO = re.compile(r"^https://huggingface\.co/(?P<repo>[\w.-]+/[\w.-]+?)/?(?:tree/(?P<rev>[\w.-]+)/?)?$")
# Your Hugging Face token for gated repos (deploy.sh hf-token), kept on the node and sent only to huggingface.co.
HF_TOKEN_FILE = Path.home() / ".nexus" / "hf-token"
WEIGHT_SUFFIXES = {".safetensors", ".bin", ".ckpt", ".pt", ".pth", ".msgpack", ".h5", ".onnx", ".onnx_data", ".gguf"}

WINDOWS = os.name == "nt"
log = logging.getLogger(__name__)
SHARD = re.compile(r"^(?P<stem>.+)-(?P<i>\d{5})-of-(?P<n>\d{5})\.gguf$")

# general.file_type → the name llama.cpp prints (llama_ftype)
FILE_TYPES = {0: "F32", 1: "F16", 2: "Q4_0", 3: "Q4_1", 7: "Q8_0", 8: "Q5_0", 9: "Q5_1", 10: "Q2_K", 11: "Q3_K_S",
              12: "Q3_K_M", 13: "Q3_K_L", 14: "Q4_K_S", 15: "Q4_K_M", 16: "Q5_K_S", 17: "Q5_K_M", 18: "Q6_K",
              19: "IQ2_XXS", 20: "IQ2_XS", 21: "Q2_K_S", 22: "IQ3_XS", 23: "IQ3_XXS", 24: "IQ1_S", 25: "IQ4_NL",
              26: "IQ3_S", 27: "IQ3_M", 28: "IQ2_S", 29: "IQ2_M", 30: "IQ4_XS", 31: "IQ1_M", 32: "BF16", 38: "MXFP4"}

# GGUF value types: id → struct format (scalars); 8 = string, 9 = array
SCALARS = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}


class GGUFError(ValueError):
    pass


SMALL_ARRAY = 1024                 # numeric arrays up to this long are kept: one value per layer


def _read(f: BinaryIO, fmt: str):
    size = struct.calcsize("<" + fmt)
    data = f.read(size)
    if len(data) != size:
        raise GGUFError("truncated header")
    return struct.unpack("<" + fmt, data)[0]


def _string(f: BinaryIO) -> str:
    n = _read(f, "Q")
    if n > 1 << 24:
        raise GGUFError("implausible string length")
    return f.read(n).decode("utf-8", errors="replace")


def _skip_or_read(f: BinaryIO, vtype: int, keep: bool):
    if vtype in SCALARS:
        return _read(f, SCALARS[vtype])
    if vtype == 8:
        if keep:
            return _string(f)
        f.seek(_read(f, "Q"), os.SEEK_CUR)
        return None
    if vtype == 9:
        etype, count = _read(f, "I"), _read(f, "Q")
        if etype in SCALARS and keep and count <= SMALL_ARRAY:   # per-layer values (head counts, sliding-window pattern)
            return [_read(f, SCALARS[etype]) for _ in range(count)]
        if etype in SCALARS:                         # fixed-size elements: one seek
            f.seek(struct.calcsize("<" + SCALARS[etype]) * count, os.SEEK_CUR)
        else:
            for _ in range(count):
                _skip_or_read(f, etype, False)
        return None
    raise GGUFError(f"unknown GGUF value type {vtype}")


def read_gguf(path: Path, tensors: bool = False) -> tuple[dict, dict[str, int]]:
    """The scalar and string metadata of a GGUF file, and small numeric arrays such as per-layer head counts
    (large arrays such as the tokenizer are skipped). With `tensors`, also each tensor's size in bytes, from
    the gaps between their offsets in the data section."""
    with path.open("rb") as f:
        if f.read(4) != b"GGUF":
            raise GGUFError("not a GGUF file")
        version = _read(f, "I")
        if version < 2:
            raise GGUFError(f"GGUF v{version} is too old")
        n_tensors = _read(f, "Q")
        kv_count = _read(f, "Q")
        meta: dict = {}
        for _ in range(kv_count):
            key = _string(f)
            vtype = _read(f, "I")
            value = _skip_or_read(f, vtype, keep=True)
            if value is not None:
                meta[key] = value
        if not tensors:
            return meta, {}
        if n_tensors > 1 << 20:
            raise GGUFError("implausible tensor count")
        offsets: list[tuple[int, str]] = []
        for _ in range(n_tensors):
            name = _string(f)
            n_dims = _read(f, "I")
            if n_dims > 8:
                raise GGUFError("implausible tensor rank")
            f.seek(8 * n_dims + 4, os.SEEK_CUR)    # dims, type
            offsets.append((_read(f, "Q"), name))
        align = int(meta.get("general.alignment") or 32)
        data_start = -(-f.tell() // align) * align
        end = path.stat().st_size - data_start
        offsets.sort()
        sizes = {name: (offsets[i + 1][0] if i + 1 < len(offsets) else end) - off for i, (off, name) in enumerate(offsets)}
        return meta, sizes


def read_gguf_metadata(path: Path) -> dict:
    return read_gguf(path)[0]


def active_bytes(meta: dict, arch: str, sizes: dict[str, int]) -> int:
    """The weights read to make one token. A mixture-of-experts model reads only the experts it routes to
    (expert_used_count of expert_count); the token embedding is one row a token, unless it doubles as the output
    layer (no output.weight), which reads all of it."""
    if not sizes:
        return 0
    def most(v) -> int:                          # some models give these per layer (0 on their dense layers)
        return int(max(v, default=0) if isinstance(v, list) else v or 0)
    count, used = most(meta.get(f"{arch}.expert_count")), most(meta.get(f"{arch}.expert_used_count"))
    share = used / count if count and used else 1.0
    tied = "output.weight" not in sizes
    total = 0.0
    for name, n in sizes.items():
        if name == "token_embd.weight" and not tied:
            continue
        total += n * share if "_exps." in name else n
    return int(total)


# Architectures whose sliding-window layout llama.cpp sets in code rather than reading from the file:
# gpt-oss alternates a windowed layer with a full one.
SWA_EVERY_OTHER = {"gpt-oss"}
PLACEHOLDER_NAMES = {"hf", "model", "unknown", "gguf", ""}


def attention_layout(meta: dict, arch: str, layers: int, heads: int, head_dim: int) -> tuple[list[AttentionGroup], float]:
    """How the model's layers cache context, read from its header: per-layer KV head counts and sliding-window
    pattern (Gemma), a full-attention interval with recurrent layers between (Qwen 3.5/3.6), or a fixed pattern
    llama.cpp applies (gpt-oss). Returns the groups and the recurrent layers' fixed state in GB."""
    def a(key: str, default=None):
        return meta.get(f"{arch}.{key}", default)

    def per_layer(v, fill):
        return list(v)[:layers] if isinstance(v, list) and len(v) >= layers else [v if v is not None else fill] * layers

    kv = per_layer(a("attention.head_count_kv"), heads)
    k_full, v_full = int(a("attention.key_length") or head_dim), int(a("attention.value_length") or head_dim)
    k_swa, v_swa = int(a("attention.key_length_swa") or k_full), int(a("attention.value_length_swa") or v_full)
    window = a("attention.sliding_window")
    pattern = a("attention.sliding_window_pattern")
    if isinstance(pattern, list) and len(pattern) >= layers:
        sliding = [bool(x) for x in pattern[:layers]]
    elif window and arch in SWA_EVERY_OTHER:
        sliding = [i % 2 == 0 for i in range(layers)]
    else:
        sliding = [False] * layers                   # unknown layout: charge every layer for the full context
    state_gb = 0.0
    interval = a("full_attention_interval")
    recurrent = [False] * layers
    if interval:                                     # every interval-th layer attends; the rest are linear (SSM)
        recurrent = [(i + 1) % int(interval) != 0 for i in range(layers)]
    elif a("ssm.state_size") and isinstance(a("attention.head_count_kv"), list):
        # Nemotron-H: layers without KV heads are Mamba or plain FFN; counting them all as Mamba over-counts a
        # state of a few MB each, which is close enough.
        recurrent = [not kv[i] for i in range(layers)]
    if any(recurrent):
        conv, inner = int(a("ssm.conv_kernel") or 4), int(a("ssm.inner_size") or 0)
        groups_, state, rank = int(a("ssm.group_count") or 1), int(a("ssm.state_size") or 0), int(a("ssm.time_step_rank") or 1)
        per_layer_bytes = ((conv - 1) * (inner + 2 * groups_ * state) + rank * (inner // max(rank, 1)) * state) * 4   # f32
        state_gb = sum(recurrent) * per_layer_bytes / 2**30
    groups: dict[tuple, int] = {}
    for i in range(layers):
        if recurrent[i] or not kv[i]:
            continue
        key = (int(kv[i]), k_swa, v_swa, int(window)) if sliding[i] and window else (int(kv[i]), k_full, v_full, None)
        groups[key] = groups.get(key, 0) + 1
    return ([AttentionGroup(layers=n, kv_heads=h, key_length=k, value_length=v, window=w) for (h, k, v, w), n in groups.items()],
            round(state_gb, 4))


def describe(path: Path, size: int) -> LocalModel:
    meta, sizes = read_gguf(path, tensors=not SHARD.match(path.name))   # a sharded model's tensors span its files
    arch = meta.get("general.architecture", "")

    def a(key: str, default=None):
        return meta.get(f"{arch}.{key}", default)

    heads = a("attention.head_count") or 0
    if isinstance(heads, list):
        heads = max(heads) if heads else 0
    embd = a("embedding_length") or 0
    head_dim = (embd // heads) if heads else 0
    layers = int(a("block_count") or 0)
    m = SHARD.match(path.name)
    quant = FILE_TYPES.get(meta.get("general.file_type", -1)) or _quant_from_name(path.name)
    name = meta.get("general.name") or ""
    if name.strip().lower() in PLACEHOLDER_NAMES:   # e.g. Google's Gemma 4 QAT files say "Hf"
        name = meta.get("general.base_model.0.name") or meta.get("general.basename") or path.stem
    kv_heads = a("attention.head_count_kv")
    kv_heads = max(kv_heads) if isinstance(kv_heads, list) and kv_heads else kv_heads
    attention, state_gb = attention_layout(meta, arch, layers, int(heads), head_dim) if layers and heads else ([], 0.0)
    return LocalModel(
        id=(m["stem"] if m else path.stem), file=path.name, name=name,
        architecture=arch, quantization=quant, size_gb=round(size / 2**30, 3),
        layers=layers, context_length=int(a("context_length") or 0),
        embedding_length=int(embd), kv_heads=int(kv_heads or heads or 0),
        key_length=int(a("attention.key_length") or head_dim), value_length=int(a("attention.value_length") or head_dim),
        attention=attention, state_gb=state_gb, active_gb=round(active_bytes(meta, arch, sizes) / 2**30, 3))


def _quant_from_name(name: str) -> str:
    m = re.search(r"(I?Q\d_[A-Z0-9_]+|Q\d_\d|BF16|F16|F32)", name.upper())
    return m.group(1).rstrip("_") if m else "?"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(16 << 20):
            h.update(chunk)
    return h.hexdigest()


class ModelLibrary:
    def __init__(self, root: Path | None = None) -> None:
        self.root = (root or Path.home() / ".duet" / "models").expanduser()
        self.root.mkdir(parents=True, exist_ok=True)
        self.cache: dict[tuple[str, int, float], LocalModel] = {}
        self.downloads: dict[str, ModelDownload] = {}
        self.lock = threading.Lock()

    def list(self) -> list[LocalModel]:
        out = []
        files = sorted(self.root.glob("*.gguf"))
        for path in files:
            m = SHARD.match(path.name)
            if m and m["i"] != "00001":
                continue                             # later shards count toward the first one's size
            size = path.stat().st_size
            if m:
                size = sum(p.stat().st_size for p in files if p.name.startswith(m["stem"] + "-") and SHARD.match(p.name))
            key = (path.name, size, path.stat().st_mtime)
            if key not in self.cache:
                try:
                    self.cache[key] = describe(path, size)
                except (GGUFError, OSError):
                    continue
                except Exception:                    # noqa: BLE001 — a header we misread: skip the file, not the list
                    log.exception("couldn't describe %s", path.name)
                    continue
            out.append(self.cache[key])
        return out

    # ── downloads ─────────────────────────────────────────────────────────
    def download(self, url: str, token: str | None = None, into: str | None = None) -> ModelDownload:
        """Into the GGUF library, or with `into` one of Diffuse's image model folders (checkpoints, loras,
        vaes, upscalers)."""
        sha256 = None
        if into is not None:
            from ..diffuse.library import FOLDERS, SUFFIXES
            if into not in FOLDERS:
                raise ValueError(f"into must be one of {', '.join(FOLDERS)}")
            if not url.startswith("https://"):
                raise ValueError("model URLs must be https")
            if repo := HF_REPO.match(url.split("?")[0]):
                if into != "checkpoints":
                    raise ValueError("a whole Hugging Face repo is a checkpoint: download it into checkpoints")
                return self._start_repo(repo["repo"], repo["rev"] or "main", token or hf_token(), self.root / FOLDERS[into])
            name = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
            if Path(name).suffix not in SUFFIXES or "/" in name or name.startswith("."):
                raise ValueError(f"an image model file ends in {', '.join(sorted(SUFFIXES))}, or give a Hugging Face "
                                 "repo's address (https://huggingface.co/<owner>/<repo>) for a diffusers pipeline")
            return self._start(url, name, token or hf_token(url), None, self.root / FOLDERS[into])
        if url.startswith(ollama.PREFIX):            # ollama:qwen3:8b, from Ollama's library (agent/ollama.py)
            found = ollama.resolve(url)
            url, name, sha256 = found.url, found.file, found.sha256
        else:
            if not url.startswith("https://"):
                raise ValueError("model URLs must be https")
            name = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
            if not name.endswith(".gguf") or "/" in name or name.startswith("."):
                raise ValueError("the URL must end in a .gguf file name")
        return self._start(url, name, token or hf_token(url), sha256, self.root)

    def _start_repo(self, repo: str, rev: str, token: str | None, folder: Path) -> ModelDownload:
        """A diffusers pipeline: model_index.json and the folders it names, into <folder>/<repo name>/. Files arrive
        in <repo name>.part/, renamed into place once all are in, so the library never sees half a pipeline."""
        name = repo.split("/")[1]
        folder.mkdir(parents=True, exist_ok=True)
        with self.lock:
            current = self.downloads.get(name)
            if current and current.state == "downloading":
                return current
            if (folder / name).exists():
                raise ValueError(f"{name} is already here")
        files = repo_files(repo, rev, token)
        d = ModelDownload(file=name, url=f"https://huggingface.co/{repo}", state="downloading", started_at=time.time(),
                          total_gb=round(sum(size for _, size in files) / 2**30, 2))
        with self.lock:
            self.downloads[name] = d
        threading.Thread(target=self._fetch_repo, args=(d, repo, rev, files, token, folder), daemon=True,
                         name=f"download-{name}").start()
        return d

    def _fetch_repo(self, d: ModelDownload, repo: str, rev: str, files: list[tuple[str, int]], token: str | None,
                    folder: Path) -> None:
        part_dir = folder / (d.file + ".part")
        headers = {"User-Agent": "duet-agent", **({"Authorization": f"Bearer {token}"} if token else {})}
        finished = 0
        try:
            for path, size in files:
                dest = part_dir / path
                if dest.exists() and dest.stat().st_size == size:     # from an earlier, interrupted try
                    finished += size
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                url = f"https://huggingface.co/{repo}/resolve/{rev}/{urllib.request.quote(path)}"
                base = finished
                got = _get(url, dest.with_name(dest.name + ".part"), headers,
                           lambda n: setattr(d, "done_gb", round((base + n) / 2**30, 2)))
                dest.with_name(dest.name + ".part").replace(dest)
                finished += got
            part_dir.replace(folder / d.file)
            d.done_gb, d.state = round(finished / 2**30, 2), "done"
        except Exception as e:                        # noqa: BLE001 — any failure is reported to the app
            d.state, d.error = "failed", f"{type(e).__name__}: {e}"
        d.finished_at = time.time()

    def _start(self, url: str, name: str, token: str | None, sha256: str | None, folder: Path) -> ModelDownload:
        folder.mkdir(parents=True, exist_ok=True)
        with self.lock:
            current = self.downloads.get(name)
            if current and current.state == "downloading":
                return current
            if (folder / name).exists():
                raise ValueError(f"{name} is already here")
            d = ModelDownload(file=name, url=url, state="downloading", started_at=time.time())
            self.downloads[name] = d
        threading.Thread(target=self._fetch, args=(d, token, sha256, folder), daemon=True, name=f"download-{name}").start()
        return d

    def _fetch(self, d: ModelDownload, token: str | None, sha256: str | None = None, folder: Path | None = None) -> None:
        """Download to <file>.part (see _get), then check it: a GGUF must start like one, and an Ollama layer must
        match its checksum."""
        folder = folder or self.root
        folder.mkdir(parents=True, exist_ok=True)
        gguf = folder == self.root                      # image models (safetensors, .pth) aren't GGUF
        part = folder / (d.file + ".part")
        headers = {"User-Agent": "duet-agent", **({"Authorization": f"Bearer {token}"} if token else {})}
        try:
            size = _get(d.url, part, headers, lambda n: setattr(d, "done_gb", round(n / 2**30, 2)),
                        on_total=lambda t: setattr(d, "total_gb", round(t / 2**30, 2)))
            with part.open("rb") as f:
                if gguf and f.read(4) != b"GGUF":
                    raise GGUFError("the download is not a GGUF file")
            if sha256 and _sha256(part) != sha256:
                part.unlink()
                raise OSError("the download doesn't match the checksum Ollama published for it; ask again")
            part.replace(folder / d.file)
            d.done_gb = round(size / 2**30, 2)
            d.state = "done"
        except Exception as e:                        # noqa: BLE001 — any failure is reported to the app
            d.state, d.error = "failed", f"{type(e).__name__}: {e}"
        d.finished_at = time.time()

    def delete(self, file: str, into: str | None = None) -> list[str]:
        """Delete a GGUF model (every shard of a split one), or with `into` an image model (a file, or a diffusers
        folder). Returns the names removed."""
        if not file or "/" in file or "\\" in file or file.startswith(".") or file.endswith(".part"):
            raise ValueError("that isn't a model file name")
        if into is not None:
            from ..diffuse.library import FOLDERS
            if into not in FOLDERS:
                raise ValueError(f"into must be one of {', '.join(FOLDERS)}")
            path = self.root / FOLDERS[into] / file
            if not path.exists():
                raise ValueError(f"there's no {file} in {into} here")
            shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink()
            return [file]
        m = SHARD.match(file)
        targets = sorted(p for p in self.root.glob(f"{m['stem']}-*-of-*.gguf") if SHARD.match(p.name)) if m else [self.root / file]
        if not file.endswith(".gguf") or not targets or not all(p.exists() for p in targets):
            raise ValueError(f"there's no model {file} here")
        for p in targets:
            p.unlink()
        self.downloads.pop(file, None)
        return [p.name for p in targets]

    def all_downloads(self) -> list[ModelDownload]:
        return list(self.downloads.values())


def _get(url: str, part: Path, headers: dict, progress, on_total=None) -> int:
    """Download `url` to `part`, resuming with a Range request whenever the connection drops: Hugging Face's CDN
    can close a long download early without an error. Returns the size once every byte the server announced has
    arrived; `progress(bytes so far)` as it goes."""
    total: int | None = None
    for attempt in range(DOWNLOAD_ATTEMPTS):
        have = part.stat().st_size if part.exists() else 0
        if total is not None and have >= total:
            break
        h = {**headers, **({"Range": f"bytes={have}-"} if have else {})}
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=60) as r:
                if have and r.status != 206:
                    have = 0                       # the server ignored the range: start over
                length = int(r.headers.get("Content-Length") or 0)
                if length and (total is None or not have):
                    total = length + have
                    if on_total:
                        on_total(total)
                with part.open("ab" if have else "wb") as f:
                    done = have
                    while chunk := r.read(4 << 20):
                        f.write(chunk)
                        done += len(chunk)
                        progress(done)
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            if isinstance(e, urllib.error.HTTPError) and e.code in (401, 403, 404):
                raise                              # no point retrying
            time.sleep(min(60, 2 ** attempt))
            continue
        if total is None:                          # no length to check against: trust a clean end
            break
        if part.stat().st_size >= total:
            break
        time.sleep(min(60, 2 ** attempt))         # ended early: resume from where it stopped
    size = part.stat().st_size if part.exists() else 0
    if total is not None and size < total:
        raise OSError(f"the download stopped at {size / 2**30:.2f} of {total / 2**30:.2f} GB after "
                      f"{DOWNLOAD_ATTEMPTS} attempts; ask again to resume")
    return size


def hf_token(url: str = "https://huggingface.co/") -> str | None:
    """The node's Hugging Face token, for huggingface.co URLs only."""
    if not url.startswith("https://huggingface.co/"):
        return None
    try:
        return HF_TOKEN_FILE.read_text().strip() or None
    except OSError:
        return None


def repo_files(repo: str, rev: str, token: str | None) -> list[tuple[str, int]]:
    """(path, bytes) of what a diffusers pipeline needs from a Hugging Face repo: model_index.json and the folders
    it names as components. Skipped: the single-file copy some repos keep at the top, sample images, and weights in
    other formats (or fp16 variants) where the folder has the plain .safetensors."""
    headers = {"User-Agent": "duet-agent", **({"Authorization": f"Bearer {token}"} if token else {})}
    def get(u: str):
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers=headers), timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                # Hugging Face answers 401 for a repo that doesn't exist, too.
                raise ValueError(f"Hugging Face won't give out {repo}: check the name, or if it's gated, accept its "
                                 "licence on huggingface.co and store your token on this node (scripts/deploy.sh hf-token)") from e
            if e.code == 404:
                raise ValueError(f"there's no Hugging Face repo {repo} (or revision {rev})") from e
            raise
    tree = get(f"https://huggingface.co/api/models/{repo}/tree/{rev}?recursive=true")
    files = {f["path"]: int(f.get("size") or (f.get("lfs") or {}).get("size") or 0) for f in tree if f.get("type") == "file"}
    if "model_index.json" not in files:
        raise ValueError(f"{repo} isn't a diffusers pipeline (it has no model_index.json); "
                         "give the address of its .safetensors file instead")
    index = get(f"https://huggingface.co/{repo}/resolve/{rev}/model_index.json")
    parts = {k for k, v in index.items() if isinstance(v, list) and v and v[0]}
    chosen = []
    for path, size in files.items():
        top = path.split("/", 1)[0]
        if path != "model_index.json" and ("/" not in path or top not in parts):
            continue
        p = Path(path)
        if p.suffix in WEIGHT_SUFFIXES:
            siblings = [q for q in files if q.startswith(top + "/") and Path(q).parent == p.parent]
            plain = [q for q in siblings if q.endswith(".safetensors") and ".fp16." not in q and ".fp32." not in q]
            if p.suffix != ".safetensors" and any(q.endswith(".safetensors") for q in siblings):
                continue                           # another format of weights the folder has as safetensors
            if (".fp16." in p.name or ".fp32." in p.name) and plain:
                continue
        chosen.append((path, size))
    return sorted(chosen)


# llama.cpp renamed rpc-server to ggml-rpc-server in its 0.7 builds.
TOOL_NAMES = {"rpc-server": ("rpc-server", "ggml-rpc-server")}
# Recent builds also ship one `llama` binary whose `llama serve` takes llama-server's flags; use it when
# llama-server itself is missing (forge's Windows install has llama.exe but no llama-server.exe).
SUBCOMMANDS = {"llama-server": (("llama", "serve"),)}


# Diffuse's image server runs from its own environment (deploy.sh diffuse): PyTorch is too big for the agent's.
DIFFUSE_PYTHON = Path.home() / "nexus-diffuse" / ".venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")


def tool_argv(name: str) -> list[str] | None:
    """How to run a llama.cpp tool: ~/.duet/bin/llama.cpp (deploy.sh llama) first, then PATH and Homebrew. The
    image server is the diffuse environment's Python."""
    if name == "nexus-diffuse":
        return [str(DIFFUSE_PYTHON), "-m", "nexus_cluster.diffuse"] if DIFFUSE_PYTHON.exists() else None
    for alias in TOOL_NAMES.get(name, (name,)):
        if found := _find_one(alias):
            return [found]
    for binary, sub in SUBCOMMANDS.get(name, ()):
        if found := _find_one(binary):
            return [found, sub]
    return None


def find_tool(name: str) -> str | None:
    argv = tool_argv(name)
    return " ".join(argv) if argv else None


def _find_one(name: str) -> str | None:
    try:
        return _look_for(name)
    except OSError:                                  # a folder this process may not read (Windows ACLs)
        return shutil.which(name)


def _look_for(name: str) -> str | None:
    exe = name + (".exe" if WINDOWS else "")
    base = Path.home() / ".duet" / "bin" / "llama.cpp"
    for c in (base / exe, base / "build" / "bin" / exe, base / "bin" / exe):
        if c.exists():
            return str(c)
    if base.is_dir():                                # release zips have changed their layout over time
        found = next(base.rglob(exe), None)
        if found:
            return str(found)
    found = shutil.which(name)
    if found:
        return found
    for c in (Path("/opt/homebrew/bin") / name, Path("/usr/local/bin") / name):
        if c.exists():
            return str(c)
    return None

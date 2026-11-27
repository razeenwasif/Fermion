"""Models from Ollama's library (ollama.com/library), for Download a model in Nexus's Inference tab.

Ollama's registry keeps a model's weights as one layer of its manifest, and that layer is a plain GGUF file, so
llama.cpp can serve it as is. `ollama:qwen3:8b` resolves to that blob's URL, a file name for it, and the sha256 the
registry names it by, which the download is checked against.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass

REGISTRY = "https://registry.ollama.ai/v2"
MANIFEST = "application/vnd.docker.distribution.manifest.v2+json"
MODEL_LAYER = "application/vnd.ollama.image.model"
PREFIX = "ollama:"
# qwen3 · qwen3:8b · library/qwen3:8b · someone/model:tag · https://ollama.com/library/qwen3:8b
NAME = re.compile(r"^(?:(?:https?://)?(?:www\.)?ollama\.com/)?(?:(?P<ns>[a-z0-9][a-z0-9._-]*)/)?"
                  r"(?P<model>[a-z0-9][a-z0-9._-]*)(?::(?P<tag>[A-Za-z0-9][A-Za-z0-9._-]*))?$")


@dataclass
class OllamaModel:
    ref: str            # namespace/model:tag
    url: str            # the GGUF blob
    file: str           # what it is saved as
    sha256: str
    size: int


def parse(ref: str) -> tuple[str, str, str]:
    """(namespace, model, tag) for an Ollama model name."""
    m = NAME.match(ref.strip().removeprefix(PREFIX).strip())
    if not m:
        raise ValueError(f"{ref!r} isn't an Ollama model name: use one like qwen3:8b, from ollama.com/library.")
    return m["ns"] or "library", m["model"], m["tag"] or "latest"


def resolve(ref: str, timeout: float = 30) -> OllamaModel:
    ns, model, tag = parse(ref)
    req = urllib.request.Request(f"{REGISTRY}/{ns}/{model}/manifests/{tag}", headers={"Accept": MANIFEST, "User-Agent": "duet-agent"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            manifest = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise ValueError(f"Ollama has no {model}:{tag}. Check the name and tag on ollama.com/library/{model}.") from None
        raise ValueError(f"Ollama's registry answered {e.code} for {model}:{tag}.") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ValueError(f"Couldn't reach Ollama's registry: {e}") from None
    layer = next((l for l in manifest.get("layers", []) if l.get("mediaType") == MODEL_LAYER), None)
    digest = str((layer or {}).get("digest") or "")
    if not digest.startswith("sha256:"):
        raise ValueError(f"{model}:{tag} on Ollama has no model weights to download.")
    stem = f"{model}-{tag}" if ns == "library" else f"{ns}-{model}-{tag}"
    file = re.sub(r"[^A-Za-z0-9._-]", "-", stem) + ".gguf"
    return OllamaModel(ref=f"{ns}/{model}:{tag}", url=f"{REGISTRY}/{ns}/{model}/blobs/{digest}", file=file,
                       sha256=digest.removeprefix("sha256:"), size=int(layer.get("size") or 0))

"""Magic prompt for Ideogram 4 (docs/PHASE5.md, N1). Ideogram 4 was trained on structured JSON captions only; given a
plain sentence it often draws its own "Image blocked by safety filter" card instead. So a graph sent to /img/v1/runs
that encodes a plain prompt for an Ideogram 4 checkpoint has that prompt expanded into a caption on its way through
the gateway, as Ideogram's own tools do:

  1. Ideogram's hosted magic-prompt API (free), with your Ideogram key: ~/.nexus/ideogram-key on the coordinator
     (scripts/deploy.sh ideogram-key). The key never leaves the coordinator.
  2. Otherwise, or when that fails, the model served on the cluster, with Ideogram's open-source system prompt
     (magic_prompt_v1.txt, from github.com/ideogram-oss/ideogram4, Apache 2.0: magic_prompt_v1.LICENSE.md).

A prompt that is already JSON goes through as it is. Each expansion is remembered by prompt and aspect ratio, so the
same prompt and seed give the same image; the caption used is in the PNG's graph.
"""
from __future__ import annotations

import json
import logging
import math
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from .gateway import Gateway

log = logging.getLogger("nexus.magic_prompt")

IDEOGRAM_URL = "https://api.ideogram.ai/v1/ideogram-v4/magic-prompt"
SYSTEM_PROMPT = Path(__file__).with_name("magic_prompt_v1.txt")
REMEMBERED = 500                                 # expansions kept on disk
FAMILIES_FOR_S = 60                              # how long the image server's checkpoint families are trusted

# The order the model was trained on (Ideogram's CaptionVerifier); the hosted API can answer in another.
STYLE_PHOTO = ("aesthetics", "lighting", "photo", "medium", "color_palette")
STYLE_ART = ("aesthetics", "lighting", "medium", "art_style", "color_palette")
ELEMENT_OBJ = ("type", "bbox", "desc", "color_palette")
ELEMENT_TEXT = ("type", "bbox", "text", "desc", "color_palette")
TOP = ("high_level_description", "style_description", "compositional_deconstruction")


class MagicPromptError(Exception):
    """No way to expand a prompt: no Ideogram key and nothing served on the cluster (or both failed)."""


def aspect_ratio(width: int, height: int) -> str:
    g = math.gcd(width, height) or 1
    return f"{width // g}:{height // g}"


def _ordered(d: dict, order: tuple[str, ...]) -> dict:
    return {k: d[k] for k in (*[k for k in order if k in d], *[k for k in d if k not in order])}


def tidy(caption: dict) -> dict:
    """As Ideogram's tools do: drop the aspect ratio and the elements' boxes, and put keys in the trained order."""
    caption = dict(caption)
    caption.pop("aspect_ratio", None)
    sd = caption.get("style_description")
    if isinstance(sd, dict):
        caption["style_description"] = _ordered(sd, STYLE_PHOTO if "photo" in sd and "art_style" not in sd else STYLE_ART)
    cd = caption.get("compositional_deconstruction")
    if isinstance(cd, dict):
        cd = _ordered(cd, ("background", "elements"))
        if isinstance(cd.get("elements"), list):
            cd["elements"] = [_ordered({k: v for k, v in e.items() if k != "bbox"}, ELEMENT_TEXT if e.get("type") == "text" else ELEMENT_OBJ)
                              if isinstance(e, dict) else e for e in cd["elements"]]
        caption["compositional_deconstruction"] = cd
    return _ordered(caption, TOP)


def parse_caption(text: str) -> dict:
    """The JSON object in a model's answer (fences, or words around it, are ignored)."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in the answer")
    caption = json.loads(text[start:end + 1])
    if not isinstance(caption, dict) or not isinstance(caption.get("compositional_deconstruction"), dict):
        raise ValueError("the answer isn't an Ideogram caption (no compositional_deconstruction)")
    return caption


def system_messages(prompt: str, aspect: str) -> list[dict[str, str]]:
    """Ideogram's system prompt file: its [SYSTEM] block, and its [USER] template filled in."""
    sections: dict[str, list[str]] = {}
    current = None
    for line in SYSTEM_PROMPT.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if re.fullmatch(r"\[[A-Z]+\]", s):
            current = s[1:-1].lower()
            sections[current] = []
        elif current:
            sections[current].append(line)
    user = "\n".join(sections.get("user", ["TARGET IMAGE ASPECT RATIO: {{aspect_ratio}} (width:height).\n\n{{original_prompt}}"])).strip()
    user = user.replace("{{aspect_ratio}}", aspect)
    user = user.replace("{{original_prompt}}", prompt) if "{{original_prompt}}" in user else f"{user}\n\n{prompt}"
    return [{"role": "system", "content": "\n".join(sections["system"]).strip()}, {"role": "user", "content": user}]


class MagicPrompt:
    def __init__(self, gateway: Gateway, data_dir: Path, key_file: Path | None = None) -> None:
        self.gateway = gateway
        self.key_file = key_file or Path.home() / ".nexus" / "ideogram-key"
        self.memory_file = data_dir / "magic-prompts.json"
        try:
            self.memory: dict[str, dict[str, str]] = json.loads(self.memory_file.read_text())
        except (OSError, ValueError):
            self.memory = {}
        self._families: tuple[float, dict[str, str]] = (0.0, {})

    def ideogram_key(self) -> str | None:
        try:
            return self.key_file.read_text().strip() or None
        except OSError:
            return None

    def state(self) -> dict[str, Any]:
        """For the Inference tab: which way prompts would be expanded now."""
        loc = self.gateway.local()
        return {"ideogram_key": self.ideogram_key() is not None, "fallback": loc[0] if loc else None}

    # ── one prompt ────────────────────────────────────────────────────────
    async def expand(self, prompt: str, aspect: str) -> tuple[str, str]:
        """(caption JSON, "remembered" | "ideogram" | "cluster")."""
        k = f"{aspect}\n{prompt}"
        if k in self.memory:
            return self.memory[k]["caption"], "remembered"
        errors = []
        caption = via = None
        if key := self.ideogram_key():
            try:
                caption, via = await self._ideogram(prompt, aspect, key), "ideogram"
            except (httpx.HTTPError, ValueError) as e:
                errors.append(f"Ideogram's magic prompt: {e}")
                log.warning("Ideogram magic prompt failed: %s", e)
        if caption is None:
            if self.gateway.local() is None:
                errors.append("nothing is served on the cluster to fall back to")
            else:
                try:
                    caption, via = await self._cluster(prompt, aspect), "cluster"
                except (httpx.HTTPError, ValueError) as e:
                    errors.append(f"the cluster's model: {e}")
        if caption is None:
            if not self.ideogram_key():
                errors.insert(0, "no Ideogram key on the coordinator (scripts/deploy.sh ideogram-key)")
            raise MagicPromptError("Ideogram 4 needs a JSON caption, and this prompt couldn't be expanded into one: "
                                   + "; ".join(errors) + ". Write the caption as JSON, or fix one of these.")
        text = json.dumps(tidy(caption), ensure_ascii=False, separators=(",", ":"))
        self.memory[k] = {"caption": text, "via": via}
        while len(self.memory) > REMEMBERED:
            self.memory.pop(next(iter(self.memory)))
        try:
            self.memory_file.write_text(json.dumps(self.memory))
        except OSError:
            pass
        return text, via

    async def _ideogram(self, prompt: str, aspect: str, key: str) -> dict:
        r = await self.gateway.client.post(IDEOGRAM_URL, headers={"Api-Key": key},
                                           json={"text_prompt": prompt, "aspect_ratio": aspect.replace(":", "x")}, timeout=120)
        r.raise_for_status()
        caption = r.json().get("json_prompt")
        if not isinstance(caption, dict):
            raise ValueError("no json_prompt in Ideogram's answer")
        return caption

    async def _cluster(self, prompt: str, aspect: str) -> dict:
        model, base, api_key = self.gateway.local()
        last: Exception | None = None
        for _ in range(2):                       # a small model sometimes wraps or breaks its JSON: one more try
            r = await self.gateway.client.post(f"{base}/chat/completions", timeout=300,
                                               headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
                                               json={"model": model, "messages": system_messages(prompt, aspect),
                                                     "temperature": 0.7, "max_tokens": 4096})
            r.raise_for_status()
            try:
                return parse_caption(r.json()["choices"][0]["message"].get("content") or "")
            except (ValueError, KeyError, IndexError) as e:
                last = e
        raise ValueError(f"{model} didn't answer with a caption ({last})")

    # ── a whole graph ─────────────────────────────────────────────────────
    async def families(self, fetch) -> dict[str, str]:
        """Checkpoint name → family, from the image server's /models (`fetch` gets it), kept a minute."""
        import time
        when, fams = self._families
        if time.monotonic() - when < FAMILIES_FOR_S:
            return fams
        listing = await fetch()
        fams = {m["name"]: m.get("family") or "" for m in listing.get("checkpoints", [])}
        self._families = (time.monotonic(), fams)
        return fams

    async def expand_graph(self, body: dict, families: dict[str, str]) -> list[dict[str, str]]:
        """Expand, in place, the plain prompts of TextEncode nodes fed by an Ideogram 4 checkpoint. Returns what was
        done, one {node, via} each."""
        graph = body.get("graph") if isinstance(body, dict) else None
        if not isinstance(graph, dict):
            return []
        nodes = {str(n.get("id")): n for n in graph.get("nodes", []) if isinstance(n, dict)}
        into: dict[str, str] = {}                # "node:input" → "node:output" it comes from
        for link in graph.get("links", []):
            if isinstance(link, dict) and isinstance(link.get("to"), str) and isinstance(link.get("from"), str):
                into[link["to"]] = link["from"]

        def source(node_id: str, inp: str) -> dict | None:
            src = into.get(f"{node_id}:{inp}")
            return nodes.get(src.split(":")[0]) if src else None

        def checkpoint_of(node_id: str) -> str | None:
            n = source(node_id, "clip")
            for _ in range(32):                  # through any LoadLoRA nodes
                if n is None:
                    return None
                if n.get("type") == "LoadCheckpoint":
                    return (n.get("values") or {}).get("checkpoint")
                if n.get("type") != "LoadLoRA":
                    return None
                n = source(str(n.get("id")), "clip") or source(str(n.get("id")), "model")
            return None

        def size_for(node_id: str) -> str:
            for to, frm in into.items():
                if frm == f"{node_id}:conditioning" and to.endswith((":positive", ":negative")):
                    latent = source(to.split(":")[0], "latent")
                    if latent and latent.get("type") == "EmptyLatent":
                        v = latent.get("values") or {}
                        try:
                            return aspect_ratio(int(v["width"]), int(v["height"]))
                        except (KeyError, TypeError, ValueError):
                            pass
            return "1:1"

        done = []
        for nid, n in nodes.items():
            values = n.get("values") or {}
            text = values.get("text")
            if n.get("type") != "TextEncode" or not isinstance(text, str) or not text.strip() or text.lstrip().startswith("{"):
                continue
            if families.get(checkpoint_of(nid) or "") != "ideogram4":
                continue
            values["text"], via = await self.expand(text.strip(), size_for(nid))
            n["values"] = values
            done.append({"node": nid, "via": via})
        return done

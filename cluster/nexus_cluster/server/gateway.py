"""One OpenAI-compatible endpoint for every model (docs/PHASE5.md, 5e): http://<coordinator>:7420/llm/v1.

A request's `model` decides where it goes:
  the model served on the cluster (its id, e.g. Qwen3-8B-Q4_K_M)          → that llama-server, with the serve's own key
  an OpenRouter model you added (e.g. nvidia/nemotron-3-ultra-550b-a55b:free) → openrouter.ai, with your key
The endpoint has a key of its own (`gateway-key` in the coordinator's data dir) that stays the same across serves, so a
tool like OpenCode is set up once. Your OpenRouter key is read from ~/.nexus/openrouter-key on the coordinator
(scripts/deploy.sh openrouter-key) and never leaves it: it is not in Firestore and the app never sees it.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from .inference import Inference

log = logging.getLogger("nexus.gateway")

PATH = "/llm/v1"
OPENROUTER = "https://openrouter.ai/api/v1"
SITE_URL = os.environ.get("NEXUS_SITE_URL", "https://nexus.local")      # OpenRouter app attribution URL
DEFAULT_REMOTE = ["nvidia/nemotron-3-ultra-550b-a55b:free"]
ACCOUNT_EVERY_S = 600                           # how often to ask OpenRouter about the key and the models
FREE_DAILY = 50                                 # free models' daily requests on a key without credit (reported)
CREDITED_DAILY = 1000                           # … and with some credit bought


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class Gateway:
    def __init__(self, inference: Inference, data_dir: Path, openrouter_key_file: Path | None = None,
                 client: httpx.AsyncClient | None = None) -> None:
        self.inference = inference
        self.state_file = data_dir / "gateway.json"
        self.key = self._own_key(data_dir / "gateway-key")
        self.key_file = openrouter_key_file or Path.home() / ".nexus" / "openrouter-key"
        self.client = client or httpx.AsyncClient(timeout=httpx.Timeout(600, connect=10))
        self.lock = threading.Lock()
        saved = self._load()
        self.remote: list[str] = saved.get("remote", list(DEFAULT_REMOTE))
        self.usage: dict[str, dict[str, int]] = saved.get("usage", {})
        self.account: dict[str, Any] | None = None    # what OpenRouter says about the key
        self.account_error: str | None = None
        self.catalog: dict[str, dict[str, Any]] = {}  # OpenRouter's models: id → name, context
        self._checked = (0.0, 0.0)                    # (when, the key file's mtime then)

    # ── state on disk ─────────────────────────────────────────────────────
    @staticmethod
    def _own_key(path: Path) -> str:
        if path.exists() and path.read_text().strip():
            return path.read_text().strip()
        key = "nx-" + secrets.token_urlsafe(24)
        path.write_text(key)
        os.chmod(path, 0o600)
        return key

    def _load(self) -> dict[str, Any]:
        try:
            return json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        today = _today()
        self.usage = {d: v for d, v in self.usage.items() if d >= today}   # only today's counts matter
        self.state_file.write_text(json.dumps({"remote": self.remote, "usage": self.usage}, indent=1))

    def openrouter_key(self) -> str | None:
        try:
            return self.key_file.read_text().strip() or None
        except OSError:
            return None

    # ── what a model name means ───────────────────────────────────────────
    def local(self) -> tuple[str, str, str] | None:
        """(model id, base URL, key) of the model being served on the cluster, once its server is running."""
        inf = self.inference
        head = next((j for j in inf._serving_jobs() if j.tool == "llama-server" and j.status == "running"), None)
        st = inf.cluster.nodes.get(head.pin_node or "") if head else None
        if head is None or st is None:
            return None
        from .inference import LLAMA_PORT
        return head.meta.get("model", ""), f"http://{inf.reach_host(st)}:{LLAMA_PORT}/v1", head.meta.get("api_key", "")

    def route(self, model: str) -> tuple[str, str, dict[str, str]] | None:
        """("cluster" | "openrouter", base URL, headers) for a model name, or None when nothing serves it."""
        loc = self.local()
        if loc and model == loc[0]:
            return "cluster", loc[1], {"Authorization": f"Bearer {loc[2]}"} if loc[2] else {}
        if model in self.remote:
            key = self.openrouter_key()
            return "openrouter", OPENROUTER, ({"Authorization": f"Bearer {key}", "HTTP-Referer": SITE_URL, "X-Title": "Nexus"}
                                              if key else {})
        return None

    def models(self) -> list[dict[str, Any]]:
        out = []
        loc = self.local()
        if loc:
            out.append({"id": loc[0], "object": "model", "owned_by": "nexus"})
        out += [{"id": m, "object": "model", "owned_by": "openrouter"} for m in self.remote]
        return out

    # ── changes from the app ──────────────────────────────────────────────
    def add(self, model: str) -> None:
        model = model.strip()
        if not model or "/" not in model or len(model) > 200:
            raise ValueError("An OpenRouter model id looks like nvidia/nemotron-3-ultra-550b-a55b:free.")
        if self.catalog and model not in self.catalog:
            raise ValueError(f"OpenRouter has no model {model}. Copy its id from the model's page on openrouter.ai.")
        with self.lock:
            if model not in self.remote:
                self.remote.append(model)
                self._save()

    def remove(self, model: str) -> None:
        with self.lock:
            if model in self.remote:
                self.remote.remove(model)
                self._save()

    def count(self, model: str) -> None:
        with self.lock:
            day = self.usage.setdefault(_today(), {})
            day[model] = day.get(model, 0) + 1
            self._save()

    # ── OpenRouter: the key's tier, the models' names ─────────────────────
    async def refresh(self, force: bool = False) -> None:
        try:
            mtime = self.key_file.stat().st_mtime
        except OSError:
            mtime = 0.0
        when, seen = self._checked
        if not force and time.time() - when < ACCOUNT_EVERY_S and mtime == seen:
            return
        self._checked = (time.time(), mtime)
        try:
            r = await self.client.get(f"{OPENROUTER}/models", timeout=20)
            if r.status_code == 200:
                self.catalog = {m["id"]: {"name": m.get("name") or m["id"], "context": m.get("context_length")}
                                for m in r.json().get("data", []) if isinstance(m, dict) and m.get("id")}
        except (httpx.HTTPError, ValueError) as e:
            log.warning("OpenRouter's model list: %s", e)
        key = self.openrouter_key()
        if not key:
            self.account, self.account_error = None, None
            return
        try:
            r = await self.client.get(f"{OPENROUTER}/key", headers={"Authorization": f"Bearer {key}"}, timeout=20)
            if r.status_code == 200:
                self.account, self.account_error = r.json().get("data") or {}, None
            elif r.status_code in (401, 403):
                self.account, self.account_error = None, "OpenRouter doesn't accept the key. Store a new one."
            else:
                self.account_error = f"OpenRouter answered {r.status_code}."
        except (httpx.HTTPError, ValueError) as e:
            self.account_error = f"Couldn't reach OpenRouter: {e}"

    def daily_limit(self) -> int | None:
        free = (self.account or {}).get("is_free_tier")
        return FREE_DAILY if free is True else CREDITED_DAILY if free is False else None

    def state(self) -> dict[str, Any]:
        """For /inference/state: the endpoint's key, OpenRouter's status and each model's use today (never your key)."""
        today = self.usage.get(_today(), {})
        loc = self.local()
        return {
            "path": PATH, "key": self.key, "cluster_model": loc[0] if loc else None,
            "openrouter": {"connected": self.account is not None, "error": self.account_error,
                           "has_key": self.openrouter_key() is not None, "daily_limit": self.daily_limit()},
            "remote": [{"id": m, "name": self.catalog.get(m, {}).get("name") or m, "context": self.catalog.get(m, {}).get("context"),
                        "today": today.get(m, 0), "free": m.endswith(":free")} for m in self.remote],
        }

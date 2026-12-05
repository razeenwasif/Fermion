"""Plugin discovery and protocol interfaces for Fermion Core -> Fermion-Pro extensions."""
from __future__ import annotations

import importlib.metadata
import inspect
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Protocol

if TYPE_CHECKING:
    from .server.app import Cluster
    from .server.config import ClusterConfig
    from .server.gateway import Gateway
    from .server.images import Images
    from .server.inference import Inference
    from .server.jobs import Scheduler
    from .server.local_store import LocalUIStore
    from .server.revive import Reviver
    from .server.track import Tracking

log = logging.getLogger("nexus.plugins")

PLUGIN_GROUPS = (
    "nexus_cluster.relays",
    "nexus_cluster.auth",
    "nexus_cluster.notifiers",
    "nexus_cluster.storage",
)

CORE_REPO = "Fermion"
PRO_REPO = "Fermion-Pro"


@dataclass
class AuthIdentity:
    user_id: str
    role: str
    tenant_id: str | None = None
    email: str | None = None


@dataclass
class PluginContext:
    cfg: ClusterConfig
    cluster: Cluster
    scheduler: Scheduler
    inference: Inference
    gateway: Gateway | None
    images: Images | None
    tracking: Tracking | None
    local_store: LocalUIStore
    reviver: Reviver
    data_dir: Path
    public_url: str
    port: int


class RelayPlugin(Protocol):
    name: str

    def create(self, ctx: PluginContext) -> Any: ...


class AuthPlugin(Protocol):
    name: str

    def authenticate(self, headers: Mapping[str, str], cookies: Mapping[str, str]) -> AuthIdentity | None: ...

    def authorize(self, identity: AuthIdentity, action: str, resource: str = "") -> bool: ...


class NotifierPlugin(Protocol):
    name: str

    async def send(self, note: dict[str, Any]) -> None: ...


class StoragePlugin(Protocol):
    name: str

    async def upload_artifact(self, name: str, version: int, path: Path) -> str | None: ...

    async def download_url(self, name: str, version: int) -> str | None: ...


@dataclass
class LoadedPlugins:
    relays: list[Any] = field(default_factory=list)
    auth: list[Any] = field(default_factory=list)
    notifiers: list[Any] = field(default_factory=list)
    storage: list[Any] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def capabilities(self, *, bridge_enabled: bool = False, ui_enabled: bool = False) -> dict[str, Any]:
        is_pro = bool(self.relays or self.auth or self.notifiers or self.storage)
        features: dict[str, bool] = {
            "direct_ui": ui_enabled,
            "firebase_bridge": bridge_enabled,
            "cloud_relay": any(
                getattr(r, "name", "") == "cloud" or "relay" in getattr(r, "name", "").lower()
                for r in self.relays
            ),
            "team_rbac": bool(self.auth),
            "cloud_storage": bool(self.storage),
            "pro_notifiers": bool(self.notifiers),
        }
        for group_list in (self.relays, self.auth, self.notifiers, self.storage):
            for plugin in group_list:
                cap_fn = getattr(plugin, "capabilities", None)
                if callable(cap_fn):
                    try:
                        extra = cap_fn()
                        if isinstance(extra, dict):
                            for k, v in extra.items():
                                features[str(k)] = bool(v)
                    except Exception as e:
                        log.warning("plugin capabilities() failed for %s: %s", plugin, e)
        return {
            "edition": "pro" if is_pro else "core",
            "core_repo": CORE_REPO,
            "pro_repo": PRO_REPO,
            "features": features,
            "plugins": {
                "relays": [getattr(p, "name", type(p).__name__) for p in self.relays],
                "auth": [getattr(p, "name", type(p).__name__) for p in self.auth],
                "notifiers": [getattr(p, "name", type(p).__name__) for p in self.notifiers],
                "storage": [getattr(p, "name", type(p).__name__) for p in self.storage],
            },
        }


def _instantiate(obj: Any, ctx: PluginContext, *, is_relay: bool = False) -> Any:
    if is_relay:
        if hasattr(obj, "create") and callable(obj.create):
            target = obj() if inspect.isclass(obj) else obj
            return target.create(ctx)
        if inspect.isclass(obj) or callable(obj):
            try:
                return obj(ctx)
            except TypeError:
                inst = obj()
                if hasattr(inst, "create") and callable(inst.create):
                    return inst.create(ctx)
                return inst
        return obj
    if inspect.isclass(obj):
        try:
            return obj(ctx)
        except TypeError:
            return obj()
    if callable(obj) and not hasattr(obj, "authenticate") and not hasattr(obj, "send") and not hasattr(obj, "upload_artifact"):
        try:
            return obj(ctx)
        except TypeError:
            return obj()
    return obj


def _entry_points_for(group: str) -> list[Any]:
    eps = importlib.metadata.entry_points()
    if hasattr(eps, "select"):
        return list(eps.select(group=group))
    return list(eps.get(group, ()))  # pragma: no cover


def load_plugins(
    ctx: PluginContext,
    *,
    extra_entry_points: Mapping[str, list[Any]] | None = None,
) -> LoadedPlugins:
    """Discover and initialize installed plugins from Python entry_points defensively."""
    loaded = LoadedPlugins()
    buckets = {
        "nexus_cluster.relays": loaded.relays,
        "nexus_cluster.auth": loaded.auth,
        "nexus_cluster.notifiers": loaded.notifiers,
        "nexus_cluster.storage": loaded.storage,
    }
    for group, dest in buckets.items():
        candidates: list[tuple[str, Any]] = []
        for ep in _entry_points_for(group):
            candidates.append((ep.name, ep))
        for item in (extra_entry_points or {}).get(group, ()):
            candidates.append((getattr(item, "name", type(item).__name__), item))

        for ep_name, candidate in candidates:
            try:
                obj = candidate.load() if hasattr(candidate, "load") and callable(candidate.load) else candidate
                inst = _instantiate(obj, ctx, is_relay=(group == "nexus_cluster.relays"))
                if inst is not None:
                    dest.append(inst)
            except Exception as e:
                msg = f"{group}:{ep_name}: {type(e).__name__}: {e}"
                log.warning("failed to load plugin %s", msg)
                loaded.errors.append(msg)
    return loaded

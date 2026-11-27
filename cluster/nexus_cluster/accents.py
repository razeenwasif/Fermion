"""Node colours and names. forge and atlas (the Mac mini, once "mini") keep Duet's copper and lavender; every machine added later takes
the next unused colour in ACCENTS order and keeps it. Pin it with `accent = "…"` in cluster.toml so a
reordered config never repaints a node. NAMES are the suggested names for new machines, in order.

Keep ACCENTS in step with NODE_ACCENTS in src/lib/nodeAccent.ts (tests/test_accents.py checks)."""
from __future__ import annotations

from collections.abc import Iterable

ACCENTS = ("copper", "lavender", "sky", "teal", "rose", "gold", "coral", "pine", "orchid", "sand", "steel", "ruby")
NEUTRAL = "neutral"
NAMES = ("atlas", "studio", "vega", "nova", "kepler", "halo", "ember", "quartz", "drift", "pip")


def next_accent(taken: Iterable[str]) -> str:
    """The first colour nobody uses yet; once all are taken they repeat in order."""
    taken = list(taken)
    free = [a for a in ACCENTS if a not in taken]
    return free[0] if free else ACCENTS[len(taken) % len(ACCENTS)]


def suggest_name(taken: Iterable[str]) -> str:
    """The first suggested name not already a node id; past the list, `node-<n>`."""
    taken = set(taken)
    return next((n for n in NAMES if n not in taken), f"node-{len(taken) + 1}")

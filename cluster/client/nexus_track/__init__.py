"""Backwards-compatibility alias for ``fermion_track``.

Existing cluster jobs and scripts that do ``import nexus_track as wandb`` continue
to work identically; new code should import ``fermion_track``.
"""
from __future__ import annotations

import sys as _sys

import fermion_track as _fermion_track

_sys.modules[__name__] = _fermion_track

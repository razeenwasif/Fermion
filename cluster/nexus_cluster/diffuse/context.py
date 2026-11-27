"""What a node is given besides its inputs: where models and uploads are, and how to report progress, previews and
saved images, and to notice a cancel. No PyTorch here, so the engine imports it freely."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .library import Library


@dataclass
class Ctx:
    library: Library
    progress: Callable[[str, int, int], None] = lambda node, step, steps: None
    preview: Callable[[str, int, bytes], None] = lambda node, step, jpeg: None
    cancelled: Callable[[], bool] = lambda: False
    save: Callable[[str, list, str], list] = lambda node, images, prefix: []   # → [(image id, width, height)]
    node: str = ""
    uploads: Path = field(default_factory=Path)

"""The image model folders on the GPU node, and what family each file is (sd15, sdxl, sd3, flux, flux2, ideogram4), read from
its safetensors header or diffusers config: no PyTorch, no loading."""
from __future__ import annotations

import json
import re
import struct
from dataclasses import dataclass
from pathlib import Path

FOLDERS = {"checkpoints": "checkpoints", "loras": "loras", "vaes": "vae", "upscalers": "upscalers"}   # /models key → folder
SUFFIXES = {".safetensors", ".ckpt", ".pt", ".pth", ".bin"}
FAMILIES = ("sd15", "sdxl", "sd3", "flux", "flux2", "ideogram4")
FLUX2_NAME = re.compile(r"flux[-_.]?2|klein")      # FLUX.2 files share FLUX.1's tensor names
HEADER_MAX = 100 << 20


def safetensors_header(path: Path) -> dict:
    """The tensor table of a .safetensors file: name → {dtype, shape, data_offsets}."""
    with path.open("rb") as f:
        n = struct.unpack("<Q", f.read(8))[0]
        if n > HEADER_MAX:
            raise ValueError("implausible safetensors header")
        header = json.loads(f.read(n))
    header.pop("__metadata__", None)
    return header


def family_of_keys(keys: list[str], shapes: dict[str, list[int]] | None = None, name: str = "") -> str | None:
    """sd15, sdxl, sd3 or flux, from a checkpoint's, LoRA's or VAE's tensor names (both the original and
    diffusers' layouts)."""
    joined = "\n".join(keys)
    if "double_blocks." in joined or "single_transformer_blocks." in joined or "double_stream" in joined:
        return "flux"
    if "joint_blocks." in joined or ("context_block" in joined and "transformer_blocks" in joined):
        return "sd3"
    if ("conditioner.embedders.1" in joined or "add_embedding." in joined or "lora_te2_" in joined
            or "text_encoder_2." in joined or "label_emb." in joined):
        return "sdxl"
    if "cond_stage_model." in joined or "lora_te_" in joined or "lora_unet_" in joined or "model.diffusion_model." in joined:
        return "sd15"
    if shapes is not None:                            # a VAE on its own: 16 latent channels is SD3/FLUX, 4 is SD
        conv = next((s for k, s in shapes.items() if k.endswith("decoder.conv_in.weight")), None)
        if conv and len(conv) == 4:
            if conv[1] == 16:
                return "sd3" if "sd3" in name.lower() else "flux"
            return "sdxl" if "xl" in name.lower() else "sd15"
    return None


def family_of(path: Path) -> str | None:
    if path.is_dir():                                 # a diffusers folder (tests use tiny ones)
        try:
            if not (path / "model_index.json").exists():          # one component, such as a VAE
                cfg = json.loads((path / "config.json").read_text())
                ch = int(cfg.get("latent_channels") or 0)
                if ch == 32 or "Flux2" in cfg.get("_class_name", ""):
                    return "flux2"
                return ("sd3" if "sd3" in path.name.lower() else "flux") if ch == 16 else \
                    ("sdxl" if "xl" in path.name.lower() else "sd15") if ch == 4 else None
            cls = json.loads((path / "model_index.json").read_text()).get("_class_name", "")
        except (OSError, ValueError):
            return None
        return ("ideogram4" if cls.startswith("Ideogram4") else "flux2" if cls.startswith("Flux2") else "flux" if cls.startswith("Flux")
                else "sd3" if "StableDiffusion3" in cls
                else "sdxl" if "XL" in cls else "sd15" if cls.startswith("StableDiffusion") else None)
    if path.suffix != ".safetensors":
        return None
    try:
        header = safetensors_header(path)
    except (OSError, ValueError, struct.error):
        return None
    fam = family_of_keys(list(header), {k: v.get("shape", []) for k, v in header.items()}, path.name)
    return "flux2" if fam == "flux" and FLUX2_NAME.search(path.name.lower()) else fam


@dataclass
class ModelFile:
    name: str
    path: Path
    family: str | None
    bytes: int


class Library:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._families: dict[tuple[str, float, int], str | None] = {}
        for folder in FOLDERS.values():
            (root / folder).mkdir(parents=True, exist_ok=True)

    def files(self, key: str) -> list[ModelFile]:
        folder = self.root / FOLDERS[key]
        out = []
        for p in sorted(folder.iterdir(), key=lambda p: p.name.lower()) if folder.exists() else []:
            if p.name.startswith(".") or p.name.endswith(".part"):
                continue
            if p.is_dir() and not ((p / "model_index.json").exists() or (p / "config.json").exists()):
                continue
            if p.is_file() and p.suffix not in SUFFIXES:
                continue
            st = p.stat()
            size = st.st_size if p.is_file() else sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
            fam_key = (str(p), st.st_mtime, size)
            if fam_key not in self._families:
                self._families[fam_key] = family_of(p) if key != "upscalers" else None
            out.append(ModelFile(p.name, p, self._families[fam_key], size))
        return out

    def find(self, key: str, name: str) -> ModelFile | None:
        return next((m for m in self.files(key) if m.name == name), None)

    def listing(self) -> dict:
        """GET /models: {checkpoints, loras, vaes, upscalers}, each [{name, family, bytes}] (upscalers have no family)."""
        out = {}
        for key in FOLDERS:
            out[key] = [({"name": m.name, "bytes": m.bytes} if key == "upscalers" else
                         {"name": m.name, "family": m.family, "bytes": m.bytes}) for m in self.files(key)]
        return out

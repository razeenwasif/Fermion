"""Shared PyTorch device helpers (CUDA on forge, MPS on mini, CPU everywhere)."""
from __future__ import annotations

from typing import Callable

from .core import Context, Skip, need_module


def torch():
    return need_module("torch")


def devices(ctx: Context, *, include_cpu: bool = True) -> list[str]:
    t = torch()
    found = []
    if t.cuda.is_available():
        found.append("cuda")
    if t.backends.mps.is_available():
        found.append("mps")
    if include_cpu:
        found.append("cpu")
    found = [d for d in found if ctx.wants(d)]
    if not found:
        raise Skip("no matching torch device")
    return found


def accelerators(ctx: Context) -> list[str]:
    devs = devices(ctx, include_cpu=False) if ctx.wants("cuda") or ctx.wants("mps") else []
    if not devs:
        raise Skip("needs a CUDA or MPS GPU")
    return devs


def sync_fn(device: str) -> Callable[[], None]:
    t = torch()
    if device.startswith("cuda"):
        return t.cuda.synchronize
    if device == "mps":
        return t.mps.synchronize
    return lambda: None


def half_dtype(device: str):
    t = torch()
    if device == "cuda":
        return t.bfloat16 if t.cuda.is_bf16_supported() else t.float16
    if device == "mps":
        return t.float16
    return t.float32


def free_memory(device: str) -> None:
    t = torch()
    import gc
    gc.collect()
    if device == "cuda":
        t.cuda.empty_cache()
    elif device == "mps":
        t.mps.empty_cache()

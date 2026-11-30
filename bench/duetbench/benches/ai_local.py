"""Small models & local app intelligence.

On mini the interesting comparison is Core ML compute units: CPU vs GPU vs the Neural Engine (ANE).
The ANE is only reachable through Core ML, so `ai.coreml_*` benches are the ANE tests. forge runs the
same models through PyTorch on CUDA; both run them on CPU; mini also runs them on MPS and MLX.
"""
from __future__ import annotations

import json
import os
import sys

from ..core import Context, Skip, bench, measure, need_module, need_tool, run
from .. import torchutil

COREML_UNITS = ["CPU_ONLY", "CPU_AND_GPU", "CPU_AND_NE", "ALL"]


def _vision_models(ctx: Context):
    tv = need_module("torchvision")
    names = ["mobilenet_v3_large"] if ctx.quick else ["mobilenet_v3_large", "resnet50"]
    return [(n, getattr(tv.models, n)(weights=None).eval()) for n in names]


@bench("ai.vision_cnn", "Image classifiers (MobileNetV3, ResNet-50) on CPU / MPS / CUDA", modules=["torch", "torchvision"])
def vision_cnn(ctx: Context) -> None:
    torch = torchutil.torch()
    batch = ctx.size(32, 8)
    for name, model in _vision_models(ctx):
        for dev in torchutil.devices(ctx):
            m = model.to(dev)
            sync = torchutil.sync_fn(dev)
            dtypes = [torch.float32] + ([torchutil.half_dtype(dev)] if dev != "cpu" else [])
            for dtype in dtypes:
                tag = "fp32" if dtype == torch.float32 else "fp16"
                mm = m.to(dtype)
                x1 = torch.randn(1, 3, 224, 224, device=dev, dtype=dtype)
                xb = torch.randn(batch, 3, 224, 224, device=dev, dtype=dtype)
                with torch.inference_mode():
                    lat = measure(lambda: mm(x1), warmup=3, repeats=ctx.size(30, 8), sync=sync)
                    thr = measure(lambda: mm(xb), warmup=1, repeats=ctx.repeats, sync=sync)
                ctx.record(f"{name}_{tag}_b1_latency", lat.median * 1e3, "ms", higher=False, device=dev)
                ctx.record(f"{name}_{tag}_b{batch}_throughput", batch / thr.median, "img/s", higher=True, device=dev)
            model = m.to("cpu").float()
            torchutil.free_memory(dev)


def _coreml_convert(ctx: Context, name: str, module, example, input_name: str = "x"):
    """Trace + convert to an fp16 ML Program, cached under .cache/coreml."""
    torch = torchutil.torch()  # import torch before coremltools: the reverse order segfaults
    ct = need_module("coremltools")
    path = ctx.cache("coreml") / f"{name}.mlpackage"
    if not path.exists():
        ctx.log(f"converting {name} to Core ML (one-off)")
        with torch.no_grad():
            traced = torch.jit.trace(module.eval(), example)
        mlmodel = ct.convert(traced, inputs=[ct.TensorType(name=input_name, shape=example.shape)],
                             convert_to="mlprogram", compute_precision=ct.precision.FLOAT16,
                             minimum_deployment_target=ct.target.macOS14)
        mlmodel.save(str(path))
    return path


def _coreml_latency(ctx: Context, name: str, path, feed) -> None:
    torchutil.torch()
    ct = need_module("coremltools")
    for unit in COREML_UNITS:
        model = ct.models.MLModel(str(path), compute_units=getattr(ct.ComputeUnit, unit))
        lat = measure(lambda: model.predict(feed), warmup=5, repeats=ctx.size(50, 10))
        ctx.record(f"{name}_b1_latency", lat.median * 1e3, "ms", higher=False, device=f"coreml:{unit.lower()}")


@bench("ai.coreml_vision", "Core ML vision models across CPU / GPU / Neural Engine", modules=["torch", "torchvision", "coremltools"])
def coreml_vision(ctx: Context) -> None:
    if sys.platform != "darwin":
        raise Skip("Core ML runs on macOS only")
    torch = torchutil.torch()
    import numpy as np
    for name, model in _vision_models(ctx):
        example = torch.randn(1, 3, 224, 224)
        path = _coreml_convert(ctx, name, model, example)
        _coreml_latency(ctx, name, path, {"x": np.random.rand(1, 3, 224, 224).astype(np.float32)})


def _encoder_cfg(ctx: Context) -> dict:
    return dict(layers=ctx.size(12, 4), d=768, heads=12, ff=3072)


@bench("ai.text_encoder", "BERT-base-sized text encoder: latency and sentences/s", modules=["torch"])
def text_encoder(ctx: Context) -> None:
    torch = torchutil.torch()
    from ..models import MiniEncoder
    cfg, seq, batch = _encoder_cfg(ctx), 128, ctx.size(32, 8)
    model = MiniEncoder(**cfg).eval()
    for dev in torchutil.devices(ctx):
        sync = torchutil.sync_fn(dev)
        for dtype in [torch.float32] + ([torchutil.half_dtype(dev)] if dev != "cpu" else []):
            tag = "fp32" if dtype == torch.float32 else "fp16"
            m = model.to(dev, dtype)
            x1 = torch.randn(1, seq, cfg["d"], device=dev, dtype=dtype)
            xb = torch.randn(batch, seq, cfg["d"], device=dev, dtype=dtype)
            with torch.inference_mode():
                lat = measure(lambda: m(x1), warmup=3, repeats=ctx.size(30, 8), sync=sync)
                thr = measure(lambda: m(xb), warmup=1, repeats=ctx.repeats, sync=sync)
            ctx.record(f"encoder_{tag}_seq{seq}_b1_latency", lat.median * 1e3, "ms", higher=False, device=dev)
            ctx.record(f"encoder_{tag}_seq{seq}_throughput", batch / thr.median, "sent/s", higher=True, device=dev)
        model = model.to("cpu", torch.float32)
        torchutil.free_memory(dev)


@bench("ai.coreml_text_encoder", "Core ML text encoder across CPU / GPU / Neural Engine", modules=["torch", "coremltools"])
def coreml_text_encoder(ctx: Context) -> None:
    if sys.platform != "darwin":
        raise Skip("Core ML runs on macOS only")
    torch = torchutil.torch()
    import numpy as np
    from ..models import MiniEncoder
    cfg, seq = _encoder_cfg(ctx), 128
    name = f"encoder_l{cfg['layers']}"
    path = _coreml_convert(ctx, name, MiniEncoder(**cfg), torch.randn(1, seq, cfg["d"]))
    _coreml_latency(ctx, f"encoder_seq{seq}", path, {"x": np.random.rand(1, seq, cfg["d"]).astype(np.float32)})


def _gpt_cfg(ctx: Context) -> dict:
    return dict(layers=ctx.size(12, 4), d=ctx.size(768, 384), heads=ctx.size(12, 6), vocab=32000)


@bench("ai.tiny_llm", "GPT-2-small-sized decoder: prefill and decode tokens/s (PyTorch)", modules=["torch"])
def tiny_llm(ctx: Context) -> None:
    torch = torchutil.torch()
    from ..models import MiniGPT, param_count
    cfg = _gpt_cfg(ctx)
    prompt_len, gen = 128, ctx.size(128, 32)
    model = MiniGPT(**cfg).eval()
    ctx.note("params_m", round(param_count(model) / 1e6, 1))
    for dev in torchutil.devices(ctx):
        dtype = torchutil.half_dtype(dev)
        m = model.to(dev, dtype)
        sync = torchutil.sync_fn(dev)
        prompt = torch.randint(0, cfg["vocab"], (1, prompt_len), device=dev)
        with torch.inference_mode():
            pre = measure(lambda: m(prompt), warmup=2, repeats=ctx.repeats, sync=sync)
            dec = measure(lambda: m.generate(prompt, gen), warmup=1, repeats=ctx.size(3, 2), sync=sync)
        decode_s = max(dec.median - pre.median, 1e-9)
        ctx.record("prefill_throughput", prompt_len / pre.median, "tok/s", higher=True, device=dev)
        ctx.record("decode_throughput", (gen - 1) / decode_s, "tok/s", higher=True, device=dev)
        model = model.to("cpu", torch.float32)
        torchutil.free_memory(dev)


@bench("ai.mlx_llm", "Same decoder in MLX (Apple GPU): decode tokens/s", modules=["mlx.core", "mlx.nn"])
def mlx_llm(ctx: Context) -> None:
    import time
    mx = need_module("mlx.core")
    nn = need_module("mlx.nn")
    cfg = _gpt_cfg(ctx)
    d, h = cfg["d"], cfg["heads"]

    class Block(nn.Module):
        def __init__(self):
            super().__init__()
            self.ln1, self.ln2 = nn.LayerNorm(d), nn.LayerNorm(d)
            self.qkv = nn.Linear(d, 3 * d, bias=False)
            self.proj = nn.Linear(d, d, bias=False)
            self.fc, self.fc2 = nn.Linear(d, 4 * d, bias=False), nn.Linear(4 * d, d, bias=False)

        def __call__(self, x, cache=None):
            b, s, _ = x.shape
            q, k, v = mx.split(self.qkv(self.ln1(x)), 3, axis=-1)
            q, k, v = (t.reshape(b, s, h, d // h).transpose(0, 2, 1, 3) for t in (q, k, v))
            if cache is not None:
                k = mx.concatenate([cache[0], k], axis=2)
                v = mx.concatenate([cache[1], v], axis=2)
            mask = "causal" if cache is None and s > 1 else None
            y = mx.fast.scaled_dot_product_attention(q, k, v, scale=(d // h) ** -0.5, mask=mask)
            x = x + self.proj(y.transpose(0, 2, 1, 3).reshape(b, s, d))
            return x + self.fc2(nn.gelu(self.fc(self.ln2(x)))), (k, v)

    class GPT(nn.Module):
        def __init__(self):
            super().__init__()
            self.tok, self.pos = nn.Embedding(cfg["vocab"], d), nn.Embedding(1024, d)
            self.blocks = [Block() for _ in range(cfg["layers"])]
            self.ln, self.head = nn.LayerNorm(d), nn.Linear(d, cfg["vocab"], bias=False)

        def __call__(self, idx, caches=None, start=0):
            x = self.tok(idx) + self.pos(mx.arange(start, start + idx.shape[1]))
            new = []
            for i, blk in enumerate(self.blocks):
                x, c = blk(x, None if caches is None else caches[i])
                new.append(c)
            return self.head(self.ln(x[:, -1:])), new

    model = GPT()
    model.set_dtype(mx.float16)
    mx.eval(model.parameters())
    prompt_len, gen = 128, ctx.size(128, 32)
    prompt = mx.random.randint(0, cfg["vocab"], (1, prompt_len))

    def prefill():
        logits, caches = model(prompt)
        mx.eval(logits, caches)
        return logits, caches

    def generate():
        logits, caches = prefill()
        token = mx.argmax(logits, axis=-1)
        for i in range(gen - 1):
            logits, caches = model(token, caches, start=prompt_len + i)
            token = mx.argmax(logits, axis=-1)
            mx.eval(token)

    pre = measure(prefill, warmup=2, repeats=ctx.repeats)
    dec = measure(generate, warmup=1, repeats=ctx.size(3, 2))
    ctx.record("prefill_throughput", prompt_len / pre.median, "tok/s", higher=True, device="mlx")
    ctx.record("decode_throughput", (gen - 1) / max(dec.median - pre.median, 1e-9), "tok/s", higher=True, device="mlx")


@bench("ai.llama_cpp", "Real small LLM via llama-bench (set DUETBENCH_GGUF to a .gguf)", tools=["llama-bench"])
def llama_cpp(ctx: Context) -> None:
    model = os.environ.get("DUETBENCH_GGUF")
    if not model or not os.path.exists(os.path.expanduser(model)):
        raise Skip("set DUETBENCH_GGUF to a small .gguf model (e.g. a 0.5–3B Q4_K_M)")
    _, proc = run(["llama-bench", "-m", os.path.expanduser(model), "-p", "512", "-n", "128",
                   "-r", str(ctx.size(5, 2)), "-ngl", "99", "-o", "json"], timeout=1800)
    rows = json.loads(proc.stdout)
    ctx.note("model", os.path.basename(model))
    for row in rows:
        backend = row.get("backends") or row.get("backend") or "gpu"
        if row.get("n_gen", 0) > 0:
            ctx.record("tg128", row["avg_ts"], "tok/s", higher=True, device=str(backend).lower())
        elif row.get("n_prompt", 0) > 0:
            ctx.record("pp512", row["avg_ts"], "tok/s", higher=True, device=str(backend).lower())

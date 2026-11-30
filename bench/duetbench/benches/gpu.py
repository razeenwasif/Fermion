"""GPU programming & GPU data processing.

Primarily for forge's RTX 4090 (CUDA, Triton, CuPy, cuDF). Every bench that can also runs on mini's GPU
through MPS or MLX, so each metric carries its device: [cuda], [mps], [mlx] or [cpu] baselines.
"""
from __future__ import annotations

import time

from ..core import Context, Skip, bench, measure, need_module
from .. import torchutil


@bench("gpu.matmul", "Dense matmul TFLOPS: fp32, tf32, fp16, bf16", modules=["torch"])
def matmul(ctx: Context) -> None:
    torch = torchutil.torch()
    n = ctx.size(8192, 2048)
    for dev in torchutil.accelerators(ctx):
        sync = torchutil.sync_fn(dev)
        variants = [("fp32", torch.float32, False), ("fp16", torch.float16, False), ("bf16", torch.bfloat16, False)]
        if dev == "cuda":
            variants.insert(1, ("tf32", torch.float32, True))
        for tag, dtype, tf32 in variants:
            try:
                torch.backends.cuda.matmul.allow_tf32 = tf32
                a = torch.randn(n, n, device=dev, dtype=dtype)
                b = torch.randn(n, n, device=dev, dtype=dtype)
                st = measure(lambda: a @ b, warmup=2, repeats=ctx.size(10, 3), sync=sync)
                ctx.record(f"matmul_{tag}_n{n}", 2 * n**3 / st.median / 1e12, "TFLOPS", higher=True, device=dev)
            except (RuntimeError, TypeError) as e:
                ctx.log(f"{dev} {tag} unsupported: {str(e).splitlines()[0]}")
            finally:
                torch.backends.cuda.matmul.allow_tf32 = False
                torchutil.free_memory(dev)


@bench("gpu.bandwidth", "Memory bandwidth: device copy and host→device transfer", modules=["torch"])
def bandwidth(ctx: Context) -> None:
    torch = torchutil.torch()
    nbytes = ctx.size(2**30, 2**27)
    for dev in torchutil.accelerators(ctx):
        sync = torchutil.sync_fn(dev)
        x = torch.empty(nbytes // 4, dtype=torch.float32, device=dev).uniform_()
        y = torch.empty_like(x)
        st = measure(lambda: y.copy_(x), warmup=3, repeats=ctx.size(20, 5), sync=sync)
        ctx.record("device_copy", 2 * nbytes / st.median / 1e9, "GB/s", higher=True, device=dev)
        host = torch.empty(nbytes // 4, dtype=torch.float32).uniform_()
        if dev == "cuda":
            host = host.pin_memory()
        st = measure(lambda: y.copy_(host, non_blocking=True), warmup=2, repeats=ctx.size(10, 3), sync=sync)
        ctx.record("host_to_device", nbytes / st.median / 1e9, "GB/s", higher=True, device=dev)
        st = measure(lambda: host.copy_(y), warmup=2, repeats=ctx.size(10, 3), sync=sync)
        ctx.record("device_to_host", nbytes / st.median / 1e9, "GB/s", higher=True, device=dev)
        del x, y, host
        torchutil.free_memory(dev)


def _triton_softmax():
    import triton
    import triton.language as tl

    @triton.jit
    def softmax_kernel(out_ptr, in_ptr, in_stride, out_stride, n_cols, BLOCK: tl.constexpr):
        row = tl.program_id(0)
        offs = tl.arange(0, BLOCK)
        mask = offs < n_cols
        x = tl.load(in_ptr + row * in_stride + offs, mask=mask, other=-float("inf")).to(tl.float32)
        x = x - tl.max(x, axis=0)
        num = tl.exp(x)
        y = num / tl.sum(num, axis=0)
        tl.store(out_ptr + row * out_stride + offs, y.to(out_ptr.dtype.element_ty), mask=mask)

    def softmax(x):
        rows, cols = x.shape
        out = x.new_empty(x.shape)
        softmax_kernel[(rows,)](out, x, x.stride(0), out.stride(0), cols, BLOCK=triton.next_power_of_2(cols))
        return out

    return softmax


@bench("gpu.triton", "Custom Triton kernel (fused softmax) vs PyTorch", modules=["torch", "triton"])
def triton_kernel(ctx: Context) -> None:
    torch = torchutil.torch()
    if not torch.cuda.is_available() or not ctx.wants("cuda"):
        raise Skip("Triton needs CUDA")
    softmax = _triton_softmax()
    x = torch.randn(ctx.size(16384, 4096), 4096, device="cuda", dtype=torch.float16)
    ref = torch.softmax(x.float(), dim=-1).half()
    assert torch.allclose(softmax(x), ref, atol=2e-3), "triton softmax mismatch"
    gb = 2 * x.numel() * x.element_size() / 1e9
    sync = torch.cuda.synchronize
    ctx.record("softmax_triton", gb / measure(lambda: softmax(x), warmup=3, repeats=20, sync=sync).median, "GB/s",
               higher=True, device="cuda")
    ctx.record("softmax_torch", gb / measure(lambda: torch.softmax(x, dim=-1), warmup=3, repeats=20, sync=sync).median,
               "GB/s", higher=True, device="cuda")


@bench("gpu.cuda_c", "Hand-written CUDA C kernels via CuPy RawKernel (SAXPY, block reduction)", modules=["cupy"])
def cuda_c(ctx: Context) -> None:
    import cupy as cp
    if not ctx.wants("cuda"):
        raise Skip("cuda excluded")
    saxpy = cp.RawKernel(r"""
    extern "C" __global__ void saxpy(const float a, const float* x, const float* y, float* out, const long n) {
        long i = (long)blockIdx.x * blockDim.x + threadIdx.x;
        if (i < n) out[i] = a * x[i] + y[i];
    }""", "saxpy")
    reduce = cp.RawKernel(r"""
    extern "C" __global__ void block_sum(const float* x, float* partial, const long n) {
        extern __shared__ float s[];
        long i = (long)blockIdx.x * blockDim.x * 2 + threadIdx.x;
        float v = 0.f;
        if (i < n) v += x[i];
        if (i + blockDim.x < n) v += x[i + blockDim.x];
        s[threadIdx.x] = v; __syncthreads();
        for (unsigned stride = blockDim.x / 2; stride > 0; stride >>= 1) {
            if (threadIdx.x < stride) s[threadIdx.x] += s[threadIdx.x + stride];
            __syncthreads();
        }
        if (threadIdx.x == 0) partial[blockIdx.x] = s[0];
    }""", "block_sum")
    n = ctx.size(1 << 28, 1 << 24)
    x = cp.random.random(n, dtype=cp.float32)
    y = cp.random.random(n, dtype=cp.float32)
    out = cp.empty_like(x)
    threads = 256
    blocks = (n + threads - 1) // threads
    sync = cp.cuda.Device().synchronize
    st = measure(lambda: saxpy((blocks,), (threads,), (cp.float32(2.0), x, y, out, cp.int64(n))), warmup=3, repeats=20, sync=sync)
    ctx.record("saxpy_cuda_c", 3 * n * 4 / st.median / 1e9, "GB/s", higher=True, device="cuda")
    rblocks = (n + threads * 2 - 1) // (threads * 2)
    partial = cp.empty(rblocks, dtype=cp.float32)
    st = measure(lambda: reduce((rblocks,), (threads,), (x, partial, cp.int64(n)), shared_mem=threads * 4),
                 warmup=3, repeats=20, sync=sync)
    ctx.record("reduce_cuda_c", n * 4 / st.median / 1e9, "GB/s", higher=True, device="cuda")
    st = measure(lambda: cp.sum(x), warmup=3, repeats=20, sync=sync)
    ctx.record("reduce_cupy_builtin", n * 4 / st.median / 1e9, "GB/s", higher=True, device="cuda")


@bench("gpu.metal_kernel", "Hand-written Metal kernel via MLX (SAXPY) vs MLX ops", modules=["mlx.core"])
def metal_kernel(ctx: Context) -> None:
    mx = need_module("mlx.core")
    if not ctx.wants("mlx"):
        raise Skip("mlx excluded")
    kernel = mx.fast.metal_kernel(
        name="saxpy", input_names=["x", "y"], output_names=["out"],
        source="uint i = thread_position_in_grid.x; out[i] = 2.0f * x[i] + y[i];")
    n = ctx.size(1 << 28, 1 << 24)
    x = mx.random.uniform(shape=(n,))
    y = mx.random.uniform(shape=(n,))
    mx.eval(x, y)

    def custom():
        out = kernel(inputs=[x, y], grid=(n, 1, 1), threadgroup=(256, 1, 1),
                     output_shapes=[x.shape], output_dtypes=[x.dtype])[0]
        mx.eval(out)

    def builtin():
        mx.eval(2.0 * x + y)

    ctx.record("saxpy_metal", 3 * n * 4 / measure(custom, warmup=3, repeats=20).median / 1e9, "GB/s", higher=True, device="mlx")
    ctx.record("saxpy_mlx_ops", 3 * n * 4 / measure(builtin, warmup=3, repeats=20).median / 1e9, "GB/s", higher=True, device="mlx")
    ctx.record("reduce_mlx", n * 4 / measure(lambda: mx.eval(mx.sum(x)), warmup=3, repeats=20).median / 1e9, "GB/s",
               higher=True, device="mlx")


@bench("gpu.train", "Training throughput with mixed precision: ResNet-50 and a GPT-small", modules=["torch", "torchvision"])
def train(ctx: Context) -> None:
    torch = torchutil.torch()
    tv = need_module("torchvision")
    from ..models import MiniGPT
    for dev in torchutil.accelerators(ctx):
        sync = torchutil.sync_fn(dev)
        amp = torchutil.half_dtype(dev)
        # vision
        model = (tv.models.resnet50 if not ctx.quick else tv.models.resnet18)(weights=None).to(dev)
        if dev == "cuda":
            model = model.to(memory_format=torch.channels_last)
        # 32, not 64: ResNet-50 at batch 64 with fp16 autocast segfaults on MPS (PyTorch 2.14)
        bs = ctx.size(32, 16)
        x = torch.randn(bs, 3, 224, 224, device=dev)
        y = torch.randint(0, 1000, (bs,), device=dev)
        opt = torch.optim.SGD(model.parameters(), lr=0.01, momentum=0.9)

        def step_vision():
            opt.zero_grad(set_to_none=True)
            with torch.autocast(device_type=dev, dtype=amp):
                loss = torch.nn.functional.cross_entropy(model(x), y)
            loss.backward()
            opt.step()

        st = measure(step_vision, warmup=3, repeats=ctx.size(15, 3), sync=sync)
        ctx.record(f"{'resnet50' if not ctx.quick else 'resnet18'}_train", bs / st.median, "img/s", higher=True, device=dev)
        del model, opt, x, y
        torchutil.free_memory(dev)

        # language model
        cfg = dict(layers=ctx.size(12, 4), d=ctx.size(768, 384), heads=ctx.size(12, 6), vocab=32000)
        gpt = MiniGPT(**cfg).to(dev)
        seq, bsz = ctx.size(512, 128), ctx.size(8, 4)
        tokens = torch.randint(0, cfg["vocab"], (bsz, seq + 1), device=dev)
        opt = torch.optim.AdamW(gpt.parameters(), lr=3e-4)

        def full_logits(idx):
            pos = torch.arange(idx.shape[1], device=dev)
            h = gpt.tok(idx) + gpt.pos(pos)
            for blk in gpt.blocks:
                h, _ = blk(h)
            return gpt.head(gpt.ln(h))

        def step_lm():
            opt.zero_grad(set_to_none=True)
            with torch.autocast(device_type=dev, dtype=amp):
                logits = full_logits(tokens[:, :-1])
                loss = torch.nn.functional.cross_entropy(logits.reshape(-1, cfg["vocab"]), tokens[:, 1:].reshape(-1))
            loss.backward()
            opt.step()

        st = measure(step_lm, warmup=3, repeats=ctx.size(15, 3), sync=sync)
        ctx.record("gpt_small_train", bsz * seq / st.median, "tok/s", higher=True, device=dev)
        del gpt, opt, tokens
        torchutil.free_memory(dev)


@bench("gpu.llm_serving", "Batched decoding (32 concurrent sequences) of a GPT-small", modules=["torch"])
def llm_serving(ctx: Context) -> None:
    torch = torchutil.torch()
    from ..models import MiniGPT
    cfg = dict(layers=ctx.size(12, 4), d=ctx.size(768, 384), heads=ctx.size(12, 6), vocab=32000)
    batch, prompt_len, gen = ctx.size(32, 8), 128, ctx.size(128, 16)
    model = MiniGPT(**cfg).eval()
    for dev in torchutil.accelerators(ctx):
        m = model.to(dev, torchutil.half_dtype(dev))
        prompt = torch.randint(0, cfg["vocab"], (batch, prompt_len), device=dev)
        with torch.inference_mode():
            st = measure(lambda: m.generate(prompt, gen), warmup=1, repeats=ctx.size(3, 2), sync=torchutil.sync_fn(dev))
        ctx.record(f"decode_b{batch}", batch * gen / st.median, "tok/s", higher=True, device=dev)
        model = model.to("cpu", torch.float32)
        torchutil.free_memory(dev)


@bench("gpu.tensor_dataproc", "GPU data processing with tensors: sort, group-by sum, unique, top-k, histogram", modules=["torch"])
def tensor_dataproc(ctx: Context) -> None:
    torch = torchutil.torch()
    n = ctx.size(100_000_000, 10_000_000)
    groups = 1_000_000
    for dev in torchutil.devices(ctx):
        sync = torchutil.sync_fn(dev)
        g = torch.Generator(device="cpu").manual_seed(0)
        vals = torch.rand(n, generator=g).to(dev)
        keys = torch.randint(0, groups, (n,), generator=g).to(dev)
        reps = ctx.size(5, 2)
        ops = {
            "sort_f32": lambda: torch.sort(vals),
            "groupby_sum": lambda: torch.zeros(groups, device=dev).index_add_(0, keys, vals),
            "unique_keys": lambda: torch.unique(keys),
            "topk_1000": lambda: torch.topk(vals, 1000),
            # bucketize + bincount instead of histc, which over-allocates on MPS
            "histogram_256": lambda: torch.bincount(torch.bucketize(vals, torch.linspace(0, 1, 257, device=dev)), minlength=258),
        }
        for name, op in ops.items():
            try:
                ctx.record_time(name, measure(op, repeats=reps, sync=sync), device=dev)
            except (RuntimeError, NotImplementedError) as e:
                ctx.log(f"{dev} {name} unsupported: {str(e).splitlines()[0]}")
        del vals, keys
        torchutil.free_memory(dev)


@bench("gpu.cudf", "RAPIDS cuDF vs pandas: group-by, join, sort on 50M rows", modules=["cudf", "pandas", "numpy"])
def cudf_bench(ctx: Context) -> None:
    import cudf
    import numpy as np
    import pandas as pd
    rng = np.random.default_rng(0)
    n = ctx.size(50_000_000, 5_000_000)
    pdf = pd.DataFrame({"k": rng.integers(0, 100_000, n), "v": rng.random(n), "w": rng.random(n)})
    dim = pd.DataFrame({"k": np.arange(100_000), "seg": rng.integers(0, 50, 100_000)})
    gdf, gdim = cudf.from_pandas(pdf), cudf.from_pandas(dim)
    reps = ctx.size(3, 2)
    for dev, df, dm in (("cuda", gdf, gdim), ("cpu", pdf, dim)):
        sync = (lambda: None)
        ctx.record_time("groupby_agg", measure(lambda: df.groupby("k").agg({"v": "sum", "w": "mean"}), repeats=reps, sync=sync), device=dev)
        ctx.record_time("join", measure(lambda: df.merge(dm, on="k"), repeats=reps, sync=sync), device=dev)
        ctx.record_time("sort", measure(lambda: df.sort_values("v"), repeats=reps, sync=sync), device=dev)


@bench("gpu.fft_conv", "FFT and large convolutions on the GPU", modules=["torch"])
def fft_conv(ctx: Context) -> None:
    torch = torchutil.torch()
    for dev in torchutil.accelerators(ctx):
        sync = torchutil.sync_fn(dev)
        try:
            n = ctx.size(1 << 26, 1 << 22)
            x = torch.randn(n, device=dev, dtype=torch.complex64)
            st = measure(lambda: torch.fft.fft(x), warmup=2, repeats=ctx.size(10, 3), sync=sync)
            ctx.record("fft_1d_complex64", n * 8 * 2 / st.median / 1e9, "GB/s", higher=True, device=dev)
            del x
        except (RuntimeError, NotImplementedError) as e:
            ctx.log(f"{dev} fft unsupported: {str(e).splitlines()[0]}")
        dtype = torchutil.half_dtype(dev)
        conv = torch.nn.Conv2d(256, 256, 3, padding=1).to(dev, dtype)
        x = torch.randn(ctx.size(64, 8), 256, 56, 56, device=dev, dtype=dtype)
        with torch.inference_mode():
            st = measure(lambda: conv(x), warmup=3, repeats=ctx.size(20, 5), sync=sync)
        flops = 2 * x.shape[0] * 256 * 256 * 9 * 56 * 56
        ctx.record("conv3x3_256ch_fp16", flops / st.median / 1e12, "TFLOPS", higher=True, device=dev)
        del conv, x
        torchutil.free_memory(dev)

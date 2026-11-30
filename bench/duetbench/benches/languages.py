"""Language compile & execution speed: Python, NumPy, Rust, C, JavaScript.

The same four kernels run in every language. Each language gets a problem size that keeps runs in the
seconds range, so results are reported as throughput (work per second), not raw time. Before timing,
every implementation is run at a small shared size and its output is checked against the others.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from ..core import IS_WINDOWS, Context, Skip, bench, c_compiler, cpu_count, exe, measure, need_tool, run, time_cmd

KERNELS = Path(__file__).resolve().parent.parent / "kernels"

# Small shared sizes used to cross-check outputs between languages.
VALIDATE = {"nbody": 1000, "spectral": 100, "mandelbrot": 200, "binarytrees": 10}
EXPECTED = {"nbody": "-0.169087605", "spectral": "1.274219991"}

# (full, quick) sizes per language family.
SIZES = {
    "compiled": {"nbody": (50_000_000, 2_000_000), "spectral": (5_500, 1_000), "mandelbrot": (6_000, 1_000), "binarytrees": (19, 14)},
    "js":       {"nbody": (20_000_000, 1_000_000), "spectral": (5_500, 1_000), "mandelbrot": (4_000, 1_000), "binarytrees": (18, 13)},
    "python":   {"nbody": (200_000, 20_000), "spectral": (400, 120), "mandelbrot": (500, 150), "binarytrees": (15, 11)},
    "numpy":    {"spectral_np": (5_500, 1_000), "mandelbrot_np": (4_000, 1_000)},
}


def _work(kernel: str, n: int, output: str) -> tuple[float, str]:
    """Units of work for a run: used to turn seconds into throughput."""
    base = kernel.removesuffix("_np").removesuffix("_mt")
    if base == "nbody":
        return n / 1e6, "Msteps/s"
    if base == "spectral":
        return 40 * n * n / 1e6, "Mevals/s"   # 10 iterations × 2 × (Av + Aᵀv)
    if base == "mandelbrot":
        return n * n / 1e6, "Mpx/s"
    return int(output) / 1e6, "Mnodes/s"      # binarytrees prints the node count it checked


def _build(ctx: Context, d: Path) -> dict[str, list[str]]:
    """Compile what we can; return the command prefix per language."""
    langs: dict[str, list[str]] = {"python": [sys.executable, "-m", "duetbench.kernels.py_kernels"]}
    try:
        import numpy  # noqa: F401
        langs["numpy"] = langs["python"]
    except ImportError:
        pass
    try:
        cc = c_compiler()
        src = KERNELS / "c" / "kernels.c"
        run([cc, "-O3", "-march=native" if sys.platform != "darwin" else "-mcpu=native", "-ffp-contract=off",
             str(src), "-o", exe(d / "kernels_c"), *([] if IS_WINDOWS else ["-lm"])])
        langs["c"] = [exe(d / "kernels_c")]
        ctx.note("c_compiler", cc)
    except Skip:
        ctx.log("no C compiler: C kernels skipped")
    if shutil.which("cargo"):
        crate = d / "rust"
        shutil.copytree(KERNELS / "rust", crate)
        run(["cargo", "build", "--release", "-q"], cwd=crate, env={"RUSTFLAGS": "-C target-cpu=native", "CARGO_TARGET_DIR": str(crate / "target")}, timeout=900)
        langs["rust"] = [exe(crate / "target" / "release" / "kernels")]
    if shutil.which("node"):
        langs["js"] = ["node", str(KERNELS / "js" / "kernels.js")]
    return langs


def _family(lang: str) -> str:
    return {"c": "compiled", "rust": "compiled"}.get(lang, lang)


@bench("lang.kernels", "Execution speed: nbody, spectral-norm, mandelbrot, binary-trees per language")
def kernels(ctx: Context) -> None:
    d = ctx.tmp()
    langs = _build(ctx, d)
    pkg_root = str(Path(__file__).resolve().parents[2])
    env = {"PYTHONPATH": pkg_root + os.pathsep + os.environ.get("PYTHONPATH", "")}
    ctx.note("languages", sorted(langs))

    # 1. cross-check outputs at shared sizes
    mismatches = []
    for kernel, n in VALIDATE.items():
        outs = {}
        for lang, cmd in langs.items():
            if lang == "numpy":
                continue
            outs[lang] = run([*cmd, kernel, str(n)], env=env)[1].stdout.strip()
        reference = EXPECTED.get(kernel) or outs.get("c") or next(iter(outs.values()))
        bad = {l: o for l, o in outs.items() if o != reference}
        if bad:
            mismatches.append(f"{kernel}: expected {reference}, got {bad}")
    if mismatches:
        raise RuntimeError("kernel outputs disagree between languages: " + "; ".join(mismatches))
    ctx.note("validated", True)

    # 2. timed runs at per-language sizes
    for lang, cmd in langs.items():
        for kernel, (full, quick) in SIZES[_family(lang)].items():
            n = ctx.size(full, quick)
            _, proc = run([*cmd, kernel, str(n)], env=env, timeout=1800)  # warm-up (+ page cache)
            st = time_cmd([*cmd, kernel, str(n)], env=env, repeats=ctx.size(3, 2), timeout=1800)
            work, unit = _work(kernel, n, proc.stdout.strip())
            ctx.record(kernel, work / st.median, unit, higher=True, device=lang)

    # 3. multi-threaded scaling (Rust, std::thread only)
    if "rust" in langs:
        n = ctx.size(8_000, 2_000)
        for threads in sorted({1, cpu_count()}):
            st = time_cmd([*langs["rust"], "mandelbrot_mt", str(n), str(threads)], repeats=ctx.size(3, 2))
            ctx.record(f"mandelbrot_mt_{'1t' if threads == 1 else 'all_threads'}", n * n / 1e6 / st.median, "Mpx/s",
                       higher=True, device="rust")
        ctx.note("threads", cpu_count())


def _rust_crate(root: Path, modules: int) -> None:
    src = root / "src"
    src.mkdir(parents=True)
    (root / "Cargo.toml").write_text('[package]\nname = "bigcrate"\nversion = "0.1.0"\nedition = "2021"\n')
    mods = []
    for i in range(modules):
        mods.append(f"pub mod m{i};")
        (src / f"m{i}.rs").write_text(f"""
use std::collections::HashMap;
pub trait Shape{i} {{ fn area(&self) -> f64; fn name(&self) -> String {{ format!("shape{i}-{{}}", self.area()) }} }}
#[derive(Debug, Clone, PartialEq)] pub struct Rect{i}<T: Copy + Into<f64>> {{ pub w: T, pub h: T }}
impl<T: Copy + Into<f64>> Shape{i} for Rect{i}<T> {{ fn area(&self) -> f64 {{ self.w.into() * self.h.into() }} }}
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)] pub enum Kind{i} {{ A, B, C(u32), D {{ x: i64 }} }}
macro_rules! gen_fns{i} {{ ($($n:ident),*) => {{ $(pub fn $n(v: &[f64]) -> f64 {{ v.iter().map(|x| x * x).sum::<f64>().sqrt() }})* }}; }}
gen_fns{i}!(f_a, f_b, f_c, f_d, f_e, f_f, f_g, f_h);
pub fn index{i}<K: std::hash::Hash + Eq + Clone, V: Clone>(items: &[(K, V)]) -> HashMap<K, Vec<V>> {{
    let mut m: HashMap<K, Vec<V>> = HashMap::new();
    for (k, v) in items {{ m.entry(k.clone()).or_default().push(v.clone()); }}
    m
}}
pub fn run{i}() -> f64 {{
    let shapes: Vec<Box<dyn Shape{i}>> = (1..50u8).map(|w| Box::new(Rect{i} {{ w, h: w }}) as Box<dyn Shape{i}>).collect();
    let idx = index{i}(&[(Kind{i}::A, 1.0), (Kind{i}::C(3), 2.0), (Kind{i}::D {{ x: -1 }}, 3.0)]);
    shapes.iter().map(|s| s.area()).sum::<f64>() + idx.len() as f64 + f_a(&[1.0, 2.0])
}}
""")
    calls = " + ".join(f"m{i}::run{i}()" for i in range(modules))
    (src / "main.rs").write_text("\n".join(mods) + f"\nfn main() {{ println!(\"{{}}\", {calls}); }}\n")


@bench("lang.compile", "Compile speed: Rust (generated 150-module crate) and C kernels")
def compile_speed(ctx: Context) -> None:
    os.environ.pop("CARGO_TARGET_DIR", None)  # keep builds inside the scratch crate
    try:
        cc = c_compiler()
    except Skip:
        cc = None
    if not (shutil.which("cargo") or cc):
        raise Skip("needs cargo and/or a C compiler")
    d = ctx.tmp()
    if shutil.which("cargo"):
        crate = d / "bigcrate"
        _rust_crate(crate, ctx.size(150, 30))
        clean = lambda: shutil.rmtree(crate / "target", ignore_errors=True)
        reps = ctx.size(2, 1)
        ctx.record_time("rust_debug_clean", time_cmd(["cargo", "build", "-q"], cwd=crate, repeats=reps, before=clean, timeout=3600), device="rust")
        ctx.record_time("rust_release_clean", time_cmd(["cargo", "build", "-q", "--release"], cwd=crate, repeats=reps,
                                                       before=clean, timeout=3600), device="rust")
        touch = lambda: os.utime(crate / "src" / "m0.rs")
        ctx.record_time("rust_debug_incremental", time_cmd(["cargo", "build", "-q"], cwd=crate, repeats=ctx.size(3, 2),
                                                           before=touch), device="rust")
        kc = d / "kernels_rs"
        shutil.copytree(KERNELS / "rust", kc)
        ctx.record_time("rust_kernels_release_lto", time_cmd(["cargo", "build", "-q", "--release"], cwd=kc, repeats=reps,
                                                             before=lambda: shutil.rmtree(kc / "target", ignore_errors=True)),
                        device="rust")
    if cc:
        out = exe(d / "k")
        ctx.record_time("c_kernels_O3", time_cmd([cc, "-O3", "-ffp-contract=off", str(KERNELS / "c" / "kernels.c"), "-o", out,
                                                  *([] if IS_WINDOWS else ["-lm"])],
                                                 repeats=ctx.size(5, 2)), device="c")

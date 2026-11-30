"""CI & DevOps scripting: test suites, process spawning, archive/hash, text pipelines, venv + installs."""
from __future__ import annotations

import hashlib
import os
import random
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..core import (IS_WINDOWS, Context, Skip, bench, cpu_count, measure, need_module, need_tool, run, time_cmd,
                    venv_python)


@bench("ci.pytest", "pytest: 3,000 generated tests, serial and with xdist", modules=["pytest"])
def pytest_suite(ctx: Context) -> None:
    d = ctx.tmp()
    files, per = ctx.size(60, 10), 50
    for f in range(files):
        lines = ["import json, math, pytest", "", "@pytest.fixture", "def data():", "    return list(range(200))", ""]
        for t in range(per):
            if t % 3 == 0:
                lines += [f"@pytest.mark.parametrize('n', [1, 5, 10])", f"def test_{t}(n, data):",
                          f"    assert sum(x * n for x in data) == n * sum(data)", ""]
            elif t % 3 == 1:
                lines += [f"def test_{t}():", f"    s = json.dumps({{'k': list(range({t}))}})", "    assert json.loads(s)['k'][-1:] in ([], [len(json.loads(s)['k']) - 1])", ""]
            else:
                lines += [f"def test_{t}():", f"    assert abs(sum(math.sin(i) ** 2 + math.cos(i) ** 2 for i in range(2000)) - 2000) < 1e-6", ""]
        (d / f"test_mod{f}.py").write_text("\n".join(lines))
    base = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    ctx.record_time("serial", time_cmd(base, cwd=d, repeats=ctx.size(3, 1)))
    try:
        need_module("xdist")
        ctx.record_time("xdist_auto", time_cmd(base + ["-n", "auto"], cwd=d, repeats=ctx.size(3, 1)))
    except Skip:
        ctx.log("pytest-xdist missing: parallel run skipped")


@bench("ci.process_spawn", "Process spawn cost: shell, Python and Node startup")
def process_spawn(ctx: Context) -> None:
    n = ctx.size(2000, 300)
    t0 = time.perf_counter()
    if IS_WINDOWS:
        run(f"for /L %i in (1,1,{n}) do @cmd /c exit 0", shell=True)
        shell = "cmd"
    else:
        run(["sh", "-c", f"i=0; while [ $i -lt {n} ]; do /usr/bin/true; i=$((i+1)); done"])
        shell = "sh"
    ctx.record("shell_spawn", n / (time.perf_counter() - t0), "proc/s", higher=True, device=shell)
    ctx.record("python_startup", measure(lambda: run([sys.executable, "-c", "pass"]), repeats=ctx.size(30, 8)).median * 1e3,
               "ms", higher=False)
    ctx.record("python_import_numpy", measure(lambda: run([sys.executable, "-c", "import numpy"]), repeats=ctx.size(15, 5)).median * 1e3,
               "ms", higher=False)
    if shutil.which("node"):
        ctx.record("node_startup", measure(lambda: run(["node", "-e", "0"]), repeats=ctx.size(30, 8)).median * 1e3, "ms", higher=False)


def _dataset(root: Path, total_mb: int) -> int:
    """Mixed compressible text and incompressible binary files."""
    rng = random.Random(0)
    size, i = 0, 0
    words = [f"token{k}" for k in range(500)]
    while size < total_mb * 2**20:
        p = root / f"d{i % 50}" / f"f{i}.{'txt' if i % 3 else 'bin'}"
        p.parent.mkdir(exist_ok=True)
        if i % 3:
            data = (" ".join(rng.choices(words, k=20_000)) + "\n").encode()
        else:
            data = os.urandom(256 * 1024)
        p.write_bytes(data)
        size += len(data)
        i += 1
    return size


@bench("ci.archive_hash", "Artifact handling: tar+gzip, tar+zstd, SHA-256 of a build tree", tools=["tar"])
def archive_hash(ctx: Context) -> None:
    d = ctx.tmp("tree")
    out = ctx.tmp("out")
    mb = _dataset(d, ctx.size(1024, 100)) / 2**20
    reps = ctx.size(3, 1)
    ctx.record("tar_gzip", mb / time_cmd(["tar", "czf", str(out / "a.tgz"), "."], cwd=d, repeats=reps).median, "MB/s", higher=True)
    if shutil.which("zstd"):
        st = time_cmd(f"tar cf - . | zstd -q -T0 -3 -o {out / 'a.tzst'} -f", shell=True, cwd=d, repeats=reps)
        ctx.record("tar_zstd_T0", mb / st.median, "MB/s", higher=True)
    files = [p for p in d.rglob("*") if p.is_file()]

    def digest(p: Path) -> str:
        h = hashlib.sha256()
        with open(p, "rb") as f:
            while chunk := f.read(1 << 20):
                h.update(chunk)
        return h.hexdigest()

    st = measure(lambda: [digest(p) for p in files], repeats=reps)
    ctx.record("sha256_1thread", mb / st.median, "MB/s", higher=True)
    with ThreadPoolExecutor(cpu_count()) as pool:
        st = measure(lambda: list(pool.map(digest, files)), repeats=reps)
    ctx.record("sha256_all_threads", mb / st.median, "MB/s", higher=True)


@bench("ci.text_pipeline", "Log processing: grep / awk / sort | uniq / sed (PowerShell on Windows)")
def text_pipeline(ctx: Context) -> None:
    d = ctx.tmp()
    log = d / "app.log"
    rng = random.Random(0)
    levels = ["INFO"] * 8 + ["WARN", "ERROR"]
    # PowerShell pipelines are far slower per line; throughput (MB/s) keeps results comparable.
    lines = ctx.size(1_000_000 if IS_WINDOWS else 3_000_000, 100_000 if IS_WINDOWS else 300_000)
    with open(log, "w", newline="\n") as f:
        for i in range(lines):
            f.write(f"2026-10-20T10:{i % 60:02d}:{i % 59:02d} {rng.choice(levels)} svc{rng.randint(1, 40)} "
                    f"{rng.randint(1, 5000)} /api/v1/items/{rng.randint(1, 100000)} ua=client-{rng.randint(1, 9)}\n")
    mb = log.stat().st_size / 2**20
    reps = ctx.size(3, 2)
    if IS_WINDOWS:
        ps = shutil.which("pwsh") or shutil.which("powershell")
        if not ps:
            raise Skip("PowerShell not found")
        L = str(log).replace("'", "''")
        scripts = {
            "grep_count": "(Select-String -Path 'LOG' -Pattern 'ERROR' -SimpleMatch).Count",
            "awk_sum": "$s = 0; switch -File 'LOG' { default { $s += [int]($_.Split(' ')[3]) } }; $s",
            # a switch statement cannot feed a pipeline directly: wrap it in a script block
            "sort_uniq": "& { switch -File 'LOG' { default { $_.Split(' ')[2] } } } | Group-Object -NoElement | "
                         "Sort-Object Count -Descending | Select-Object -First 5",
            "sed_replace": "$null = switch -File 'LOG' { default { $_ -replace 'items/[0-9]+', 'items/ID' } }",
        }
        for name, script in scripts.items():
            cmd = [ps, "-NoProfile", "-NonInteractive", "-Command", script.replace("LOG", L)]
            ctx.record(name, mb / time_cmd(cmd, repeats=reps, warmup=1).median, "MB/s", higher=True,
                       device="pwsh" if ps.lower().endswith(("pwsh", "pwsh.exe")) else "powershell")
        ctx.note("coreutils", "powershell")
        return
    for tool in ("awk", "sort", "grep", "sed"):
        need_tool(tool)
    pipes = {
        "grep_count": f"grep -c ERROR {log}",
        "awk_sum": f"awk '{{s+=$4}} END {{print s}}' {log}",
        "sort_uniq": f"awk '{{print $3}}' {log} | sort | uniq -c | sort -rn | head -5",
        "sed_replace": f"sed -E 's/items\\/[0-9]+/items\\/ID/' {log} > /dev/null",
    }
    flavor = "gnu" if "GNU" in run("sed --version 2>/dev/null || true", shell=True)[1].stdout else "bsd"
    for name, cmd in pipes.items():
        ctx.record(name, mb / time_cmd(cmd, shell=True, repeats=reps, warmup=1).median, "MB/s", higher=True,
                   device=f"{flavor}-coreutils")
    ctx.note("coreutils", flavor)


@bench("ci.venv_install", "Create a venv and install packages from a warm local cache")
def venv_install(ctx: Context) -> None:
    pkgs = ["requests", "rich", "pydantic", "click", "jinja2"]
    wheels = ctx.cache("wheels")
    # venvs made by uv have no pip; bootstrap it from the standard library if needed
    if run([sys.executable, "-m", "pip", "--version"], check=False)[1].returncode != 0:
        run([sys.executable, "-m", "ensurepip", "--upgrade"], timeout=600)
    if not any(wheels.glob("*.whl")):
        ctx.log("downloading wheels into .cache/wheels (one-off)")
        try:
            run([sys.executable, "-m", "pip", "download", "-q", "-d", str(wheels), *pkgs], timeout=600)
        except Exception as e:
            raise Skip(f"could not download wheels (offline?): {str(e).splitlines()[0]}")
    d = ctx.tmp()

    def create():
        shutil.rmtree(d / "venv", ignore_errors=True)
        run([sys.executable, "-m", "venv", "--without-pip", str(d / "venv")])

    ctx.record_time("venv_create", measure(create, repeats=ctx.repeats, warmup=1))
    vpy = venv_python(d / "venv")
    if shutil.which("uv"):
        install = lambda: run(["uv", "pip", "install", "-q", "--python", str(vpy), "--offline", "--no-index",
                               "--find-links", str(wheels), *pkgs])
        tool = "uv"
    else:
        def install():
            run([sys.executable, "-m", "pip", "--python", str(vpy), "install", "-q", "--no-index",
                 "--find-links", str(wheels), *pkgs])
        tool = "pip"
    st = measure(install, setup=create, repeats=ctx.size(3, 1), warmup=0)
    ctx.record_time("install_5_packages", st, device=tool)


@bench("ci.lint_compile", "Byte-compile and lint a 2,000-file Python tree (compileall, ruff if present)")
def lint_compile(ctx: Context) -> None:
    d = ctx.tmp()
    for i in range(ctx.size(2000, 300)):
        p = d / f"pkg{i % 40}" / f"m{i}.py"
        p.parent.mkdir(exist_ok=True)
        p.write_text("import os, sys\n\n" + "".join(
            f"def f{i}_{k}(x, y=None):\n    if y is None:\n        y = []\n    return [v * {k} for v in range(x)] + y\n\n" for k in range(30)))
    clean = lambda: [shutil.rmtree(p, ignore_errors=True) for p in d.rglob("__pycache__")]
    ctx.record_time("compileall", time_cmd([sys.executable, "-m", "compileall", "-q", "-j", "0", "."], cwd=d,
                                           repeats=ctx.repeats, before=clean))
    if shutil.which("ruff"):
        ctx.record_time("ruff_check", time_cmd(["ruff", "check", "--no-cache", "--select", "ALL", "-q", "."], cwd=d,
                                               repeats=ctx.repeats, check=False))

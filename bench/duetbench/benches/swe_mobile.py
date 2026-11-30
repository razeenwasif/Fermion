"""Standard software engineering & mobile app development.

Parallel C builds, git at repo scale, code search, Swift package builds (both OSes), an iOS
simulator build (mac only: forge cannot build iOS) and an optional Android/Gradle hook.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from concurrent.futures import ThreadPoolExecutor

from ..core import (IS_WINDOWS, Context, Skip, bench, c_compiler, cpu_count, exe, measure, need_tool, run,
                    time_cmd)


def _c_project(root: Path, files: int) -> None:
    src = root / "src"
    src.mkdir(parents=True)
    (src / "common.h").write_text("#pragma once\n#include <stdint.h>\n#include <string.h>\n#include <stdlib.h>\n"
                                  "#define SQ(x) ((x)*(x))\ntypedef struct { double x, y, z; } vec3;\n")
    for i in range(files):
        body = "\n".join(f"""
static double kernel_{i}_{k}(const double *a, int n) {{
    double s = 0; for (int j = 0; j < n; j++) {{ s += SQ(a[j]) * {k + 1}.0 / (1.0 + j); }}
    vec3 v = {{s, s * 0.5, s * 0.25}}; return v.x + v.y + v.z;
}}""" for k in range(25))
        calls = " + ".join(f"kernel_{i}_{k}(a, n)" for k in range(25))
        (src / f"unit{i}.c").write_text(f'#include "common.h"\n{body}\ndouble unit_{i}(const double *a, int n) {{ return {calls}; }}\n')
    decls = "\n".join(f"double unit_{i}(const double *a, int n);" for i in range(files))
    calls = "\n".join(f"    s += unit_{i}(a, 64);" for i in range(files))
    (src / "main.c").write_text(f'#include "common.h"\n#include <stdio.h>\n{decls}\nint main(void) {{\n'
                                f'    double a[64]; for (int i = 0; i < 64; i++) a[i] = i * 0.5; double s = 0;\n{calls}\n'
                                f'    printf("%f\\n", s); return 0;\n}}\n')


def _build(cc: str, root: Path, jobs: int, only: list[str] | None = None) -> float:
    """make -jN equivalent driven from Python, so it runs the same on Linux, macOS and Windows:
    compile each translation unit with up to `jobs` concurrent compiler processes, then link."""
    import time
    src, out = root / "src", root / "build"
    out.mkdir(exist_ok=True)
    units = only or sorted(p.stem for p in src.glob("*.c"))

    def compile_one(stem: str) -> None:
        run([cc, "-O2", "-Wall", "-c", str(src / f"{stem}.c"), "-o", str(out / f"{stem}.o")])

    t0 = time.perf_counter()
    with ThreadPoolExecutor(jobs) as pool:
        list(pool.map(compile_one, units))
    run([cc, *map(str, sorted(out.glob("*.o"))), "-o", exe(root / "app")])
    return time.perf_counter() - t0


@bench("swe.c_build", "Parallel C build of 400 translation units (1 job vs all cores)")
def c_build(ctx: Context) -> None:
    cc = c_compiler()
    d = ctx.tmp()
    _c_project(d, ctx.size(400, 60))
    clean = lambda: shutil.rmtree(d / "build", ignore_errors=True)
    jobs = cpu_count()
    samples = []
    for _ in range(ctx.size(3, 1)):
        clean()
        samples.append(_build(cc, d, jobs))
    ctx.record_time("clean_build_jN", sorted(samples)[len(samples) // 2])
    clean()
    ctx.record_time("clean_build_j1", _build(cc, d, 1))
    inc = [_build(cc, d, jobs, only=["unit0"]) for _ in range(ctx.size(5, 2))]
    ctx.record_time("incremental_one_file", sorted(inc)[len(inc) // 2])
    ctx.note("jobs", jobs)
    ctx.note("compiler", cc)


def _git(d: Path, *args: str) -> float:
    return run(["git", *args], cwd=d, env={"GIT_AUTHOR_NAME": "bench", "GIT_AUTHOR_EMAIL": "b@x",
                                         "GIT_COMMITTER_NAME": "bench", "GIT_COMMITTER_EMAIL": "b@x"})[0]


@bench("swe.git", "git at monorepo scale: add/commit, status, log, branch switch, gc", tools=["git"])
def git(ctx: Context) -> None:
    d = ctx.tmp("repo")
    files, dirs = ctx.size(30_000, 3_000), 300
    for i in range(files):
        p = d / f"pkg{i % dirs}" / f"file{i}.py"
        p.parent.mkdir(exist_ok=True)
        p.write_text(f"# module {i}\n" + f"def fn_{i}(x):\n    return x * {i}\n" * 10)
    _git(d, "init", "-q", "-b", "main")
    ctx.record_time("add_all", _git(d, "add", "-A"))
    ctx.record_time("initial_commit", _git(d, "commit", "-q", "-m", "init"))
    ctx.record_time("status_clean", measure(lambda: _git(d, "status", "--porcelain"), warmup=1, repeats=ctx.repeats))
    n = ctx.size(200, 30)
    import time
    t0 = time.perf_counter()
    for c in range(n):
        f = d / f"pkg{c % dirs}" / f"file{c}.py"
        f.write_text(f.read_text() + f"# edit {c}\n")
        _git(d, "commit", "-q", "-am", f"edit {c}")
    ctx.record("small_commits", n / (time.perf_counter() - t0), "commits/s", higher=True)
    ctx.record_time("log_stat", measure(lambda: _git(d, "log", "--stat", "-n", "500"), repeats=ctx.repeats))
    _git(d, "checkout", "-q", "-b", "feature", "HEAD~" + str(n // 2))
    ctx.record_time("branch_switch", measure(lambda: (_git(d, "checkout", "-q", "main"), _git(d, "checkout", "-q", "feature")),
                                             repeats=ctx.repeats))
    ctx.record_time("gc", _git(d, "gc", "-q"))


@bench("swe.code_search", "Regex code search over a large tree (ripgrep, else grep -r)")
def code_search(ctx: Context) -> None:
    d = ctx.tmp()
    for i in range(ctx.size(20_000, 2_000)):
        p = d / f"dir{i % 200}" / f"f{i}.ts"
        p.parent.mkdir(exist_ok=True)
        p.write_text(("const value = compute(input, options);\n" * 30) + (f"// TODO(user{i}): fix race in handler{i}\n" if i % 50 == 0 else ""))
    patterns = [r"TODO\(user\d+\)", r"handler\d{3}"]
    if shutil.which("rg"):
        tool, cmd = "rg", lambda pat: ["rg", "-c", pat, "."]
    elif shutil.which("grep"):
        tool, cmd = "grep", lambda pat: ["grep", "-rEc", pat, "."]
    else:
        raise Skip("needs ripgrep or grep (Windows: winget install BurntSushi.ripgrep.MSVC)")
    for i, pat in enumerate(patterns):
        st = time_cmd(cmd(pat), cwd=d, repeats=ctx.repeats, warmup=1, check=False)
        ctx.record_time(f"search_{i}", st, device=tool)


def _swift_package(root: Path, files: int, ios: bool = False) -> None:
    src = root / "Sources" / "BenchKit"
    src.mkdir(parents=True)
    platforms = ', platforms: [.iOS(.v17), .macOS(.v14)]' if ios else ""
    (root / "Package.swift").write_text(
        f'// swift-tools-version: 5.9\nimport PackageDescription\nlet package = Package(name: "BenchKit"{platforms}, '
        'products: [.library(name: "BenchKit", targets: ["BenchKit"])], targets: [.target(name: "BenchKit")])\n')
    for i in range(files):
        ui = ""
        if ios:
            ui = f"""
import SwiftUI
public struct Row{i}View: View {{
    public let item: Item{i}
    public var body: some View {{ HStack {{ Text(item.name); Spacer(); Text(item.score, format: .number.precision(.fractionLength(2))) }}.padding() }}
}}"""
        (src / f"File{i}.swift").write_text(f"""import Foundation
public protocol Scored{i} {{ var score: Double {{ get }} }}
public struct Item{i}: Scored{i}, Codable, Hashable, Identifiable {{
    public let id: Int; public let name: String; public let score: Double
}}
public final class Store{i}<T: Scored{i} & Hashable> {{
    private var items: [T] = []
    public init() {{}}
    public func add(_ t: T) {{ items.append(t) }}
    public func top(_ k: Int) -> [T] {{ Array(items.sorted {{ $0.score > $1.score }}.prefix(k)) }}
    public func grouped() -> [Bool: [T]] {{ Dictionary(grouping: items) {{ $0.score > 0.5 }} }}
    public func encoded() throws -> Data where T: Encodable {{ try JSONEncoder().encode(items) }}
}}{ui}
""")


@bench("swe.swift_build", "Swift package build (debug + release, clean and incremental)", tools=["swift"])
def swift_build(ctx: Context) -> None:
    d = ctx.tmp()
    _swift_package(d, ctx.size(200, 30))
    clean = lambda: shutil.rmtree(d / ".build", ignore_errors=True)
    ctx.record_time("debug_clean", time_cmd(["swift", "build"], cwd=d, repeats=ctx.size(2, 1), before=clean, timeout=3600))
    ctx.record_time("release_clean", time_cmd(["swift", "build", "-c", "release"], cwd=d, repeats=1, before=clean, timeout=3600))
    touch = lambda: os.utime(d / "Sources" / "BenchKit" / "File0.swift")
    ctx.record_time("debug_incremental", time_cmd(["swift", "build"], cwd=d, repeats=ctx.size(3, 1), before=touch))


@bench("swe.ios_build", "SwiftUI package build for the iOS Simulator (mac only)", tools=["xcodebuild"])
def ios_build(ctx: Context) -> None:
    if sys.platform != "darwin":
        raise Skip("iOS builds need macOS + Xcode")
    # With only the Command Line Tools, xcodebuild exists but refuses to run.
    if "requires Xcode" in (run(["xcodebuild", "-version"], check=False)[1].stderr or ""):
        raise Skip("full Xcode not installed (only Command Line Tools)")
    d = ctx.tmp()
    _swift_package(d, ctx.size(150, 25), ios=True)
    derived = d / "DerivedData"
    cmd = ["xcodebuild", "-scheme", "BenchKit", "-destination", "generic/platform=iOS Simulator",
           "-derivedDataPath", str(derived), "-quiet", "build"]
    clean = lambda: shutil.rmtree(derived, ignore_errors=True)
    try:
        st = time_cmd(cmd, cwd=d, repeats=ctx.size(2, 1), before=clean, timeout=3600)
    except RuntimeError as e:
        if "iOS" in str(e) and ("not installed" in str(e) or "Unable to find a destination" in str(e)):
            raise Skip("iOS Simulator platform not installed in Xcode")
        raise
    ctx.record_time("simulator_clean_build", st)


@bench("swe.android_gradle", "Android Gradle assembleDebug (set DUETBENCH_ANDROID_PROJECT)")
def android_gradle(ctx: Context) -> None:
    project = os.environ.get("DUETBENCH_ANDROID_PROJECT")
    if not project:
        raise Skip("set DUETBENCH_ANDROID_PROJECT to an Android project with ./gradlew")
    root = Path(project).expanduser()
    gradlew = root / "gradlew"
    if not gradlew.exists():
        raise Skip(f"{gradlew} not found")
    run([str(gradlew), "--version"], cwd=root, timeout=600)  # downloads the wrapper distribution once
    clean = lambda: run([str(gradlew), "clean", "-q"], cwd=root, timeout=1200)
    ctx.record_time("assemble_debug_clean", time_cmd([str(gradlew), "assembleDebug", "-q", "--no-build-cache"], cwd=root,
                                                     repeats=ctx.size(2, 1), before=clean, timeout=3600))

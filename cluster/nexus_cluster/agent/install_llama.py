"""python -m duet.agent.install_llama — install llama.cpp's official prebuilt binaries into ~/.duet/bin/llama.cpp.

Builds come from github.com/ggml-org/llama.cpp, published as `bNNNNN` pre-releases. Picks the newest build with an
asset for this machine: Metal on Apple silicon, else CUDA (the highest version the NVIDIA driver supports, plus its
runtime libraries), else the CPU build.
"""
from __future__ import annotations

import json
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

RELEASES = "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=15"
DEST = Path.home() / ".duet" / "bin" / "llama.cpp"


def driver_cuda() -> tuple[int, int] | None:
    """The newest CUDA version the installed NVIDIA driver supports, from nvidia-smi's banner."""
    try:
        out = subprocess.run(["nvidia-smi"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"CUDA (?:UMD )?Version:\s*(\d+)\.(\d+)", out)   # newer drivers print "CUDA UMD Version"
    return (int(m[1]), int(m[2])) if m else None


def wanted() -> list[tuple[str, str | None]]:
    """(asset pattern, runtime pattern) choices for this machine, best first."""
    system, machine = platform.system(), platform.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "x64"
    if system == "Darwin":
        return [(rf"^llama-b\d+-bin-macos-{arch}\.tar\.gz$", None)]
    os_tag, ext = ("win", r"\.zip") if system == "Windows" else ("ubuntu", r"\.tar\.gz")
    out: list[tuple[str, str | None]] = []
    if driver_cuda():
        out.append((rf"^llama-b\d+-bin-{os_tag}-cuda-(\d+)\.(\d+)-{arch}{ext}$",
                    rf"^cudart-llama-(?:b\d+-)?bin-{os_tag}-cuda-{{ver}}-{arch}{ext}$"))
    cpu = "cpu-" if system == "Windows" else ""
    out.append((rf"^llama-b\d+-bin-{os_tag}-{cpu}{arch}{ext}$", None))
    return out


def pick(releases: list[dict]) -> tuple[str, dict, dict | None]:
    cuda = driver_cuda()
    for main_pat, rt_pat in wanted():
        for rel in releases:
            assets = rel.get("assets", [])
            matches = [(a, re.match(main_pat, a["name"])) for a in assets]
            matches = [(a, m) for a, m in matches if m]
            if rt_pat and cuda:
                # the highest CUDA build the driver can run
                matches = [(a, m) for a, m in matches if (int(m[1]), int(m[2])) <= cuda]
                matches.sort(key=lambda am: (int(am[1][1]), int(am[1][2])), reverse=True)
            for a, m in matches:
                runtime = None
                if rt_pat:
                    rt = re.compile(rt_pat.format(ver=re.escape(f"{m[1]}.{m[2]}")))
                    runtime = next((r for r in assets if rt.match(r["name"])), None)
                    if runtime is None:
                        continue
                return rel["tag_name"], a, runtime
    raise SystemExit("no llama.cpp build for this machine in the recent releases")


def fetch(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "duet-agent"})
    with urllib.request.urlopen(req, timeout=120) as r, dest.open("wb") as f:
        shutil.copyfileobj(r, f, 4 << 20)


def unpack(archive: Path, into: Path) -> None:
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for info in z.infolist():
                target = (into / info.filename).resolve()
                if not str(target).startswith(str(into.resolve())):
                    raise SystemExit(f"unsafe path in {archive.name}: {info.filename}")
            z.extractall(into)
    else:
        with tarfile.open(archive) as t:
            t.extractall(into, filter="data")


def server_dir(root: Path) -> Path:
    """The folder llama-server unpacked into: the archive's top level on Windows, a folder of its own on Linux and macOS."""
    for name in ("llama-server", "llama-server.exe"):
        found = next(root.rglob(name), None)
        if found:
            return found.parent
    raise SystemExit("no llama-server in the llama.cpp archive")


def beside_server(runtime: Path, staged: Path) -> None:
    """Move the CUDA runtime's libraries next to llama-server, where it looks for them. Windows' zips unpack them there
    already; Linux's tarballs unpack to a folder of their own, and libcudart and libcublas went unfound (no GPU)."""
    into = server_dir(staged)
    for f in list(runtime.rglob("*")):
        if f.is_file() or f.is_symlink():
            shutil.move(str(f), into / f.name)


def main() -> None:
    req = urllib.request.Request(RELEASES, headers={"User-Agent": "duet-agent", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        releases = json.load(r)
    tag, main_asset, runtime = pick(releases)
    print(f"llama.cpp {tag}: {main_asset['name']}" + (f" + {runtime['name']}" if runtime else ""), flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        staged = Path(tmp) / "llama.cpp"
        staged.mkdir()
        for asset in filter(None, (main_asset, runtime)):
            archive = Path(tmp) / asset["name"]
            fetch(asset["browser_download_url"], archive)
            into = staged if asset is main_asset else Path(tmp) / "runtime"
            into.mkdir(exist_ok=True)
            unpack(archive, into)
        if runtime:
            beside_server(Path(tmp) / "runtime", staged)
        if DEST.exists():
            shutil.rmtree(DEST)
        DEST.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(staged), DEST)
    (DEST / "VERSION").write_text(tag + "\n")
    from .models import find_tool
    for tool in ("llama-server", "rpc-server"):
        found = find_tool(tool)
        print(f"  {tool}: {found or 'MISSING'}")
        if found is None:
            sys.exit(1)


if __name__ == "__main__":
    main()

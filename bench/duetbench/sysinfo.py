"""Host fingerprint stored with every result file, so comparisons are reproducible."""
from __future__ import annotations

import importlib
import json
import os
import platform
import shutil
import subprocess
import sys


def _sh(cmd: list[str], timeout: float = 10) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except Exception:
        return ""


def _cpu_model() -> str:
    if sys.platform == "darwin":
        return _sh(["sysctl", "-n", "machdep.cpu.brand_string"])
    if sys.platform == "win32":
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            return winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
        except OSError:
            return platform.processor()
    try:
        with open("/proc/cpuinfo") as f:
            for line in f:
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor()


def _memory_gb() -> float | None:
    try:
        import psutil
        return round(psutil.virtual_memory().total / 2**30, 1)
    except Exception:
        pass
    if sys.platform == "darwin":
        out = _sh(["sysctl", "-n", "hw.memsize"])
        return round(int(out) / 2**30, 1) if out else None
    try:
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1)
    except (ValueError, OSError):
        return None


def _physical_cores() -> int | None:
    try:
        import psutil
        return psutil.cpu_count(logical=False)
    except Exception:
        if sys.platform == "darwin":
            out = _sh(["sysctl", "-n", "hw.physicalcpu"])
            return int(out) if out else None
        return None


def _apple_details() -> dict:
    info: dict = {}
    if sys.platform != "darwin":
        return info
    # Apple Silicon reports 2 or 3 core tiers (e.g. M6: Super / Performance / Efficiency).
    levels = int(_sh(["sysctl", "-n", "hw.nperflevels"]) or 0)
    tiers = {}
    for i in range(levels):
        name = _sh(["sysctl", "-n", f"hw.perflevel{i}.name"]) or f"level{i}"
        count = _sh(["sysctl", "-n", f"hw.perflevel{i}.physicalcpu"])
        if count:
            tiers[name.lower()] = int(count)
    if tiers:
        info["core_tiers"] = tiers
    raw = _sh(["system_profiler", "SPDisplaysDataType", "-json"], timeout=20)
    try:
        gpu = json.loads(raw)["SPDisplaysDataType"][0]
        info["gpu"] = gpu.get("sppci_model")
        info["gpu_cores"] = gpu.get("sppci_cores")
    except Exception:
        pass
    info["power_source"] = _sh(["pmset", "-g", "ps"]).splitlines()[0] if shutil.which("pmset") else None
    info["low_power_mode"] = "lowpowermode 1" in _sh(["pmset", "-g"])
    return info


def _nvidia() -> list[dict]:
    if not shutil.which("nvidia-smi"):
        return []
    out = _sh(["nvidia-smi", "--query-gpu=name,memory.total,driver_version,power.limit,clocks.max.sm",
               "--format=csv,noheader,nounits"])
    gpus = []
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 5:
            gpus.append({"name": parts[0], "memory_mib": parts[1], "driver": parts[2],
                         "power_limit_w": parts[3], "max_sm_mhz": parts[4]})
    return gpus


def _versions() -> dict:
    mods = ["numpy", "pandas", "polars", "pyarrow", "scipy", "sklearn", "torch", "torchvision", "coremltools",
            "mlx", "cupy", "cudf", "triton", "xgboost", "ray"]
    out = {}
    for m in mods:
        try:
            out[m] = getattr(importlib.import_module(m), "__version__", "?")
        except Exception:
            pass
    tools = {"rustc": ["rustc", "--version"], "cargo": ["cargo", "--version"], "cc": ["cc", "--version"],
             "clang": ["clang", "--version"], "gcc": ["gcc", "--version"],
             "node": ["node", "--version"], "swift": ["swift", "--version"], "docker": ["docker", "--version"],
             "git": ["git", "--version"], "go": ["go", "version"]}
    for name, cmd in tools.items():
        if shutil.which(cmd[0]):
            out[name] = _sh(cmd).splitlines()[0] if _sh(cmd) else "?"
    return out


def _blas() -> str | None:
    try:
        import numpy as np
        cfg = np.show_config(mode="dicts")
        blas = cfg.get("Build Dependencies", {}).get("blas", {})
        return f"{blas.get('name')} {blas.get('version', '')}".strip()
    except Exception:
        return None


def collect() -> dict:
    torch_info = {}
    try:
        import torch
        torch_info = {"cuda": torch.cuda.is_available(), "mps": torch.backends.mps.is_available(),
                      "cuda_version": torch.version.cuda}
        if torch.cuda.is_available():
            torch_info["cuda_device"] = torch.cuda.get_device_name(0)
    except Exception:
        pass
    return {
        "hostname": platform.node(),
        "os": f"{platform.system()} {platform.release()}",
        "os_version": (platform.mac_ver()[0] if sys.platform == "darwin"
                       else platform.version() if sys.platform == "win32"
                       else _sh(["sh", "-c", ". /etc/os-release && echo $PRETTY_NAME"])),
        "arch": platform.machine(),
        "cpu": _cpu_model(),
        "logical_cpus": os.cpu_count(),
        "physical_cores": _physical_cores(),
        "memory_gb": _memory_gb(),
        "python": sys.version.split()[0],
        "blas": _blas(),
        "nvidia": _nvidia(),
        "torch": torch_info,
        "apple": _apple_details(),
        "versions": _versions(),
    }

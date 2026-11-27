"""Live telemetry without root: psutil for CPU/RAM, nvidia-smi for NVIDIA, ioreg for Apple GPUs."""
from __future__ import annotations

import platform
import re
import shutil
import subprocess
import sys
import time

import psutil

from ..models import NodeMetrics

GB = 1024 ** 3


def _run(cmd: list[str], timeout: float = 3) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def cpu_model() -> str:
    if sys.platform == "darwin":
        return _run(["sysctl", "-n", "machdep.cpu.brand_string"]).strip()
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


def os_name() -> str:
    if sys.platform == "darwin":
        return f"macOS {platform.mac_ver()[0]}"
    if sys.platform == "win32":
        build = int(platform.version().split(".")[-1] or 0)
        return f"Windows {'11' if build >= 22000 else '10'}"
    try:
        with open("/etc/os-release") as f:
            for line in f:
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return "Linux"


def nvidia() -> dict | None:
    """One sample from nvidia-smi, or None when there is no NVIDIA GPU."""
    if not shutil.which("nvidia-smi"):
        return None
    out = _run(["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw",
                "--format=csv,noheader,nounits"])
    line = out.strip().splitlines()[0] if out.strip() else ""
    parts = [p.strip() for p in line.split(",")]
    if len(parts) < 6:
        return None

    def num(x: str) -> float | None:
        try:
            return float(x)
        except ValueError:
            return None

    return {"name": parts[0], "util": num(parts[1]), "mem_used_mib": num(parts[2]), "mem_total_mib": num(parts[3]),
            "temp": num(parts[4]), "power": num(parts[5])}


def apple_gpu() -> dict | None:
    """Apple Silicon GPU utilisation and memory from the IOAccelerator registry entry (no sudo needed)."""
    if sys.platform != "darwin":
        return None
    out = _run(["ioreg", "-r", "-d", "1", "-c", "IOAccelerator"])
    util = re.search(r'"Device Utilization %"=(\d+)', out)
    mem = re.search(r'"In use system memory"=(\d+)', out)
    cores = re.search(r'"gpu-core-count"=(\d+)', out)
    if not util:
        return None
    return {"util": int(util.group(1)), "mem_used_bytes": int(mem.group(1)) if mem else None,
            "cores": int(cores.group(1)) if cores else None}


def apple_gpu_wired_limit_gb() -> float:
    """macOS lets the GPU wire about 2/3 of unified memory (3/4 above 36 GB) unless iogpu.wired_limit_mb is set."""
    total = psutil.virtual_memory().total / GB
    try:
        mb = int(_run(["sysctl", "-n", "iogpu.wired_limit_mb"]).strip() or 0)
    except ValueError:
        mb = 0
    if mb > 0:
        return round(mb / 1024, 1)
    return round(total * (0.75 if total > 36 else 2 / 3), 1)


class Telemetry:
    def __init__(self) -> None:
        psutil.cpu_percent(interval=None)  # prime: the first call always returns 0
        self._cache: tuple[float, NodeMetrics] | None = None

    def sample(self) -> NodeMetrics:
        now = time.monotonic()
        if self._cache and now - self._cache[0] < 0.8:  # one sample per second however many callers
            return self._cache[1]
        vm = psutil.virtual_memory()
        gpu_util = gpu_used = gpu_total = temp = power = None
        nv = nvidia()
        if nv:
            gpu_util = nv["util"] / 100 if nv["util"] is not None else None
            gpu_used = nv["mem_used_mib"] / 1024 if nv["mem_used_mib"] is not None else None
            gpu_total = nv["mem_total_mib"] / 1024 if nv["mem_total_mib"] is not None else None
            temp, power = nv["temp"], nv["power"]
        else:
            ag = apple_gpu()
            if ag:
                gpu_util = ag["util"] / 100
                gpu_used = ag["mem_used_bytes"] / GB if ag["mem_used_bytes"] is not None else None
                gpu_total = vm.total / GB
        m = NodeMetrics(
            gpu_utilization=gpu_util, gpu_memory_used_gb=gpu_used, gpu_memory_total_gb=gpu_total,
            cpu_utilization=psutil.cpu_percent(interval=None) / 100,
            ram_used_gb=(vm.total - vm.available) / GB, ram_total_gb=vm.total / GB,
            temperature_c=temp, power_w=power, uptime_s=time.time() - psutil.boot_time(),
        )
        self._cache = (now, m)
        return m

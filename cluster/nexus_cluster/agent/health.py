"""Node health checks. Each is fast, needs no root, and degrades to a warning rather than failing hard."""
from __future__ import annotations

import os
import platform
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from .. import __version__
from ..models import HealthCheck
from .telemetry import _run, apple_gpu, nvidia


def _powershell(script: str, timeout: float = 8) -> str:
    return _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=timeout)


def check_agent() -> HealthCheck:
    return HealthCheck(id="agent", title="Duet agent running", detail=f"v{__version__} · Python {platform.python_version()}")


def check_ssh() -> HealthCheck:
    try:
        with socket.create_connection(("127.0.0.1", 22), timeout=1):
            return HealthCheck(id="ssh", title="SSH server listening", detail="Port 22 accepts connections")
    except OSError:
        return HealthCheck(id="ssh", title="SSH server not listening", detail="Remote setup and runs need SSH on port 22",
                           status="warn")


def check_accelerator() -> HealthCheck:
    nv = nvidia()
    if nv:
        driver = _run(["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"]).strip()
        return HealthCheck(id="accel", title="NVIDIA GPU and driver", detail=f"{nv['name']} · driver {driver}")
    ag = apple_gpu()
    if ag:
        cores = f"{ag['cores']}-core " if ag.get("cores") else ""
        return HealthCheck(id="accel", title="Apple GPU (Metal)", detail=f"{cores}GPU visible to Metal")
    return HealthCheck(id="accel", title="No GPU found", detail="Only CPU jobs can be placed on this node", status="warn")


def check_sleep() -> HealthCheck:
    if sys.platform == "darwin":
        m = re.search(r"^\s*sleep\s+(\d+)", _run(["pmset", "-g"]), re.M)
        minutes = int(m.group(1)) if m else None
        if minutes == 0:
            return HealthCheck(id="sleep", title="Never sleeps", detail="System sleep is off (pmset sleep 0)")
        return HealthCheck(id="sleep", title="May sleep while idle", status="warn",
                           detail=f"System sleeps after {minutes} min idle: jobs pause when it does" if minutes else
                           "Could not read the sleep setting")
    if sys.platform == "win32":
        out = _run(["powercfg", "/query", "SCHEME_CURRENT", "SUB_SLEEP", "STANDBYIDLE"])
        m = re.search(r"Current AC Power Setting Index:\s*0x([0-9a-fA-F]+)", out)
        if m and int(m.group(1), 16) == 0:
            return HealthCheck(id="sleep", title="Never sleeps", detail="Power plan: sleep after Never (on AC)")
        if m:
            return HealthCheck(id="sleep", title="May sleep while idle", status="warn",
                               detail=f"Power plan sleeps after {int(m.group(1), 16) // 60} min on AC: jobs pause when it does")
        return HealthCheck(id="sleep", title="Sleep setting unknown", detail="Could not read the power plan", status="warn")
    state = _run(["systemctl", "is-enabled", "sleep.target"]).strip()
    if state == "masked":
        return HealthCheck(id="sleep", title="Never sleeps", detail="systemd sleep target masked")
    return HealthCheck(id="sleep", title="May sleep while idle", status="warn",
                       detail="Mask it with: sudo systemctl mask sleep.target suspend.target", detail_is_code=False)


def check_wake() -> HealthCheck | None:
    if sys.platform == "darwin":
        m = re.search(r"^\s*womp\s+(\d)", _run(["pmset", "-g"]), re.M)
        if m and m.group(1) == "1":
            return HealthCheck(id="wol", title="Wake for network access", detail="On")
        return HealthCheck(id="wol", title="Wake for network access off", detail="Turn it on in Energy settings",
                           status="warn")
    return None  # Windows and Linux need driver or root access to read reliably


def check_link() -> HealthCheck:
    """Speed of the interface carrying the default route; Wi-Fi is a warning."""
    speed, kind = None, None
    if sys.platform == "darwin":
        m = re.search(r"interface:\s*(\S+)", _run(["route", "-n", "get", "default"]))
        if m:
            iface = m.group(1)
            ports = re.findall(r"Hardware Port: (.+)\nDevice: (\S+)", _run(["networksetup", "-listallhardwareports"]))
            port = next((name for name, dev in ports if dev == iface), "")
            kind = "Wi-Fi" if "Wi-Fi" in port else "Ethernet"
            media = re.search(r"media:.*?\((\d+)(G?)base", _run(["ifconfig", iface]))
            if media:
                speed = int(media.group(1)) * (1000 if media.group(2) else 1)
    elif sys.platform == "win32":
        out = _powershell("Get-NetAdapter | Where-Object Status -eq 'Up' | Sort-Object ifIndex | "
                          "ForEach-Object { \"$($_.PhysicalMediaType)|$($_.LinkSpeed)\" }")
        for line in out.strip().splitlines():
            media, _, link = line.partition("|")
            if "802.3" in media or "802.11" in media:
                kind = "Wi-Fi" if "802.11" in media else "Ethernet"
                m = re.match(r"([\d.]+)\s*(G|M)bps", link.strip())
                if m:
                    speed = int(float(m.group(1)) * (1000 if m.group(2) == "G" else 1))
                break
    else:
        m = re.search(r"dev (\S+)", _run(["ip", "route", "show", "default"]))
        if m:
            iface = m.group(1)
            kind = "Wi-Fi" if Path(f"/sys/class/net/{iface}/wireless").exists() else "Ethernet"
            try:
                speed = int(Path(f"/sys/class/net/{iface}/speed").read_text().strip())
            except (OSError, ValueError):
                pass
    if kind == "Wi-Fi":
        return HealthCheck(id="link", title="On Wi-Fi", detail="Use wired Ethernet for cluster traffic", status="warn")
    if kind is None:
        return HealthCheck(id="link", title="Network link unknown", detail="Could not find the default route\'s interface",
                           status="warn")
    label = f"{speed // 1000} GbE" if speed and speed >= 1000 else (f"{speed} Mb/s" if speed else "speed unknown")
    return HealthCheck(id="link", title="Wired link", detail=f"{kind}, {label}",
                       status="pass" if not speed or speed >= 1000 else "warn")


def check_disk() -> HealthCheck:
    usage = shutil.disk_usage(Path.home())
    free_gb, pct = usage.free / 1024 ** 3, usage.free / usage.total
    status = "pass" if pct >= 0.10 else "warn"
    return HealthCheck(id="disk", title="Free disk space", detail=f"{free_gb:,.0f} GB free ({pct:.0%})", status=status)


def check_docker() -> HealthCheck | None:
    if not shutil.which("docker"):
        return None
    try:
        ok = subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True,
                            timeout=6).returncode == 0
    except (OSError, subprocess.SubprocessError):
        ok = False
    if ok:
        return HealthCheck(id="docker", title="Docker engine running", detail="Container jobs can run here")
    return HealthCheck(id="docker", title="Docker engine not running", detail="Start Docker Desktop to run container jobs",
                       status="warn")


def run_all() -> list[HealthCheck]:
    checks = [check_agent(), check_ssh(), check_accelerator(), check_sleep(), check_wake(), check_link(), check_disk(),
              check_docker()]
    return [c for c in checks if c is not None]

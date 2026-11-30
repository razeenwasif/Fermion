"""hosts.toml loading and remote command execution."""
from __future__ import annotations

import dataclasses
import os
import shlex
import subprocess
import tomllib
from pathlib import Path

SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ControlMaster=auto", "-o", "ControlPersist=120",
            "-o", f"ControlPath={Path.home() / '.ssh' / 'duetbench-%r@%h:%p'}"]


@dataclasses.dataclass
class Host:
    name: str
    ssh: str          # ssh destination (alias or user@host), or "local"
    repo: str         # duet-bench checkout on that host
    python: str       # interpreter with duetbench's deps installed
    cpu_slots: int
    gpu_slots: int
    lan_addr: str     # address other nodes use to reach it (for the network test)
    os: str = "posix" # "posix" (Linux/macOS) or "windows" (OpenSSH for Windows, cmd.exe shell)

    @property
    def local(self) -> bool:
        return self.ssh == "local"

    def command(self, args: list[str]) -> list[str]:
        """argv that runs ``python -m duetbench <args>`` on this host."""
        if self.local:
            return [os.path.expanduser(self.python), "-m", "duetbench", *args]
        if self.os == "windows":
            # The default OpenSSH-for-Windows shell is cmd.exe: no ~, no single quotes, and sshd already wraps
            # the line in quotes for cmd /c, so nested double quotes break it (paths here have no spaces).
            repo = self.repo.removeprefix("~/").removeprefix("~\\").replace("/", "\\")
            quoted = " ".join(f'"{a}"' if any(c in a for c in ' &|<>^"') else a for a in args)
            remote = f'cd /d %USERPROFILE%\\{repo} && {self.python} -m duetbench {quoted}'
        else:
            remote = f"cd {self.repo} && {self.python} -m duetbench {' '.join(shlex.quote(a) for a in args)}"
        return ["ssh", *SSH_OPTS, self.ssh, remote]

    def cwd(self) -> str | None:
        return os.path.expanduser(self.repo) if self.local else None

    def run(self, args: list[str], timeout: float = 3600) -> subprocess.CompletedProcess:
        return subprocess.run(self.command(args), cwd=self.cwd(), capture_output=True, text=True, timeout=timeout)

    def popen(self, args: list[str]) -> subprocess.Popen:
        return subprocess.Popen(self.command(args), cwd=self.cwd(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def load(path: str | Path) -> dict[str, Host]:
    p = Path(path).expanduser()
    if not p.exists():
        raise SystemExit(f"{p} not found — copy hosts.example.toml to hosts.toml and edit it")
    doc = tomllib.loads(p.read_text(encoding="utf-8"))
    hosts = {}
    for h in doc.get("host", []):
        slots = h.get("slots", {})
        windows = h.get("os", "posix").lower() == "windows"
        default_python = ".venv\\Scripts\\python.exe" if windows else ".venv/bin/python"
        hosts[h["name"]] = Host(name=h["name"], ssh=h.get("ssh", h["name"]), repo=h.get("repo", "~/duet-bench"),
                                python=h.get("python", default_python), cpu_slots=int(slots.get("cpu", 1)),
                                gpu_slots=int(slots.get("gpu", 0)), lan_addr=h.get("lan_addr", h["name"]),
                                os="windows" if windows else "posix")
    if not hosts:
        raise SystemExit(f"no [[host]] entries in {p}")
    return hosts

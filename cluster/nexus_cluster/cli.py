"""nexus: send work to the cluster from a terminal (or an agent) on the MacBook.

  nexus cpu python sweep.py --n 500          the first-choice CPU node (atlas), or wherever fits
  nexus gpu --gpu-mem 12 python train.py     a CUDA node (forge)
  nexus cpu --ask python sweep.py            a ticket: it waits until you accept it in Nexus or with nexus approve
  nexus jobs | nodes | tickets | logs <id> | stop <id> | outputs <id> [dir] | approve <id> | decline <id>

The current folder goes along as a project snapshot, and the log streams until the job ends; the exit code is the
job's. Everything nexus says itself goes to stderr, so stdout is the job's log.
"""
from __future__ import annotations

import argparse
import contextlib
import gzip
import hashlib
import io
import json
import os
import re
import secrets
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

import httpx

from .models import clean_cache_paths

PORT = 7420
COORDINATOR_SSH_HOST = "mini"
# The same as SKIP_DIRS and SKIP_FILES in src/lib/snapshot.ts: rebuilt on the node, or never needed there.
SKIP_DIRS = {".git", ".hg", ".svn", ".venv", "venv", "env", "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache",
             ".ruff_cache", ".ipynb_checkpoints", ".idea", ".vscode", "outputs", "wandb", ".DS_Store"}
SKIP_FILES = {".DS_Store", "Thumbs.db"}
SECRETS = re.compile(r"^\.env(\..*)?$")
# The coordinator holds a snapshot in memory to push it to a node, and atlas has 16 GB.
MAX_RAW_BYTES = 1 << 30
MAX_SNAPSHOT_BYTES = 256 << 20
ENDED = ("finished", "failed", "cancelled")
FOLLOW_END_S = 15       # the log can end a moment before the coordinator hears that the job has
SAFE_ARG = re.compile(r"^[\w@%+=:,./-]+$")


class CliError(Exception):
    """Something to tell the user, without a traceback."""


def say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


# ── connecting ────────────────────────────────────────────────────────────
def coordinator_url(explicit: str | None) -> str:
    url = explicit or os.environ.get("NEXUS_COORDINATOR")
    if url:
        return url.rstrip("/")
    try:   # an SSH alias like mini isn't a DNS name; deploy.sh reads it the same way
        out = subprocess.run(["ssh", "-G", COORDINATOR_SSH_HOST], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        out = ""
    host = next((line.split()[1] for line in out.splitlines() if line.startswith("hostname ")), None)
    if host and host != COORDINATOR_SSH_HOST:
        return f"http://{host}:{PORT}"
    return f"http://127.0.0.1:{PORT}"


def read_token() -> str:
    token = os.environ.get("NEXUS_TOKEN")
    named = os.environ.get("NEXUS_TOKEN_FILE")
    if not token and named:      # an agent's request-only token: if it's missing, never fall back to the full one
        path = Path(named).expanduser()
        if not path.exists():
            raise CliError(f"$NEXUS_TOKEN_FILE points at {path}, which doesn't exist.")
        return path.read_text().strip()
    token = token or os.environ.get("DUET_TOKEN")
    path = Path.home() / ".duet" / "token"
    if not token and path.exists():
        token = path.read_text().strip()
    if not token:
        raise CliError("No cluster token: set NEXUS_TOKEN, or run scripts/deploy.sh token.")
    return token


def connect(explicit_url: str | None) -> httpx.Client:
    return httpx.Client(base_url=coordinator_url(explicit_url), headers={"Authorization": f"Bearer {read_token()}"},
                        timeout=httpx.Timeout(30, connect=5))


def call(client: httpx.Client, method: str, path: str, **kw) -> httpx.Response:
    try:
        r = client.request(method, path, **kw)
    except httpx.TransportError as e:
        raise CliError(f"Can't reach the coordinator at {client.base_url}: {e}") from None
    if r.status_code == 401:
        raise CliError("The coordinator refused the cluster token.")
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail")
        except ValueError:
            detail = None
        raise CliError(str(detail or f"{method} {path} failed ({r.status_code})"))
    return r


# ── project snapshots ─────────────────────────────────────────────────────
def project_files(folder: Path) -> list[str]:
    """Paths to send, relative to `folder`: what git would track when it's a repo (so ignored data stays home)."""
    try:
        out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=folder,
                             capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        out = None
    if out and out.returncode == 0:
        return [p for p in out.stdout.split("\0") if p]
    found = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        found += [(Path(root) / f).relative_to(folder).as_posix() for f in files]
    return found


def keep(rel: str) -> bool:
    *dirs, name = rel.split("/")
    return not (any(d in SKIP_DIRS for d in dirs) or name in SKIP_FILES or SECRETS.match(name))


def build_snapshot(folder: Path) -> tuple[bytes, str, int]:
    """A deterministic .tar.gz of the project (sorted, mtime 0, so an unchanged folder isn't sent again): body, sha256, files."""
    if folder == Path.home():
        raise CliError("That's your home folder. Run from the project's folder, or pass --no-project.")
    files: list[tuple[str, Path, os.stat_result]] = []
    for rel in sorted(p for p in project_files(folder) if keep(p)):
        path = folder / rel
        try:
            st = path.lstat()
        except OSError:          # git still lists a tracked file you've deleted
            continue
        if stat.S_ISREG(st.st_mode):   # a symlink could point anywhere outside the project
            files.append((rel, path, st))
    if not files:
        raise CliError(f"There's nothing to send in {folder}. Pass --no-project to run without a project.")
    raw = sum(st.st_size for _, _, st in files)
    if raw > MAX_RAW_BYTES:
        biggest = ", ".join(rel for rel, _, _ in sorted(files, key=lambda f: -f[2].st_size)[:3])
        raise CliError(f"The project is {raw / (1 << 30):.1f} GB, over the {MAX_RAW_BYTES >> 30} GB limit. "
                       f"The largest files are {biggest}. Leave datasets out (.gitignore) and fetch them in the job.")
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0) as gz, tarfile.open(fileobj=gz, mode="w") as tar:
        for rel, path, st in files:
            info = tarfile.TarInfo(rel)
            info.size = st.st_size
            info.mode = 0o755 if st.st_mode & stat.S_IXUSR else 0o644
            with path.open("rb") as f:
                tar.addfile(info, f)
    body = buf.getvalue()
    if len(body) > MAX_SNAPSHOT_BYTES:
        raise CliError(f"The snapshot is {len(body) >> 20} MB compressed, over the {MAX_SNAPSHOT_BYTES >> 20} MB limit. "
                       "Leave datasets out (.gitignore) and fetch them in the job.")
    return body, hashlib.sha256(body).hexdigest(), len(files)


def upload_snapshot(client: httpx.Client, body: bytes, digest: str) -> None:
    try:
        if client.get(f"/v1/projects/{digest}").status_code == 200:
            return
    except httpx.TransportError as e:
        raise CliError(f"Can't reach the coordinator at {client.base_url}: {e}") from None
    call(client, "PUT", f"/v1/projects/{digest}", content=body, timeout=httpx.Timeout(600, connect=5))


# ── running ───────────────────────────────────────────────────────────────
def join_command(args: list[str]) -> str:
    """One argument is already a shell string. Several are quoted so sh (mini) and cmd.exe (forge) both read them."""
    if len(args) == 1:
        return args[0]
    return " ".join(a if SAFE_ARG.match(a) else '"' + a.replace('"', '\\"') + '"' for a in args)


def checked_cache(paths: list[str], folder: Path | None) -> list[str]:
    """A snapshot's own files can't be kept: the next job would get last time's copies instead of your code."""
    try:
        cleaned = clean_cache_paths(paths)
    except ValueError as e:
        raise CliError(str(e)) from None
    sent = [p for p in project_files(folder) if keep(p)] if cleaned and folder else []
    for rel in cleaned:
        if any(p == rel or p.startswith(f"{rel}/") for p in sent):
            raise CliError(f"--cache {rel}: that folder is part of the snapshot. Add it to .gitignore first, so only the job makes it.")
    return cleaned


def run(args: argparse.Namespace, client_for) -> int:
    words = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not words:
        raise CliError(f"What should it run? nexus {args.action} python train.py")
    if args.memory_gb < 0 or args.cpus < 1 or (args.limit is not None and args.limit <= 0):
        raise CliError("--mem can't be negative, --cpus starts at 1, and --limit must be positive.")
    if args.cache and args.no_project:
        raise CliError("--cache keeps a project's folders, so it needs a project: drop --no-project.")
    gpu = args.action == "gpu"
    folder = args.dir.expanduser().resolve()
    command = join_command(words)
    spec = {"name": args.name or (folder.name if not args.no_project else words[0]), "command": command,
            "accelerator": args.accelerator if gpu else "cpu", "gpu_memory_gb": args.gpu_memory_gb if gpu else 0,
            "memory_gb": args.memory_gb, "cpus": args.cpus, "time_limit_hours": args.limit, "node": args.on,
            "notify": args.notify, "hold": args.ask, "requested_by": args.requester or os.environ.get("NEXUS_REQUESTER", ""),
            "cache": checked_cache(args.cache, None if args.no_project else folder)}
    client = client_for()
    p = call(client, "POST", "/v1/jobs/preview", json=spec).json()
    say(f"→ {p['title']} · {p['start']}: {p['reason']}")
    if p["start"] == "never":
        return 2
    if args.dry_run:
        return 0
    if not args.no_project:
        body, digest, files = build_snapshot(folder)
        say(f"  {folder.name}: {files} files, {len(body) / (1 << 20):.1f} MB")
        upload_snapshot(client, body, digest)
        spec |= {"project": digest, "project_name": folder.name, "project_path": str(folder), "project_files": files}
    job = call(client, "POST", "/v1/jobs", json=spec).json()[0]
    say(f"  {job['id']}")
    if args.ask and job.get("status") != "held":     # an older coordinator ignores hold: don't let it run unasked
        call(client, "POST", f"/v1/jobs/{job['id']}/stop")
        raise CliError("This coordinator can't hold jobs yet, so the job was stopped. Deploy the current backend.")
    if job.get("status") == "held":
        say(f"  Waiting for your answer: accept it in Nexus, or nexus approve {job['id']}.")
    elif p["start"] == "queued" and not args.detach:
        say(f"  It hasn't started yet. Ctrl-C leaves it queued; nexus stop {job['id']} cancels it.")
    if args.detach:
        print(job["id"])
        return 0
    return follow(client, job["id"])


def follow(client: httpx.Client, job_id: str) -> int:
    """Stream a job's log until it ends. The exit code is the job's. Ctrl-C leaves it running."""
    try:
        with client.stream("GET", f"/v1/jobs/{job_id}/logs", timeout=httpx.Timeout(30, connect=5, read=None)) as r:
            if r.status_code != 200:
                call(client, "GET", f"/v1/jobs/{job_id}")
                raise CliError(f"The log of {job_id} isn't available ({r.status_code}).")
            for line in r.iter_lines():
                if line.startswith("event: end"):
                    break
                if line.startswith("data: "):
                    print(json.loads(line[6:]), flush=True)
    except KeyboardInterrupt:
        say(f"\n{job_id} keeps running. nexus logs {job_id} follows it again; nexus stop {job_id} ends it.")
        return 130
    except httpx.TransportError as e:
        raise CliError(f"Lost the log ({e}). {job_id} keeps running: nexus logs {job_id}") from None
    deadline = time.time() + FOLLOW_END_S
    job = call(client, "GET", f"/v1/jobs/{job_id}").json()
    while job["status"] not in ENDED and time.time() < deadline:
        time.sleep(0.3)
        job = call(client, "GET", f"/v1/jobs/{job_id}").json()
    if job["status"] not in ENDED:
        say(f"{job_id} is still {job['status']}: nexus logs {job_id}")
        return 1
    took = f" in {job['finished_at'] - job['started_at']:.0f} s" if job.get("started_at") and job.get("finished_at") else ""
    say(f"{job_id} {job['status']} on {job.get('node') or 'no node'}{took}. {job.get('reason') or ''}".rstrip())
    if job["status"] == "finished":
        return 0
    return job.get("exit_code") or 1


# ── looking and fetching ──────────────────────────────────────────────────
def show_jobs(client: httpx.Client, everything: bool) -> int:
    jobs = call(client, "GET", "/v1/jobs").json()
    active = [j for j in jobs if j["status"] not in ENDED]
    ended = [j for j in jobs if j["status"] in ENDED]
    for j in active + (ended if everything else ended[:10]):
        print(f"{j['id']:<12} {j['status']:<10} {j.get('node') or j.get('pin_node') or '-':<8} {j['name'][:32]:<32} {j.get('reason') or ''}")
    return 0


def show_tickets(client: httpx.Client) -> int:
    for j in call(client, "GET", "/v1/jobs").json():
        if j["status"] == "held":
            print(f"{j['id']:<12} from {j.get('requested_by') or 'unnamed'}: {j['command']}")
    return 0


def show_nodes(client: httpx.Client) -> int:
    for n in call(client, "GET", "/v1/cluster").json()["nodes"]:
        role = " · CPU first" if n.get("cpu_first") else ""
        print(f"{n['name']:<8} {'online' if n['online'] else 'offline':<8} {n['cpu_threads']:>3} threads · {n['ram_gb']:g} GB RAM"
              f" · {n['gpu_memory_gb']:g} GB GPU · {n['hardware']}{role}")
    return 0


def fetch_outputs(client: httpx.Client, job_id: str, dest: Path | None) -> int:
    dest = (dest or Path("nexus-outputs")).expanduser()
    with tempfile.TemporaryFile() as tmp:
        try:
            with client.stream("GET", f"/v1/jobs/{job_id}/outputs", timeout=httpx.Timeout(600, connect=5)) as r:
                if r.status_code != 200:
                    r.read()
                    try:
                        detail = r.json().get("detail")
                    except ValueError:
                        detail = None
                    raise CliError(str(detail or f"No outputs for {job_id} ({r.status_code})."))
                for chunk in r.iter_bytes():
                    tmp.write(chunk)
        except httpx.TransportError as e:
            raise CliError(f"Can't reach the coordinator at {client.base_url}: {e}") from None
        tmp.seek(0)
        dest.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=tmp) as tar:
            tar.extractall(dest, filter="data")     # refuses absolute paths, .. and device files
    print(dest / job_id)      # the agent packs them under a folder named for the job
    return 0


# ── the command line ──────────────────────────────────────────────────────
def _default_node_id() -> str:
    raw = socket.gethostname().split(".")[0].lower()
    return re.sub(r"[^a-z0-9_-]", "-", raw).strip("-") or "local"


def init_cluster(args: argparse.Namespace) -> int:
    data_dir = Path(args.dir).expanduser()
    cfg_path = data_dir / "cluster.toml"
    token_path = data_dir / "token"
    if cfg_path.exists() and not args.force:
        raise CliError(f"{cfg_path} already exists (pass --force to overwrite).")
    node_id = re.sub(r"[^a-z0-9_-]", "-", (args.node or _default_node_id()).lower()).strip("-") or "local"
    data_dir.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(data_dir, 0o700)

    token_note = "no token (open LAN)"
    if not args.no_token:
        if args.force or not token_path.exists():
            token_path.write_text(secrets.token_urlsafe(32) + "\n", encoding="utf-8")
            with contextlib.suppress(OSError):
                os.chmod(token_path, 0o600)
            token_note = f"generated {token_path}"
        else:
            token_note = f"kept {token_path}"

    cfg_path.write_text(
        f'# Generated by `nexus init`\n'
        f'interconnect = "local"\n\n'
        f'[[node]]\n'
        f'id = "{node_id}"\n'
        f'name = "{node_id}"\n'
        f'role = "head"\n'
        f'accent = "copper"\n'
        f'url = "http://127.0.0.1:{args.port}"\n'
        f'cpu_first = true\n',
        encoding="utf-8",
    )
    say(f"Initialized Nexus cluster config at {cfg_path} ({token_note}).")
    say(f"Next: nexus-agent --id {node_id} --role head --port {args.port}")
    say(f"      nexus-coordinator --config {cfg_path}")
    return 0


def cloud_login(args: argparse.Namespace, client: httpx.Client | None = None) -> int:
    relay_url = (args.relay or os.environ.get("NEXUS_CLOUD_URL") or "https://cloud.nexus-cluster.dev").rstrip("/")
    cfg_dir = Path(args.config_dir).expanduser()
    cluster_name = args.name or _default_node_id()
    own_client = client is None
    c = client or httpx.Client(base_url=relay_url, timeout=15)
    try:
        try:
            start = c.post("/api/v1/auth/device/start", json={"cluster_name": cluster_name})
            start.raise_for_status()
        except httpx.HTTPError as e:
            raise CliError(f"Could not contact Nexus Cloud Relay at {relay_url}: {e}") from None
        data = start.json()
        device_code = str(data["device_code"])
        user_code = str(data["user_code"])
        verify_url = data.get("verification_url")
        say(f"Pair code: {user_code}")
        if verify_url:
            say(f"Approve at: {verify_url}")

        deadline = time.monotonic() + max(1.0, float(args.timeout))
        while time.monotonic() < deadline:
            try:
                poll = c.post("/api/v1/auth/device/poll", json={"device_code": device_code})
                poll.raise_for_status()
            except httpx.HTTPError as e:
                raise CliError(f"Pairing poll failed: {e}") from None
            p = poll.json()
            status = p.get("status")
            if status == "approved":
                cfg_dir.mkdir(parents=True, exist_ok=True)
                with contextlib.suppress(OSError):
                    os.chmod(cfg_dir, 0o700)
                out_path = cfg_dir / "cloud.json"
                out_path.write_text(json.dumps({
                    "relay_url": relay_url,
                    "cluster_id": p["cluster_id"],
                    "cluster_token": p["cluster_token"],
                    "tenant_id": p.get("tenant_id"),
                }, indent=2) + "\n", encoding="utf-8")
                with contextlib.suppress(OSError):
                    os.chmod(out_path, 0o600)
                say(f"Paired cluster {p['cluster_id']} -> {out_path}")
                return 0
            if status in ("expired", "denied"):
                raise CliError(f"Pairing {status}.")
            time.sleep(max(0.01, float(args.poll_interval)))
        raise CliError("Pairing timed out.")
    finally:
        if own_client:
            c.close()


def cloud_logout(args: argparse.Namespace) -> int:
    out_path = Path(args.config_dir).expanduser() / "cloud.json"
    if out_path.exists():
        out_path.unlink()
        say(f"Removed {out_path}")
    else:
        say("Not paired with Nexus Cloud.")
    return 0


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="nexus", description="Send work to the cluster.")
    ap.add_argument("--coordinator", help=f"http://<host>:{PORT} (default: $NEXUS_COORDINATOR, then the SSH host {COORDINATOR_SSH_HOST})")
    sub = ap.add_subparsers(dest="action", required=True)
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--cpus", type=int, default=4, help="CPU threads to reserve (default 4)")
    shared.add_argument("--mem", dest="memory_gb", type=float, default=0, metavar="GB", help="RAM to reserve; say so for anything large")
    shared.add_argument("--on", metavar="NODE", help="run only on this node, and wait for it")
    shared.add_argument("--name", help="the job's name (default: the folder's)")
    shared.add_argument("--limit", type=float, metavar="HOURS", help="stop it after this long")
    shared.add_argument("--dir", type=Path, default=Path("."), help="the project folder (default: here)")
    shared.add_argument("--no-project", action="store_true", help="send no files")
    shared.add_argument("--cache", action="append", default=[], metavar="FOLDER",
                        help="keep this folder for the project's next job on that node, like node_modules (repeatable)")
    shared.add_argument("--notify", action="store_true", help="notify when it finishes (a failure always does)")
    shared.add_argument("--detach", action="store_true", help="print the job's id and return")
    shared.add_argument("--dry-run", action="store_true", help="say where it would run, and stop")
    shared.add_argument("--ask", action="store_true", help="a ticket: wait until it's accepted before queueing")
    shared.add_argument("--from", dest="requester", metavar="NAME", help="who is asking, shown on the ticket (default: $NEXUS_REQUESTER)")
    shared.add_argument("command", nargs=argparse.REMAINDER, help="what to run")
    sub.add_parser("cpu", parents=[shared], help="run on the CPU node")
    g = sub.add_parser("gpu", parents=[shared], help="run on a GPU")
    g.add_argument("--gpu-mem", dest="gpu_memory_gb", type=float, default=4, metavar="GB", help="GPU memory to reserve (default 4)")
    g.add_argument("--apple", dest="accelerator", action="store_const", const="appleGPU", default="cuda",
                   help="the Apple GPU instead of CUDA")
    jobs = sub.add_parser("jobs", help="what's queued, running and recently ended")
    jobs.add_argument("--all", action="store_true", help="every job the coordinator returns, not the last 10 ended")
    sub.add_parser("nodes", help="the machines, and what they can hold")
    sub.add_parser("tickets", help="jobs waiting for your answer")
    approve = sub.add_parser("approve", help="accept a ticket")
    approve.add_argument("job")
    decline = sub.add_parser("decline", help="decline a ticket")
    decline.add_argument("job")
    decline.add_argument("--reason", default="", help="shown to whoever asked")
    logs = sub.add_parser("logs", help="follow a job's log")
    logs.add_argument("job")
    stop = sub.add_parser("stop", help="stop a job")
    stop.add_argument("job")
    out = sub.add_parser("outputs", help="download what a job wrote to $DUET_OUTPUT_DIR")
    out.add_argument("job")
    out.add_argument("dest", nargs="?", type=Path, help="unpack into <dest>/<job> (default: nexus-outputs/<job>)")
    init_p = sub.add_parser("init", help="generate a starter cluster.toml and bearer token")
    init_p.add_argument("--dir", default=str(Path.home() / ".duet"), help="cluster config directory (default: ~/.duet)")
    init_p.add_argument("--node", help="node id for this machine (default: hostname)")
    init_p.add_argument("--port", type=int, default=7421, help="agent port (default: 7421)")
    init_p.add_argument("--no-token", action="store_true", help="skip generating a bearer token")
    init_p.add_argument("--force", action="store_true", help="overwrite existing cluster.toml and token")
    login_p = sub.add_parser("login", help="pair this coordinator with Fermion-Pro Cloud Relay")
    login_p.add_argument("--relay", help="Fermion Cloud Relay URL (default: $NEXUS_CLOUD_URL)")
    login_p.add_argument("--config-dir", default=str(Path.home() / ".nexus"), help="directory for cloud.json (default: ~/.nexus)")
    login_p.add_argument("--name", help="display name for this cluster")
    login_p.add_argument("--poll-interval", type=float, default=2.0, help="seconds between pairing polls")
    login_p.add_argument("--timeout", type=float, default=300.0, help="pairing timeout in seconds")
    logout_p = sub.add_parser("logout", help="remove Fermion-Pro Cloud Relay pairing credentials")
    logout_p.add_argument("--config-dir", default=str(Path.home() / ".nexus"), help="directory for cloud.json (default: ~/.nexus)")
    return ap


def main(argv: list[str] | None = None, client: httpx.Client | None = None) -> int:
    """`client` is for tests. The exit code is the job's when nexus followed one."""
    args = parser().parse_args(argv)

    def client_for() -> httpx.Client:
        return client or connect(args.coordinator)
    try:
        if args.action in ("cpu", "gpu"):
            code = run(args, client_for)
        elif args.action == "jobs":
            code = show_jobs(client_for(), args.all)
        elif args.action == "nodes":
            code = show_nodes(client_for())
        elif args.action == "tickets":
            code = show_tickets(client_for())
        elif args.action == "approve":
            job = call(client_for(), "POST", f"/v1/jobs/{args.job}/approve").json()
            say(f"{job['id']}: accepted")
            code = 0
        elif args.action == "decline":
            job = call(client_for(), "POST", f"/v1/jobs/{args.job}/decline", params={"reason": args.reason}).json()
            say(f"{job['id']}: {job.get('reason') or job['status']}")
            code = 0
        elif args.action == "logs":
            code = follow(client_for(), args.job)
        elif args.action == "stop":
            job = call(client_for(), "POST", f"/v1/jobs/{args.job}/stop").json()
            say(f"{job['id']}: {job.get('reason') or job['status']}")
            code = 0
        elif args.action == "init":
            code = init_cluster(args)
        elif args.action == "login":
            code = cloud_login(args, client=client)
        elif args.action == "logout":
            code = cloud_logout(args)
        else:
            code = fetch_outputs(client_for(), args.job, args.dest)
    except CliError as e:
        say(f"nexus: {e}")
        return 1
    return code


if __name__ == "__main__":
    sys.exit(main())

"""Web & cloud-native development: Node HTTP serving, TypeScript builds, Docker builds, JSON APIs."""
from __future__ import annotations

import gzip
import json
import os
import random
import socket
import subprocess
import time
from pathlib import Path

from ..core import IS_WINDOWS, Context, Skip, bench, cpu_count, measure, need_tool, run, time_cmd

SERVER_JS = r"""
const cluster = require('node:cluster');
const http = require('node:http');
const workers = parseInt(process.argv[2] || '1', 10);
const port = parseInt(process.argv[3] || '8099', 10);
const items = Array.from({length: 50}, (_, i) => ({id: i, name: 'item-' + i, price: i * 1.25, tags: ['a', 'b', 'c']}));
if (cluster.isPrimary && workers > 1) {
  for (let i = 0; i < workers; i++) cluster.fork();
} else {
  http.createServer((req, res) => {
    const body = JSON.stringify({ok: true, path: req.url, t: Date.now(), items});
    res.writeHead(200, {'content-type': 'application/json'});
    res.end(body);
  }).listen(port);
}
"""

LOAD_JS = r"""
const http = require('node:http');
const [port, conns, seconds] = process.argv.slice(2).map(Number);
const agent = new http.Agent({keepAlive: true, maxSockets: conns});
let done = 0; const lat = []; const end = Date.now() + seconds * 1000;
function one() {
  if (Date.now() > end) return Promise.resolve();
  const t0 = process.hrtime.bigint();
  return new Promise((resolve) => {
    http.get({host: '127.0.0.1', port, path: '/api/items', agent}, (res) => {
      res.resume(); res.on('end', () => { done++; lat.push(Number(process.hrtime.bigint() - t0) / 1e6); resolve(); });
    }).on('error', () => resolve());
  }).then(one);
}
const t0 = Date.now();
Promise.all(Array.from({length: conns}, one)).then(() => {
  lat.sort((a, b) => a - b);
  const s = (Date.now() - t0) / 1000;
  console.log(JSON.stringify({rps: done / s, p50: lat[Math.floor(lat.length * 0.5)], p99: lat[Math.floor(lat.length * 0.99)]}));
  process.exit(0);
});
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_port(port: int, timeout: float = 10) -> None:
    end = time.time() + timeout
    while time.time() < end:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.05)
    raise RuntimeError(f"server on {port} did not start")


@bench("web.node_http", "Node.js JSON API: requests/s, 1 process and all cores", tools=["node"])
def node_http(ctx: Context) -> None:
    d = ctx.tmp()
    (d / "server.js").write_text(SERVER_JS)
    (d / "load.js").write_text(LOAD_JS)
    seconds = ctx.size(8, 2)
    for label, workers in (("1proc", 1), ("cluster", max(cpu_count() // 2, 1))):
        port = _free_port()
        server = subprocess.Popen(["node", "server.js", str(workers), str(port)], cwd=d,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            _wait_port(port)
            time.sleep(0.3 if workers > 1 else 0)
            run(["node", "load.js", str(port), "64", "1"], cwd=d)  # warm-up
            # One Node load generator saturates around one core, so the clustered server gets several.
            loaders = 1 if workers == 1 else max(2, cpu_count() // 4)
            procs = [subprocess.Popen(["node", "load.js", str(port), str(64 // loaders), str(seconds)], cwd=d,
                                      stdout=subprocess.PIPE, text=True) for _ in range(loaders)]
            rs = [json.loads(p.communicate(timeout=seconds + 60)[0].strip().splitlines()[-1]) for p in procs]
        finally:
            server.terminate()
            server.wait(timeout=10)
        ctx.record(f"rps_{label}", sum(r["rps"] for r in rs), "req/s", higher=True)
        ctx.record(f"p99_{label}", max(r["p99"] for r in rs), "ms", higher=False)
    ctx.note("cluster_workers", max(cpu_count() // 2, 1))
    ctx.note("load_generators", max(2, cpu_count() // 4))


def _ts_project(root: Path, modules: int) -> None:
    src = root / "src"
    src.mkdir(parents=True)
    for i in range(modules):
        deps = [j for j in range(max(0, i - 3), i)]
        imports = "\n".join(f"import {{ Service{j}, Model{j} }} from './m{j}';" for j in deps)
        uses = " + ".join(f"new Service{j}().total([])" for j in deps) or "0"
        src.joinpath(f"m{i}.ts").write_text(f"""{imports}
export interface Model{i} {{ id: number; name: string; tags: string[]; meta?: Record<string, unknown> }}
export type Result{i}<T> = {{ ok: true; value: T }} | {{ ok: false; error: string }};
export class Service{i}<T extends Model{i} = Model{i}> {{
  private cache = new Map<number, T>();
  put(item: T): Result{i}<T> {{ this.cache.set(item.id, item); return {{ ok: true, value: item }}; }}
  find(pred: (t: T) => boolean): T[] {{ return [...this.cache.values()].filter(pred); }}
  total(xs: number[]): number {{ return xs.reduce((a, b) => a + b, 0) + ({uses}); }}
  async load(ids: number[]): Promise<Array<Result{i}<T>>> {{
    return Promise.all(ids.map(async (id) => this.cache.has(id) ? {{ ok: true as const, value: this.cache.get(id)! }} : {{ ok: false as const, error: `missing ${{id}}` }}));
  }}
}}
""")
    src.joinpath("index.ts").write_text("\n".join(f"export * from './m{i}';" for i in range(modules)))
    root.joinpath("tsconfig.json").write_text(json.dumps({"compilerOptions": {
        "target": "ES2022", "module": "ESNext", "moduleResolution": "Bundler", "strict": True,
        "outDir": "dist", "declaration": True, "skipLibCheck": True}, "include": ["src"]}))


def _npm() -> str:
    import shutil
    return shutil.which("npm") or "npm"   # resolves npm.cmd on Windows


def _shim(name: str) -> str:
    """npm puts .cmd launchers in node_modules/.bin on Windows."""
    return name + ".cmd" if IS_WINDOWS else name


def _node_tools(ctx: Context) -> Path:
    """typescript + esbuild installed once into .cache/node (needs network the first time)."""
    need_tool("npm")
    cache = ctx.cache("node")
    if not (cache / "node_modules" / ".bin" / _shim("tsc")).exists():
        ctx.log("installing typescript + esbuild into .cache/node (one-off)")
        (cache / "package.json").write_text('{"private": true}')
        try:
            run([_npm(), "install", "--no-audit", "--no-fund", "typescript@5", "esbuild@0"], cwd=cache, timeout=600)
        except Exception as e:
            raise Skip(f"could not install typescript/esbuild (offline?): {str(e).splitlines()[0]}")
    return cache / "node_modules" / ".bin"


@bench("web.ts_build", "TypeScript typecheck/emit and esbuild bundle of a 600-module app", tools=["node", "npm"])
def ts_build(ctx: Context) -> None:
    bin_dir = _node_tools(ctx)
    d = ctx.tmp()
    _ts_project(d, ctx.size(600, 120))
    reps = ctx.size(3, 1)
    ctx.record_time("tsc_typecheck", time_cmd([str(bin_dir / _shim("tsc")), "--noEmit", "-p", "."], cwd=d, repeats=reps))
    ctx.record_time("tsc_emit", time_cmd([str(bin_dir / _shim("tsc")), "-p", "."], cwd=d, repeats=reps))
    ctx.record_time("esbuild_bundle", time_cmd([str(bin_dir / _shim("esbuild")), "src/index.ts", "--bundle", "--minify",
                                                "--outfile=dist/bundle.js", "--log-level=error"], cwd=d, repeats=reps * 3))


DOCKERFILE = """
FROM python:3.12-slim AS build
WORKDIR /app
COPY app/ ./app/
RUN python -m compileall -q app && python -c "import app.gen as g; g.build()" && tar czf /out.tgz app
FROM python:3.12-slim
COPY --from=build /out.tgz /out.tgz
RUN tar xzf /out.tgz -C / && python -c "print('ok')"
"""


@bench("web.docker", "Docker multi-stage build (no cache) and container start latency", tools=["docker"])
def docker(ctx: Context) -> None:
    try:
        run(["docker", "info"], timeout=20)
    except Exception:
        raise Skip("docker daemon not running")
    denv: dict[str, str] = {}
    try:
        run(["docker", "pull", "-q", "python:3.12-slim"], timeout=600)  # excluded from timing
    except Exception as e:
        if "credentials" not in str(e):
            raise Skip(f"cannot pull python:3.12-slim: {str(e).splitlines()[0]}")
        # Docker Desktop's credential helper needs an interactive logon (fails over SSH on Windows).
        # Public images need no credentials, so use a config without the helper.
        # Leaving credsStore unset is not enough: the CLI falls back to the Desktop helper. Point it at a stub
        # helper that always answers "not found", which makes Docker pull public images anonymously.
        cfg = ctx.cache("docker-config")
        (cfg / "config.json").write_text('{"auths": {}, "credsStore": "anon"}')
        if IS_WINDOWS:
            (cfg / "docker-credential-anon.cmd").write_text(
                "@echo off\r\necho credentials not found in native keychain\r\nexit /b 1\r\n")
        else:
            helper = cfg / "docker-credential-anon"
            helper.write_text("#!/bin/sh\necho 'credentials not found in native keychain'\nexit 1\n")
            helper.chmod(0o755)
        denv = {"DOCKER_CONFIG": str(cfg), "PATH": str(cfg) + os.pathsep + os.environ.get("PATH", "")}
        ctx.note("docker_config", "no credential helper (SSH session)")
        try:
            run(["docker", "pull", "-q", "python:3.12-slim"], timeout=600, env=denv)
        except Exception as e2:
            raise Skip(f"cannot pull python:3.12-slim: {str(e2).splitlines()[0]}")
    d = ctx.tmp()
    app = d / "app"
    app.mkdir()
    (app / "__init__.py").write_text("")
    for i in range(ctx.size(3000, 300)):
        (app / f"mod{i}.py").write_text(f"def f{i}(x):\n    return sum(range(x)) + {i}\n" * 20)
    (app / "gen.py").write_text("import hashlib\ndef build():\n    h = hashlib.sha256()\n"
                                "    for i in range(2_000_000): h.update(i.to_bytes(8, 'little'))\n    print(h.hexdigest())\n")
    (d / "Dockerfile").write_text(DOCKERFILE)
    tag = "duetbench-web:latest"
    build = time_cmd(["docker", "build", "--no-cache", "-q", "-t", tag, "."], cwd=d, repeats=ctx.size(3, 1), timeout=1800,
                     env=denv)
    ctx.record_time("build_no_cache", build)
    start = measure(lambda: run(["docker", "run", "--rm", tag, "true"], env=denv), warmup=1, repeats=ctx.size(10, 3))
    ctx.record("container_start", start.median * 1e3, "ms", higher=False)
    ctx.note("arch", run(["docker", "version", "-f", "{{.Server.Arch}}"], env=denv)[1].stdout.strip())
    run(["docker", "rmi", "-f", tag], check=False, env=denv)


@bench("web.python_json", "Python JSON API work: encode/decode + gzip of typical payloads")
def python_json(ctx: Context) -> None:
    rng = random.Random(1)
    payload = [{"id": i, "user": f"user{i}", "email": f"u{i}@example.com", "score": rng.random(),
                "tags": [rng.choice("abcdef") for _ in range(5)], "active": i % 3 == 0,
                "address": {"city": "Canberra", "zip": f"{2600 + i % 100}"}} for i in range(ctx.size(200_000, 20_000))]
    raw = json.dumps(payload)
    mb = len(raw) / 1e6
    enc = measure(lambda: json.dumps(payload), repeats=ctx.repeats)
    dec = measure(lambda: json.loads(raw), repeats=ctx.repeats)
    gz = measure(lambda: gzip.compress(raw.encode(), compresslevel=6), repeats=ctx.repeats)
    ctx.record("json_encode", mb / enc.median, "MB/s", higher=True)
    ctx.record("json_decode", mb / dec.median, "MB/s", higher=True)
    ctx.record("gzip_level6", mb / gz.median, "MB/s", higher=True)
    try:
        import orjson
        enc2 = measure(lambda: orjson.dumps(payload), repeats=ctx.repeats)
        ctx.record("orjson_encode", mb / enc2.median, "MB/s", higher=True)
    except ImportError:
        pass

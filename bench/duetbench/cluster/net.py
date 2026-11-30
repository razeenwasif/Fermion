"""TCP throughput and round-trip time between two nodes (a dependency-free iperf-lite).

``duetbench net --a forge --b mini`` starts a server on b over SSH, runs the client on a against b's
lan_addr, and prints Gbit/s and RTT. This is the link split inference and data movement pay for.
"""
from __future__ import annotations

import json
import socket
import statistics
import threading
import time

CHUNK = 1 << 20


def serve(port: int, lifetime: float) -> None:
    srv = socket.create_server(("0.0.0.0", port), reuse_port=False)
    srv.settimeout(1.0)
    deadline = time.time() + lifetime

    def handle(conn: socket.socket) -> None:
        with conn:
            mode = conn.recv(1)
            if mode == b"U":            # upload: discard everything
                while conn.recv(CHUNK):
                    pass
            elif mode == b"P":          # ping-pong: echo single bytes
                while (b := conn.recv(1)):
                    conn.sendall(b)

    print(json.dumps({"listening": port}), flush=True)
    while time.time() < deadline:
        try:
            conn, _ = srv.accept()
        except socket.timeout:
            continue
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        threading.Thread(target=handle, args=(conn,), daemon=True).start()
    srv.close()


def client(host: str, port: int, seconds: float, streams: int = 4) -> dict:
    payload = b"\0" * CHUNK
    sent = [0] * streams

    def upload(i: int) -> None:
        with socket.create_connection((host, port), timeout=10) as s:
            s.sendall(b"U")
            end = time.time() + seconds
            while time.time() < end:
                s.sendall(payload)
                sent[i] += len(payload)

    t0 = time.time()
    threads = [threading.Thread(target=upload, args=(i,)) for i in range(streams)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = time.time() - t0

    rtts = []
    with socket.create_connection((host, port), timeout=10) as s:
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        s.sendall(b"P")
        for _ in range(500):
            t = time.perf_counter()
            s.sendall(b"x")
            s.recv(1)
            rtts.append((time.perf_counter() - t) * 1e3)
    return {"gbit_s": round(sum(sent) * 8 / elapsed / 1e9, 3), "streams": streams,
            "rtt_ms_p50": round(statistics.median(rtts), 3), "rtt_ms_p99": round(sorted(rtts)[int(len(rtts) * 0.99)], 3)}


def main(args) -> int:
    if args.serve:
        serve(args.port, lifetime=args.seconds * 3 + 30)
        return 0
    if args.connect:
        print(json.dumps(client(args.connect, args.port, args.seconds)))
        return 0
    from . import hosts as hostmod
    all_hosts = hostmod.load(args.hosts)
    if not (args.a and args.b):
        raise SystemExit("pass --a <client host> --b <server host>")
    a, b = all_hosts[args.a], all_hosts[args.b]
    server = b.popen(["net", "--serve", "--port", str(args.port), "--seconds", str(args.seconds)])
    try:
        line = server.stdout.readline()
        if "listening" not in line:
            raise SystemExit(f"server on {b.name} failed: {line}{server.stderr.read()[-500:]}")
        proc = a.run(["net", "--connect", b.lan_addr, "--port", str(args.port), "--seconds", str(args.seconds)], timeout=300)
        if proc.returncode != 0:
            raise SystemExit(f"client on {a.name} failed: {proc.stderr[-500:]}")
        result = json.loads(proc.stdout.strip().splitlines()[-1])
    finally:
        server.terminate()
    print(f"{a.name} → {b.name}: {result['gbit_s']} Gbit/s ({result['streams']} streams) · "
          f"RTT p50 {result['rtt_ms_p50']} ms, p99 {result['rtt_ms_p99']} ms")
    print(json.dumps({"a": a.name, "b": b.name, **result}))
    return 0

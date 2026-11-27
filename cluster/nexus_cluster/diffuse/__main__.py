"""python -m nexus_cluster.diffuse: the image server, as a Nexus serve on the GPU node (the coordinator starts it).
The gateway's secret comes from NEXUS_DIFFUSE_SECRET, so it isn't in the process list or the job's log;
NEXUS_DIFFUSE_ALLOW lists the addresses that may connect (the coordinator's)."""
from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path

import uvicorn

from .server import create_app


def main() -> None:
    p = argparse.ArgumentParser(prog="nexus-diffuse")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=7430)
    p.add_argument("--models", default=str(Path.home() / ".duet" / "models"))
    p.add_argument("--data", default=str(Path.home() / ".duet" / "diffuse"))
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    secret = os.environ.get("NEXUS_DIFFUSE_SECRET") or None
    if not secret:
        logging.warning("no NEXUS_DIFFUSE_SECRET: anyone who can reach port %d can run graphs", args.port)
    allow = {a.strip() for a in os.environ.get("NEXUS_DIFFUSE_ALLOW", "").split(",") if a.strip()} or None
    app = create_app(Path(args.models), Path(args.data), secret, allow=allow)
    print(f"nexus-diffuse listening on {args.host}:{args.port}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

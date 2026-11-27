"""python -m nexus_cluster.server --config cluster.toml [--port 7420] [--firebase-credentials key.json]"""
from __future__ import annotations

import argparse
import os
from pathlib import Path


def _default_ui_dir() -> Path | None:
    env = os.environ.get("NEXUS_UI_DIR")
    if env:
        p = Path(env).expanduser()
        return p if (p / "index.html").is_file() else None
    repo_dist = Path(__file__).resolve().parents[3] / "dist"
    return repo_dist if (repo_dist / "index.html").is_file() else None


def main() -> None:
    p = argparse.ArgumentParser(prog="nexus-coordinator")
    p.add_argument("--config", default=str(Path.home() / ".duet" / "cluster.toml"))
    p.add_argument("--token-file")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=7420)
    p.add_argument("--firebase-credentials", help="service-account JSON; turns on the Firestore bridge to the Nexus apps")
    p.add_argument("--firebase-project", help="override the project id in the credentials")
    p.add_argument("--ui", help="directory containing the built web UI (dist/) to serve directly")
    p.add_argument("--no-ui", action="store_true", help="disable serving the local web UI even if dist/ is present")
    p.add_argument("--cors-origin", action="append", default=[], help="allowed CORS origin for external UI dev servers")
    args = p.parse_args()

    import logging
    import uvicorn
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(name)s %(message)s")
    from .app import create_app
    from .config import load
    cfg = load(args.config, args.token_file)
    ui_dir = None if args.no_ui else (Path(args.ui).expanduser() if args.ui else _default_ui_dir())
    bridge = "on" if args.firebase_credentials else "off"
    ui_label = f"on ({ui_dir})" if ui_dir and (ui_dir / "index.html").is_file() else "off"
    print(f"nexus-coordinator on {args.host}:{args.port} · {len(cfg.nodes)} node(s) · auth {'on' if cfg.token else 'OFF'}"
          f" · Firestore bridge {bridge} · UI {ui_label}", flush=True)
    uvicorn.run(create_app(cfg, firebase_credentials=args.firebase_credentials, firebase_project=args.firebase_project,
                           port=args.port, ui_dir=ui_dir, cors_origins=args.cors_origin or None),
                host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

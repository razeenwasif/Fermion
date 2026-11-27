"""python -m duet.agent --id forge --role head --accent copper [--port 7421] [--token-file ~/.duet/token]"""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from ..accents import ACCENTS, NEUTRAL


def main() -> None:
    p = argparse.ArgumentParser(prog="duet-agent")
    p.add_argument("--id", required=True, help="node id, e.g. forge")
    p.add_argument("--name", help="display name (default: the id)")
    p.add_argument("--role", default="worker", choices=["head", "worker"])
    p.add_argument("--accent", default=NEUTRAL, choices=[*ACCENTS, NEUTRAL])
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=7421)
    p.add_argument("--token-file", default=str(Path.home() / ".duet" / "token"))
    args = p.parse_args()
    token_path = Path(args.token_file).expanduser()
    token = os.environ.get("DUET_TOKEN") or (token_path.read_text().strip() if token_path.exists() else None)

    import uvicorn
    from .app import create_app
    app = create_app(args.id, args.name or args.id, args.role, args.accent, token)
    print(f"duet-agent {args.id} on {args.host}:{args.port} · auth {'on' if token else 'OFF'}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

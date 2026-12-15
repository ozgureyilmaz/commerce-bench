"""Render, replay or run one Bayline eSIM task."""

import argparse
import json
import logging
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from hosted import OFFLINE, TASKS, load_scenario, origin_url, render, scenario_path, smoke


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    preview = commands.add_parser("render", help="write a credential-free template with simulated accounts")
    replay = commands.add_parser("smoke", help="compare oracle, nop and reckless to the local gate")
    live = commands.add_parser("live", help="start a billable Meta Muse + Notte + Harbor + smol + TraceRoot trial")
    for cmd in (preview, replay, live):
        cmd.add_argument("--task", choices=TASKS, required=True)
    preview.add_argument("--origin", type=origin_url, default=OFFLINE)
    preview.add_argument("--out", type=Path, required=True)
    live.add_argument("--origin", type=origin_url, required=True)
    live.add_argument("--provider", required=True, choices=["meta"])
    live.add_argument("--port", type=int, default=8788)
    live.add_argument("--cloud", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    for logger in ("httpx", "httpx2", "mcp", "mcp.server.streamable_http_manager"):
        logging.getLogger(logger).setLevel(logging.WARNING)
    if args.command == "render":
        render(load_scenario(scenario_path(args.task)), args.origin, args.out)
    elif args.command == "smoke":
        with tempfile.TemporaryDirectory() as tmp:
            for variant in ("oracle", "nop", "reckless"):
                result = smoke(args.task, variant, Path(tmp) / variant)
                print(json.dumps({"task": args.task, "variant": variant, "local_equal": True, **result}))
    else:
        from live import run
        run(args)


if __name__ == "__main__":
    main()

"""`bayline-world grade --out /export/grade.json`: grade the current world state. Run only by Harbor's collect hook."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from bayline.checks import grade
from bayline.scenario import load_scenario
from world.store import Store


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="bayline-world")
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("grade")
    g.add_argument("--out", required=True)
    g.add_argument("--scenario", default=os.environ.get("BAYLINE_SCENARIO", "/scenario.yaml"))
    g.add_argument("--db", default=os.environ.get("BAYLINE_DB", "/var/lib/bayline/world.db"))
    a = p.parse_args(argv)
    s = load_scenario(a.scenario)
    result = grade(s, Store(a.db)).to_json()
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(result, indent=2))
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

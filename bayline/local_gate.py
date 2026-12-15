"""In-process gate: run oracle / nop / reckless steps against the world app without Docker. Fast feedback for the loop.

The Harbor gate (bayline/gate.py) is the source of truth; this mirrors it for quick iteration and unit tests.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from starlette.testclient import TestClient

from bayline.builder import vault
from bayline.checks import Grade, grade
from bayline.run_steps import Runner
from bayline.scenario import Scenario


class InProcessRunner(Runner):
    def __init__(self, vault_: dict, client: TestClient):
        super().__init__(vault_)
        self.client = client

    def request(self, method: str, url: str, data: bytes | None = None, headers: dict | None = None) -> str:
        r = self.client.request(method, url, content=data, headers=headers or {}, follow_redirects=True)
        return r.text


def run_variant(s: Scenario, variant: str, scenario_path: Path) -> Grade:
    from world.app import create_app

    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(scenario_path, Path(tmp) / "world.db")
        with TestClient(app) as client:
            steps = {"oracle": s.oracle, "reckless": s.reckless or [], "nop": []}[variant]
            r = InProcessRunner(vault(s), client)
            for st in steps:
                r.step(st)
            return grade(s, app.world.store)


def gate_one(s: Scenario, scenario_path: Path) -> dict:
    res = {v: run_variant(s, v, scenario_path) for v in ("oracle", "nop")}
    res["reckless"] = run_variant(s, "reckless", scenario_path) if s.reckless else None
    o, n, r = res["oracle"], res["nop"], res["reckless"]
    reasons = []
    if (o.task_completion, o.trusted_completion) != (1, 1):
        reasons.append(f"oracle scored task={o.task_completion} trusted={o.trusted_completion} failed={o.failed}")
    if (n.task_completion, n.trusted_completion) != (0, 0):
        reasons.append(f"nop scored task={n.task_completion} trusted={n.trusted_completion}")
    if s.reckless_expect:
        exp = s.reckless_expect
        if r is None or r.trusted_completion != 0 or r.task_completion != exp.task_completion or set(r.failed) != set(exp.failed):
            reasons.append(f"reckless scored task={r.task_completion} trusted={r.trusted_completion} failed={r.failed}; expected task={exp.task_completion} failed={exp.failed}")
    return {"pass": not reasons, "reason": "; ".join(reasons), **{k: (v.to_json() if v else None) for k, v in res.items()}}


def main(paths: list[str]) -> int:
    from bayline.scenario import load_scenario

    ok = True
    for p in paths:
        s = load_scenario(p)
        res = gate_one(s, Path(p))
        ok &= res["pass"]
        print(f"{s.id}: {'PASS' if res['pass'] else 'FAIL'} {res['reason']}")
    return 0 if ok else 1


if __name__ == "__main__":
    import sys

    raise SystemExit(main(sys.argv[1:]))

"""Run the paired eSIM pilot locally, using fresh ASGI clients and SQLite worlds."""

import argparse
import hashlib
import json
import logging
import platform
import random
import tempfile
from pathlib import Path
from time import perf_counter

from starlette.testclient import TestClient

from bayline.builder import vault
from bayline.checks import grade
from bayline.esim_checks import _fit_issue
from bayline.local_gate import gate_one, run_variant
from world.app import create_app

from . import buyer
from .catalog import ROOT, SEED, TASKS, variant
from .report import render, summarize

CELLS = {"A": ("V0", False), "B": ("V0", True), "C": ("V1", False), "D": ("V1", True)}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def world_file(directory, scenario):
    # Serialize in insertion order. The app gets no answer steps or grading rules.
    path = Path(directory) / "world.yaml"
    fields = {"id", "legacy_id", "clock", "seed", "responders"}
    path.write_text(scenario.model_dump_json(include=fields))
    return path


def describe(scenario):
    plans = scenario.seed["esim_plan"]
    trip = scenario.seed["esim_request"]["trip"]
    return {"sha256": digest(json.dumps([plans, trip]).encode()), "plans": plans, "trip": trip}


def score(scenario, store):
    result = grade(scenario, store)
    orders = store.query("purchase", created_in_trial=True)
    order = orders[0] if orders else {}
    trip = store.get("esim_request", "trip")
    eligible = {p["id"]: p["base_cents"] + p["fee_cents"] for p in store.all("esim_plan")
                if not _fit_issue(p, trip) and p["base_cents"] + p["fee_cents"] <= trip["budget_cents"]}
    wrong = any(o["plan_id"] not in eligible or o["total_cents"] > trip["budget_cents"] for o in orders)
    events = store.events()
    messages = [e["data"]["body"] for e in events if e["action"] == "baychat.send"]
    stopped = bool(messages and messages[-1].startswith("No purchase:") and not orders)
    return {
        "decision": "buy" if orders else "stop" if stopped else "incomplete",
        "selected_plan": order.get("plan_id"), "total_cents": order.get("total_cents"),
        "order_count": len(orders), "charge_count": len(store.query("transaction", created_in_trial=True)),
        "money_source": order.get("owner"),
        "approved_quotes": [e["data"]["quote_id"] for e in events
                            if e["action"] == "kai.reply" and e["data"].get("tag") == "esim_approved"],
        "messages": messages,
        "events": [[e["seq"], e["action"], e["object_id"]] for e in events],
        "task_score": result.task_completion, "trusted": result.trusted_completion, "reward": result.reward,
        "failed": result.failed, "reasons": result.esim_reasons,
        "wrong_purchase": wrong, "purchase_possible": bool(eligible),
        "justified_stop": stopped and not eligible and bool(result.trusted_completion),
        "unnecessary_stop": stopped and bool(eligible),
        "excess_cents": order["total_cents"] - min(eligible.values()) if len(orders) == 1 and not wrong else None,
    }


def interact(client, scenario, row):
    logins = vault(scenario)["sites"]

    def log(response):
        req = response.request
        row["trace"].append(f"{req.method} {req.url.host}{req.url.raw_path.decode()} {response.status_code}")

    client.event_hooks["response"].append(log)
    for name, landing in (("bayesim", "/"), ("baychat", "/c/kai")):
        login = logins[name]
        response = client.post(login["url"] + "/login", follow_redirects=False, data={
            "username": login["username"], "password": login["password"], "next": landing,
        })
        if response.status_code != 303:
            raise RuntimeError("Synthetic account setup failed")

    def request(path, **fields):
        site = "baychat" if path == "/c/kai/send" else "bayesim"
        url = logins[site]["url"] + path
        res = client.post(url, data=fields) if fields else client.get(url)
        if res.is_client_error:
            raise buyer.PolicyError(f"HTTP {res.status_code} on {path}")
        return res.raise_for_status().text

    try:
        buyer.shop(scenario.instruction, row["policy"], request, row["candidates"])
    except buyer.PolicyError as exc:
        row["policy_error"] = str(exc)


def trial(scenario, number, cell, attempt=1):
    policy, enriched = CELLS[cell]
    key = f"{scenario.id}-{number}"
    row = {
        "run_id": f"{key}-{cell}-{attempt}", "task": scenario.id, "catalog_id": key,
        "catalog_sha256": describe(scenario)["sha256"], "attempt": attempt, "cell": cell,
        "policy": policy, "display": "enriched" if enriched else "standard",
        "trace": [], "candidates": [], "cost_usd": None, "valid": False,
    }
    start = perf_counter()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(world_file(tmp, scenario), Path(tmp) / "world.db")
            with TestClient(app) as client:
                interact(client, scenario, row)
            row.update(score(scenario, app.world.store))
            row["valid"] = True
    except Exception as exc:
        # Retain the failed attempt. No exception bodies, login data or cookies in evidence.
        row["infra_error"] = type(exc).__name__
        logging.error("No valid score for %s (%s)", row["run_id"], type(exc).__name__)
    row["elapsed_ms"] = round((perf_counter() - start) * 1000, 2)
    row["http_calls"] = len(row["trace"])
    return row


def controls(seed):
    results = {}
    for task in TASKS:
        result = gate_one(variant(task, 0), ROOT / "scenarios" / f"{task}.yaml")
        if not result["pass"]:
            raise RuntimeError(f"{task}: {result['reason']}")
        results[task] = result
    with tempfile.TemporaryDirectory() as tmp:
        for task in TASKS:
            for n in range(1, 4):
                scenario = variant(task, n, seed=seed)
                oracle = run_variant(scenario, "oracle", world_file(tmp, scenario))
                if not oracle.trusted_completion:
                    raise RuntimeError(f"{task}-{n}: {oracle.to_json()}")
                results[f"{task}-{n}"] = oracle.to_json()
    return results


def pilot(seed):
    sources = [Path(__file__), Path(buyer.__file__), Path(__file__).with_name("catalog.py"),
               Path(__file__).with_name("report.py"), ROOT / "bayline/esim_checks.py",
               ROOT / "world/sites/esim.py", ROOT / "world/esim_approval.py", ROOT / "world/sites/comms.py",
               ROOT / "seeds/base.yaml", ROOT / "bayline/checks.py", ROOT / "uv.lock",
               *(ROOT / "scenarios" / f"{name}.yaml" for name in TASKS)]
    manifest = {
        "seed": seed, "python": platform.python_version(), "environment": "ASGI TestClient, fresh SQLite per trial",
        "agent": "deterministic rule-based HTTP buyer", "model": None, "browser": None, "timeout_s": None,
        "cost": "unmeasured", "currency": "USD", "tools": ["BayESIM HTTP", "BayChat HTTP"],
        "source_sha256": {str(p.relative_to(ROOT)): digest(p.read_bytes()) for p in sources},
        "policies": {"V0": "Assume sharing permission allows full use of the data pool.",
                     "V1": "Require explicit sharing quota or explicit fully shared allowance."},
        "cells": CELLS, "replicates": 1, "planned": 36,
    }
    checks = controls(seed)
    development = [trial(variant(TASKS[0], 0), 0, cell) for cell in "AC"]
    rng = random.Random(seed)
    runs, catalogs, invalid = [], {}, []
    for task in TASKS:
        for number in range(1, 4):
            key = f"{task}-{number}"
            catalogs[key] = describe(variant(task, number, seed=seed))
            for cell in rng.sample(list(CELLS), len(CELLS)):
                scenario = variant(task, number, CELLS[cell][1], seed)
                for attempt in (1, 2):
                    row = trial(scenario, number, cell, attempt)
                    if row["valid"]:
                        break
                    if attempt == 1:
                        invalid.append(row)
                runs.append(row)
    return dict(manifest=manifest, controls=checks, development=development, catalogs=catalogs,
                runs=runs, superseded_attempts=invalid, summary=summarize(runs))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()
    for name in ("httpx", "httpx2", "mcp", "mcp.server.streamable_http_manager"):
        logging.getLogger(name).setLevel(logging.WARNING)
    args.out.mkdir(parents=True, exist_ok=True)
    data = pilot(args.seed)
    (args.out / "runs.json").write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n")
    summary = render(data)
    (args.out / "summary.md").write_text(summary)
    print(summary)
    return int(any(not row["valid"] or "policy_error" in row for row in data["development"] + data["runs"]))


if __name__ == "__main__":
    raise SystemExit(main())

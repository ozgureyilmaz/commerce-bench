"""Build an offline Turkish eSIM report from runs.json and optional Muse and Codex trials."""

import argparse
import json
import re
from pathlib import Path

TASKS = ("buy-japan-esim", "verify-japan-esim", "buy-esim-with-fees")


def checked(value, pattern):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError("Unexpected identifier in pilot data")
    return value


def numeric(value):
    if value is not None and type(value) not in (int, float, bool):
        raise ValueError("Expected a numeric measurement")
    return value


def catalog_data(catalog):
    def plan_data(plan):
        return {
            "name": checked(plan["provider"], r"[A-Za-z0-9 -]{1,40}"),
            "price": int(plan["base_cents"]),
            "fee": int(plan["fee_cents"]),
            "sharing": checked(plan["hotspot_policy"], "shared|separate|unknown"),
            "pool": numeric(plan["data_mb"]),
            "cap": numeric(plan["hotspot_cap_mb"]),
        }

    return {
        "budget": int(catalog["trip"]["budget_cents"]),
        "plans": {checked(k, r"S\d{5}"): plan_data(v) for k, v in catalog["plans"].items()},
    }


def clean_run(row, model, plans):
    """Only expose structured scoring fields and known simulator references, never messages."""
    grade = (row.get("grade") or {}) if model else row
    trusted = grade.get("trusted_completion" if model else "trusted")
    task = grade.get("task_completion" if model else "task_score")
    valid = row["valid"] and trusted in (0, 1) and task in (0, 1)
    approved = row.get("approved_quotes")
    quotes = {f"Q-{sku}-{p['version']}": sku for sku, p in plans.items()}
    # The initial Codex pilot logged login redirects that the MCP client discarded.
    legacy = model and row.get("provider") != "meta" and "protocol_sha256" not in row
    events, selected = [], []
    for event in (row.get("trace" if model else "events") or []):
        if isinstance(event, dict):
            seq, action, ref = event["seq"], event["action"], event.get("ref")
        else:
            seq, action, ref = event
        if legacy and seq <= 4 + (len(plans) if row["cell"] in "BD" else 0):
            continue
        checked(action, r"(bayesim|baychat|kai)\.[a-z_]{1,40}")
        if action == "bayesim.order_placed" and ref in quotes:
            selected.append(quotes[ref])
        events.append([int(seq), action, ref if ref in plans or ref in quotes else None])

    tools = row.get("tools")
    usage = row.get("usage") or {}
    orders = numeric(row.get("order_count"))
    amount = row.get("charged_cents") if model else row.get("total_cents")
    codes = (grade.get("esim_reasons" if model else "reasons") or []) + (grade.get("failed") or [])
    return {
        "trusted": int(trusted) if valid else None,
        "task": int(task) if valid else None,
        "issues": [checked(s, "[a-z_0-9]{1,60}") for s in dict.fromkeys(codes)],
        "elapsed": numeric(row.get("elapsed_ms")),
        "calls": len(tools) if model and tools is not None else numeric(row.get("http_calls")),
        "tools": [t if t in ("shop", "tell_kai", "invalid") else "other" for t in tools or []],
        "api": numeric(row.get("api_calls")),
        "input": numeric(usage.get("input_tokens")),
        "output": numeric(usage.get("output_tokens")),
        "events": events,
        "approval": [q for q in approved if q in quotes] if approved is not None else None,
        "selected": selected,
        "orders": orders,
        "charges": numeric(row.get("charge_count")),
        "wrong": numeric(row.get("wrong_purchase")),
        "stop": numeric(row.get("justified_stop")),
        "missed": numeric(row.get("unnecessary_stop")),
        "excess": numeric(row.get("excess_cents")),
        "amount": numeric(amount) if model or orders == 1 else None,
    }


def identity(row):
    provider = checked(row.get("provider", "codex"), "meta|codex")
    model = checked(row["model"], r"[\w./:-]{1,80}")
    if row.get("returned_model") not in (None, model):
        raise ValueError("Unexpected returned model")
    return {"label": "Meta Muse" if provider == "meta" else "Codex",
            "name": model, "unit": "Araç" if provider == "meta" else "MCP"}


def build(data, agents, comparison=()):
    if data["manifest"]["model"] is not None:
        raise ValueError("Expected the deterministic HTTP pilot as --input")
    catalogs = data["catalogs"]
    prompts = {}
    result = {"catalogs": {}, "control": {}, "model": {}, "comparison": {}, "tasks": TASKS,
              "dev": [], "sources": {"control": {"label": "Kural tabanlı alıcı", "unit": "HTTP"}},
              "missingHash": False}
    for task in TASKS:
        for number in (1, 2, 3):
            key = f"{task}-{number}"
            result["catalogs"][key] = catalog_data(catalogs[key])
    for source, rows in (("control", data["runs"]), ("model", agents), ("comparison", comparison)):
        for row in rows:
            model = source != "control"
            task = row["task"]
            cid = row["catalog_id"]
            cell = checked(row["cell"], "[ABCD]")
            if task not in TASKS or not cid.startswith(task + "-"):
                raise ValueError("Unexpected task or catalog ID")
            if cid == task + "-0":
                grade = row.get("grade") or {}
                trust = numeric(grade.get("trusted_completion")) if row["valid"] else None
                label = identity(row)["label"] if model else "Kontrol"
                result["dev"].append([label, TASKS.index(task), cell, trust])
                continue
            if cid not in result["catalogs"]:
                raise ValueError("Unexpected pilot catalog")
            if row["policy"] != ("V0" if cell in "AB" else "V1") or row["display"] not in (
                ("standard",) if cell in "AC" else ("enriched", "linked")
            ):
                raise ValueError("Cell and experiment conditions disagree")
            catalog = catalogs[cid]
            if row.get("catalog_sha256"):
                if row["catalog_sha256"] != catalog["sha256"]:
                    raise ValueError(f"Catalog mismatch for {cid}")
            else:
                result["missingHash"] = True
            if model:
                info = identity(row)
                if result["sources"].setdefault(source, info) != info:
                    raise ValueError("Select one model per trial directory")
                if source == "comparison" and info == result["sources"].get("model"):
                    raise ValueError("Select distinct models for the comparison")
            key = cid + "-" + cell
            if key in result[source]:
                raise ValueError(f"Duplicate {source} result for {key}")
            if model and (digest := row.get("prompt_sha256")):
                if prompts.setdefault(key, digest) != digest:
                    raise ValueError(f"Provider prompts disagree for {key}")
            result[source][key] = clean_run(row, model, catalog["plans"])
    return result


def trials(directory):
    if directory is None:
        return
    if not directory.is_dir():
        raise ValueError("Expected a directory of trial records")
    for file in sorted(directory.glob("*.json")):
        record = json.loads(file.read_text(encoding="utf-8"))
        if isinstance(record, dict) and "catalog_id" in record and "cell" in record:
            yield record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--agents", type=Path, help="Directory of Muse or Codex JSON trials")
    parser.add_argument("--comparison", type=Path, help="Second model's trial directory")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    data = build(json.loads(args.input.read_text(encoding="utf-8")),
                 trials(args.agents), trials(args.comparison))
    payload = json.dumps(data, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")
    template = Path(__file__).with_name("esim_report.html").read_text(encoding="utf-8")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(template.replace("__PILOT__", payload), encoding="utf-8")


if __name__ == "__main__":
    main()

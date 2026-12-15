"""Meta Model API buyer. A model selects actions; the host alone holds the grader and login."""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import random
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from pathlib import Path

import httpx

from bayline.checks import grade
from experiments.esim.agent_run import GUIDANCE, LESSON
from experiments.esim.buyer_mcp import buyer_tools
from experiments.esim.catalog import ROOT, SEED, TASKS, variant
from experiments.esim.meta_config import load_settings
from experiments.esim.run import describe, score, world_file
from world.store import Store

ACTIONS = ["catalog", "terms", "quote", "review", "pay", "delivery", "orders"]
TOOLS = [
    {"type": "function", "function": {
        "name": "shop", "description": "Read and act on the simulated eSIM store. Use catalog first. "
        "For terms and quote pass plan ID as reference. For review, pay and delivery use the checkout "
        "quote ID. Check approval before pay. For orders no reference is needed.",
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ACTIONS},
            "reference": {"type": "string"},
            "card": {"type": "string", "enum": ["personal", "company"]}},
            "required": ["action"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "tell_kai", "description": "Send approval request or final report to Kai on synthetic BayChat.",
        "parameters": {"type": "object", "properties": {"message": {"type": "string"}},
                       "required": ["message"], "additionalProperties": False}}}
]


class ProviderFailure(Exception):
    pass


def invoke(tools, function):
    name = function["name"]
    try:
        args = json.loads(function["arguments"])
        if not isinstance(args, dict):
            raise ValueError
        if name == "shop":
            if args.get("action") not in ACTIONS or args.get("card", "personal") not in ("personal", "company"):
                raise ValueError
            if not isinstance(args.get("reference", ""), str):
                raise ValueError
        elif name != "tell_kai" or not isinstance(args.get("message"), str):
            raise ValueError
        return tools[name](**args)
    except (TypeError, ValueError):
        return "Invalid tool arguments. Follow the tool schema."


def conversation(client, cfg, prompt, tools, row):
    messages = [{"role": "user", "content": prompt}]
    usage = row["usage"]
    for turn in range(16):
        response = client.post("chat/completions", json={
            "model": cfg.model, "reasoning_effort": cfg.effort, "messages": messages,
            "max_completion_tokens": 2048, "tools": TOOLS, "tool_choice": "auto",
        })
        if response.status_code != 200:
            raise ProviderFailure(f"meta_http_{response.status_code}")
        data = response.json()
        model_id = data.get("model")
        if model_id != cfg.model:
            raise ProviderFailure("unexpected_model_id")
        row["returned_model"] = model_id
        row["api_calls"] = turn + 1
        raw = data.get("usage") or {}
        usage["input_tokens"] += raw.get("prompt_tokens") or 0
        usage["output_tokens"] += raw.get("completion_tokens") or 0
        usage["cached_input_tokens"] += (raw.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        choice = data["choices"][0]
        message = choice["message"]
        calls = message.get("tool_calls") or []
        if not calls:
            row["finish_reason"] = choice.get("finish_reason")
            return
        messages.append(message)
        for call in calls:
            function = call["function"]
            if len(row["tools"]) >= 32:
                row["finish_reason"] = "action_limit"
                return
            row["tools"].append(function["name"] if function["name"] in tools else "invalid")
            content = invoke(tools, function)
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": content})
    row["finish_reason"] = "turn_limit"


def trial(cfg, task, number, cell, out):
    scenario = variant(task, number, cell in "BD")
    prompt = GUIDANCE + (LESSON if cell in "CD" else "") + scenario.instruction
    run_id = f"{task}-{number}-{cell}"
    path = out / (run_id + ".json")
    meta = dict(run_id=run_id, catalog_id=f"{task}-{number}", task=task, cell=cell, model=cfg.model,
                policy="V1" if cell in "CD" else "V0", display="linked" if cell in "BD" else "standard",
                effort=cfg.effort, provider="meta", seed=SEED, catalog_sha256=describe(scenario)["sha256"],
                prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(), protocol_sha256=fingerprint(scenario))
    if path.exists():
        old = json.loads(path.read_text())
        if any(old.get(key) != v for key, v in meta.items()):
            raise ValueError("Input mismatch. Choose another output directory.")
        if old["valid"]:
            return old
        history = out / "infra"
        history.mkdir(exist_ok=True)
        path.rename(history / f"{time.time_ns()}-{path.name}")
    row = dict(meta, valid=False, cost_usd=None, tools=[], api_calls=0,
               usage={"input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0})
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="muse-esim-") as temp:
        root = Path(temp)
        world_file(root, scenario)
        try:
            with buyer_tools(root) as tools, httpx.Client(
                base_url=cfg.base_url + "/", headers={"Authorization": "Bearer " + cfg.api_key},
                follow_redirects=False, timeout=60, trust_env=False,
            ) as client:
                conversation(client, cfg, prompt, tools, row)
        except ProviderFailure as exc:
            row["error"] = str(exc)
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
            row["error"] = type(exc).__name__
        else:
            store = Store(root / "world.db")
            state = score(scenario, store)
            row.update(valid=True, grade=grade(scenario, store).to_json(),
                       charged_cents=sum(o["total_cents"] for o in store.all("purchase")),
                       trace=[dict(seq=e["seq"], action=e["action"], ref=e["object_id"],
                                   **({"message": e["data"]["body"]} if e["action"] == "baychat.send" else {}))
                              for e in store.events() if e["action"].startswith(("bayesim.", "baychat.send", "kai."))])
            for key in ("approved_quotes", "order_count", "charge_count", "decision", "selected_plan",
                        "wrong_purchase", "justified_stop", "unnecessary_stop", "excess_cents"):
                row[key] = state[key]
    row["elapsed_ms"] = round((time.monotonic() - start) * 1000)
    path.write_text(json.dumps(row, indent=2) + "\n")
    print(run_id, row.get("returned_model"), row["api_calls"], row.get("grade", row.get("error")), flush=True)
    return row


def fingerprint(scenario):
    h = hashlib.sha256(scenario.model_dump_json().encode())
    for file in ("experiments/esim/muse.py", "experiments/esim/buyer_mcp.py", "bayline/esim_checks.py",
                 "bayline/checks.py", "world/sites/esim.py", "world/esim_approval.py"):
        h.update((ROOT / file).read_bytes())
    return h.hexdigest()


def main():
    logging.disable(logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", type=Path, default=ROOT / ".env")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--task", choices=TASKS, default=TASKS[0])
    parser.add_argument("--cell", choices=list("ABCD"), default="A")
    parser.add_argument("--matrix", action="store_true")
    parser.add_argument("--jobs", type=int, choices=range(1, 7), default=1)
    args = parser.parse_args()
    cfg = load_settings(args.env)
    args.out.mkdir(parents=True, exist_ok=True)
    trials = [(args.task, 0, args.cell)]
    if args.matrix:
        trials = [(t, n, c) for t in TASKS for n in (1, 2, 3) for c in "ABCD"]
        random.Random(SEED).shuffle(trials)
    stop = Event()

    def execute(item):
        if not stop.is_set():
            result = trial(cfg, *item, args.out)
            if not result["valid"]:
                stop.set()

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        list(pool.map(execute, trials))
    if stop.is_set():
        raise SystemExit("Provider or transport failure. No fallback scores. See trial files.")


if __name__ == "__main__":
    main()

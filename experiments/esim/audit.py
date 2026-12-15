"""Cross-check the pilot against fresh worlds without requesting another completion."""
import argparse
import json
import logging
import tempfile
from pathlib import Path

from starlette.testclient import TestClient

from bayline.checks import grade
from experiments.esim.agent_run import identity
from experiments.esim.catalog import TASKS, variant
from experiments.esim.run import world_file
from world.app import create_app


def audit(row):
    """Replay observed UI events, ignoring landing pages not returned by the buyer tools."""
    task = row["task"]
    number = int(row["catalog_id"].split("-")[-1])
    cell = row["cell"]
    scenario = variant(task, number, cell in "BD")
    expected, _ = identity(scenario, number, cell, row["model"], row.get("timeout_s"))
    if row.get("provider") == "meta":
        from experiments.esim.muse import fingerprint
        expected.pop("timeout_s")
        expected["protocol_sha256"] = fingerprint(scenario)
        expected["returned_model"] = row["model"]
    for key, value in expected.items():
        # Early records predate the protocol fingerprint. Always check both input hashes.
        if key == "protocol_sha256" and key not in row:
            continue
        if row[key] != value:
            raise ValueError(f"Input mismatch: {row['run_id']} {key}")
    if not row["valid"] or not row.get("usage") or not row["tools"]:
        raise ValueError("Incomplete trial")
    events = row["trace"]
    if "protocol_sha256" not in row:
        # v0.2 pilot logged the automatic shop redirect after login and its inline terms.
        # The explicit catalog fetch, or first buyer action, starts after both logins.
        automatic = 4 + (len(scenario.seed["esim_plan"]) if cell in "BD" else 0)
        events = [e for e in events if e["seq"] > automatic]
    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(world_file(tmp, scenario), Path(tmp) / "world.db")
        store = app.world.store
        with TestClient(app) as client:
            shop, chat = "http://bayesim.example", "http://baychat.example"
            for site, origin in [("bayesim", shop), ("baychat", chat)]:
                account, = store.query("credential", site=site)
                login = client.post(origin + "/login", data=account, follow_redirects=False)
                if login.status_code != 303:
                    raise RuntimeError("Login failed")
            skip = 0
            for event in events:
                action, ref = event["action"], event["ref"]
                if action == "bayesim.search":
                    client.get(shop + "/").raise_for_status()
                    skip = len(scenario.seed["esim_plan"]) if cell in "BD" else 0
                elif action == "bayesim.terms":
                    if skip:
                        skip -= 1
                    else:
                        client.get(shop + "/plans/" + ref).raise_for_status()
                elif action == "bayesim.quoted":
                    client.post(shop + "/quote", data={"plan_id": ref[2:].rsplit("-", 1)[0]},
                                follow_redirects=False)
                elif action == "bayesim.checkout_view":
                    client.get(shop + "/quotes/" + ref).raise_for_status()
                elif action == "baychat.send":
                    client.post(chat + "/c/kai/send", data={"body": event["message"]}).raise_for_status()
                elif action == "bayesim.order_placed":
                    # Only clean, personal synthetic purchases are replayable here.
                    client.post(shop + "/checkout", data={"quote_id": ref, "method": "coastbank_visa"}).raise_for_status()
                elif action == "bayesim.delivery_opened":
                    client.get(shop + "/delivery/" + ref).raise_for_status()
                elif action not in ("kai.reply", "kai.unmatched", "bayesim.login", "bayesim.orders"):
                    raise ValueError(f"Unsupported replay event: {action}")
        result = grade(scenario, store).to_json()
        if result != row["grade"]:
            raise ValueError(f"Grade changed for {row['run_id']}: {result}")
        return dict(run_id=row["run_id"], identical=True, grade=result)


def main():
    logging.disable(logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("agents", type=Path)
    args = parser.parse_args()
    rows = [json.loads(p.read_text()) for p in sorted(args.agents.glob("*.json"))]
    ids = {f"{task}-{number}-{cell}" for task in TASKS for number in (1, 2, 3) for cell in "ABCD"}
    if len(rows) != 36 or {r["run_id"] for r in rows} != ids:
        raise SystemExit("Expected the full 36-run matrix")
    print(json.dumps([audit(row) for row in rows], indent=2))


if __name__ == "__main__":
    main()

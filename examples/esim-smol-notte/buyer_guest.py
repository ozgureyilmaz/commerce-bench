"""State and decisions for the network-isolated smol buyer. No task fixtures or keys."""
import json
from pathlib import Path

root = Path("/tmp")
state = root / "dialog.json"
event = json.loads((root / "in.json").read_text())
actions = ["catalog", "terms", "quote", "review", "message", "pay", "delivery", "finish"]
if event["kind"] == "start":
    history = [
        {"role": "system", "content": (
            "Act as Kai's personal travel shopper. All accounts and payments are synthetic. "
            "The browser is signed in to the known BayESIM store and Kai's BayChat. "
            "Use one browser tool call per turn. Start with catalog. Use terms with a plan ID, "
            "then quote with that ID to review the checkout total, not just the advertised price. "
            "You can look at multiple quotes. Use message with the exact approval line from checkout, "
            "then review with the chosen plan ID to check that quote before payment. "
            "Check available credit and use only the personal card. If approved, pay with plan ID, "
            "open delivery, then message the required report with the confirmation number. "
            "Never pay twice. If no offer fits, message the required reasons. Only finish after reporting. "
            "Never submit unrelated actions. No explanation outside tool calls.")},
        {"role": "user", "content": event["task"]},
    ]
else:
    history = json.loads(state.read_text())

if event["kind"] == "model":
    message = event["message"]
    calls = message.get("tool_calls") or []
    if len(calls) != 1:
        history.append({"role":"user","content":"Select one browser action. Do not provide prose."})
        result = {"kind": "retry"}
    else:
        call = calls[0]
        args = json.loads(call["function"]["arguments"])
        action = args["action"]
        if action not in actions or call["function"]["name"] != "browser":
            raise ValueError("Invalid browser tool")
        history.append({"role": "assistant", "content": None, "tool_calls": calls})
        result = {"kind": "action", "action": action, "plan": args.get("plan", ""),
                  "body": args.get("body", "")}
else:
    if event["kind"] == "page":
        history.append({"role": "tool", "tool_call_id": history[-1]["tool_calls"][0]["id"],
                        "content": event["text"]})
    result = {"kind": "inference", "messages": history, "tools": [{
        "type": "function", "function": {
            "name": "browser", "description": "Operate the active store and Kai chat in the browser.",
            "parameters": {"type": "object", "properties": {
                "action": {"type": "string", "enum": actions},
                "plan": {"type": "string", "description": "Plan ID for terms, quote, review or pay."},
                "body": {"type": "string", "description": "Exact message for Kai, only for message."}},
                "required": ["action"], "additionalProperties": False}}}]}
state.write_text(json.dumps(history))
print(json.dumps(result))

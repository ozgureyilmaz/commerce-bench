"""Harbor adapter. The isolated guest owns the decision loop, the host carries API calls."""
from __future__ import annotations

import hashlib
import json
import tempfile
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx
from harbor.agents.base import BaseAgent
from harbor.agents.capabilities import AgentCapabilities
from harbor.verifier.base import BaseVerifier
from harbor.models.verifier.result import VerifierResult
from atif import write_trace
from private_browser import storefront


@dataclass
class Trial:
    gateway: object
    settings: object
    notte_key: str = field(repr=False)
    seen_models: set = field(default_factory=set)
    session_hash: str = ""
    closed: bool = False
    steps: list = field(default_factory=list)


class Buyer(BaseAgent):
    active: Trial | None = None
    capabilities = AgentCapabilities(atif=True)

    @staticmethod
    def name():
        return "solodot-browser"

    def version(self):
        return "1.0"

    async def setup(self, environment):
        await environment.upload_file(Path(__file__).with_name("buyer_guest.py"), "/tmp/buyer.py")
        if environment.network_policy.network_mode.value != "no-network":
            raise RuntimeError("Expected an offline guest")
        check = await environment.exec('python -c "import json,os; print(os.uname().sysname)"')
        if check.return_code or check.stdout.strip() != "Linux":
            raise RuntimeError("smol guest failed to start")
        print("smol guest ready", flush=True)

    async def run(self, instruction, environment, context):
        trial = self.active
        if not trial:
            raise RuntimeError("No trial configured")
        from notte_sdk import NotteClient
        with NotteClient(api_key=trial.notte_key, server_url="https://api.notte.cc") as client:
            session = client.sessions.start(max_duration_minutes=15, idle_timeout_minutes=10,
                                            proxies=False, solve_captchas=False,
                                            record_session=False, log_session=False)
            trial.session_hash = hashlib.sha256(session.session_id.encode()).hexdigest()
            try:
                info = client.sessions.debug_info(session_id=session.session_id)
                async with storefront(trial.gateway.world, cdp=str(info.ws.cdp)) as browser:
                    print("Notte CDP connected to both test sites", flush=True)
                    await self.loop(environment, browser, instruction)
            finally:
                stopped = client.sessions.stop(session_id=session.session_id, wait=True)
                trial.closed = stopped.status == "closed"
                print("Notte closed:", trial.closed, flush=True)
                if trial.steps:
                    write_trace(self.logs_dir, instruction, trial.settings.model, trial.steps, context)

    async def loop(self, env, browser, instruction):
        trial = self.active
        cfg = trial.settings
        event = {"kind": "start", "task": instruction}
        with tempfile.TemporaryDirectory() as tmp, httpx.Client(
            base_url=cfg.base_url + "/", headers={"Authorization": "Bearer " + cfg.api_key},
            trust_env=False, follow_redirects=False, timeout=90,
        ) as client:
            path = Path(tmp) / "dispatch.json"

            async def guest(data):
                path.write_text(json.dumps(data), encoding="utf-8")
                await env.upload_file(path, "/tmp/in.json")
                result = await env.exec("python /tmp/buyer.py", timeout_sec=15)
                if result.return_code:
                    raise RuntimeError("Guest action parser failed")
                return json.loads(result.stdout)

            for i in range(24):
                query = await guest(event)
                if query["kind"] != "inference":
                    raise RuntimeError("Expected an inference request")
                at = datetime.now(UTC).isoformat()
                start = time.monotonic()
                response = client.post("chat/completions", json={
                    "model": cfg.model, "messages": query["messages"], "tools": query["tools"],
                    "reasoning_effort": cfg.effort, "max_completion_tokens": 4096, "tool_choice": "auto",
                })
                if response.status_code != 200:
                    raise RuntimeError(f"Meta API returned {response.status_code}")
                data = response.json()
                if data.get("model") != cfg.model:
                    raise RuntimeError("Model mismatch")
                trial.seen_models.add(data["model"])
                msg = data["choices"][0]["message"]
                choice = await guest({"kind": "model", "message": {"tool_calls": msg.get("tool_calls")}})
                usage = data.get("usage", {})
                if choice["kind"] == "retry":
                    event = {"kind":"retry"}
                    action, target, outcome = "retry", "model", "Expected a single browser action"
                elif choice["action"] == "finish":
                    action, target, outcome = "finish", "agent", "End of trial"
                else:
                    action = "browser_" + choice["action"]
                    target = choice["plan"] if choice["plan"] in trial.gateway.scenario.seed["esim_plan"] else (
                        "BayChat" if choice["action"] == "message" else "BayESIM")
                    before = len(trial.gateway.world.store.events())
                    content = await browser.act(choice)
                    event = {"kind":"page", "text":content}
                    changes = trial.gateway.world.store.events()[before:]
                    outcome = " / ".join(e["action"] for e in changes) or "No change"
                print("Decision", i + 1, action, target, outcome, flush=True)
                trial.steps.append(dict(at=at, action=action, target=target, outcome=outcome,
                                        seconds=time.monotonic()-start, input_tokens=usage.get("prompt_tokens", 0),
                                        output_tokens=usage.get("completion_tokens", 0),
                                        cache_tokens=(usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)))
                if action == "finish":
                    break


class Verifier(BaseVerifier):
    async def verify(self):
        trial = Buyer.active
        if not trial or not trial.steps or not trial.closed:
            raise RuntimeError("Missing completed browser trial")
        out = self.trial_paths.verifier_dir
        grade = trial.gateway.finish(out)
        links = {"provider": "meta", "model": trial.settings.model,
                 "meta.returned_models": sorted(trial.seen_models), "meta.calls": len(trial.steps),
                 "notte.session_sha256": trial.session_hash, "notte.closed": trial.closed}
        (out / "links.json").write_text(json.dumps(links))
        return VerifierResult(rewards=grade.flat())

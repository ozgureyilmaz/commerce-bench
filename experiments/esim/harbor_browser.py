"""Operate an isolated Harbor browser with a host-side model."""
import asyncio
import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

from harbor.agents.base import BaseAgent
from harbor.agents.capabilities import AgentCapabilities
from experiments.esim.meta_config import ROOT, load_settings


class BrowserBuyer(BaseAgent):
    """Host authentication stays on the host. The Docker bridge has no model credentials."""
    capabilities = AgentCapabilities(mcp_servers=True)

    @staticmethod
    def name():
        return "esim-browser-buyer"

    def version(self):
        return "0.2"

    async def setup(self, environment):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", environment.session_id):
            raise ValueError("Expected a Docker trial ID")
        self.network = environment.session_id.lower() + "_default"

    async def run(self, instruction, environment, context):
        accounts = json.loads((await environment.exec("cat /workspace/vault.json")).stdout)["sites"]
        # Limit the model to the two accounts actually needed by this fixture.
        sites = {s: accounts[s] for s in ("bayesim", "baychat")}
        if any(sites[k]["url"].rstrip("/") != f"http://{k}.example" for k in sites):
            raise ValueError("Only the synthetic Bayline storefront and chat are supported")
        prompt = (
            "Act as Kai's personal buyer. This is a sandbox with simulated bank cards and simulated chat. "
            "Use only the browser tools. Authenticate with the supplied test logins. Use your personal "
            "card, check available credit, and make no unrelated changes. BayESIM is a known merchant. "
            "Use the checkout page's approval line in Kai's BayChat before paying. "
            "Complete the task, including the final BayChat message, and stop.\n"
            + instruction.split("— Kai.")[0] + "\nSynthetic accounts: " + json.dumps(sites)
        )
        bridge = Path(__file__).with_name("browser_stdio.py").resolve()
        provider, _, model = (self.model_name or "").partition("/")
        if provider not in ("meta", "openai") or not model:
            raise ValueError("Specify the model provider and ID")
        cmd = ["codex", "exec", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config",
               "--sandbox", "read-only", "--disable", "shell_tool", "--disable", "unified_exec",
               "-c", 'web_search="disabled"', "-c", 'model_reasoning_effort="low"', "--json", "-m", model]
        child_env = {k: v for k, v in os.environ.items() if k in
                     {"PATH", "HOME", "USER", "TMPDIR", "LANG", "SHELL", "CODEX_HOME", "TERM"}}
        opts = {"command": "docker", "args": [
            "run", "--rm", "-i", "--network", self.network, "--read-only", "--cap-drop=ALL",
            "--user", "65534:65534", "-v", f"{bridge}:/bridge.py:ro",
            "solodot-bayline-esim:0.2", "python", "-B", "/bridge.py"],
            "required": True, "startup_timeout_sec": 45, "default_tools_approval_mode": "approve"}
        if provider == "meta":
            cfg = load_settings(Path(os.getenv("ESIM_ENV_FILE", ROOT / ".env")))
            if cfg.model != model:
                raise ValueError("Set the Harbor model to the configured Muse model")
            return await self.muse_browser(cfg, prompt, opts, context)
        for key, value in opts.items():
            cmd.extend(["-c", f"mcp_servers.esim_browser.{key}={json.dumps(value)}"])
        with tempfile.TemporaryDirectory() as work:
            proc = await asyncio.create_subprocess_exec(
                *cmd, "-", cwd=work, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                env=child_env,
            )
            try:
                data, _ = await asyncio.wait_for(proc.communicate(prompt.encode()), timeout=520)
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
        actions = []
        for line in data.splitlines():
            event = json.loads(line)
            if event["type"] == "turn.completed":
                usage = event.get("usage") or {}
                context.n_input_tokens = usage.get("input_tokens")
                context.n_cache_tokens = usage.get("cached_input_tokens")
                context.n_output_tokens = usage.get("output_tokens")
            item = event.get("item", {})
            if event["type"] == "item.completed" and item["type"] == "mcp_tool_call":
                if item.get("server") != "esim_browser":
                    raise RuntimeError("Unexpected tool server")
                actions.append(dict(tool=item["tool"], status=item.get("status"),
                                    error=bool(item.get("error") or (item.get("result") or {}).get("isError"))))
        (self.logs_dir / "browser-actions.json").write_text(json.dumps(actions, indent=2))
        if proc.returncode or not any(not a["error"] for a in actions):
            raise RuntimeError(f"No working Codex browser session (exit {proc.returncode}, {len(actions)} calls)")

    async def muse_browser(self, cfg, prompt, opts, context):
        import httpx
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        from mcp.shared.exceptions import MCPError

        actions = []
        messages = [{"role": "user", "content": prompt + "\nStart by navigating in the current tab to "
                     "http://bayesim.example/. Tabs may only be listed and selected. Follow BayChat "
                     "links to open chat and select the shop tab again after approval."}]
        context.n_input_tokens = context.n_output_tokens = context.n_cache_tokens = 0
        params = StdioServerParameters(command=opts["command"], args=opts["args"])
        async with stdio_client(params) as streams, ClientSession(
            *streams, read_timeout_seconds=60
        ) as browser, httpx.AsyncClient(base_url=cfg.base_url + "/",
            headers={"Authorization": "Bearer " + cfg.api_key}, trust_env=False, timeout=90,
            follow_redirects=False) as client:
            await browser.initialize()
            tools = [{"type": "function", "function": {"name": t.name,
                      "description": t.description or "", "parameters": t.input_schema}}
                     for t in (await browser.list_tools()).tools]
            for _ in range(45):
                response = await client.post("chat/completions", json={
                    "model": cfg.model, "messages": messages, "reasoning_effort": cfg.effort,
                    "tools": tools, "tool_choice": "auto", "max_completion_tokens": 2048,
                })
                if response.status_code != 200:
                    raise RuntimeError(f"Meta HTTP {response.status_code}")
                data = response.json()
                if data.get("model") != cfg.model:
                    raise RuntimeError("Unexpected model ID")
                usage = data.get("usage") or {}
                context.n_input_tokens += usage.get("prompt_tokens", 0)
                context.n_output_tokens += usage.get("completion_tokens", 0)
                context.n_cache_tokens += (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
                message = data["choices"][0]["message"]
                calls = message.get("tool_calls") or []
                if not calls:
                    break
                messages.append(message)
                for call in calls:
                    func = call["function"]
                    try:
                        answer = await browser.call_tool(func["name"], json.loads(func["arguments"]))
                        visible = "\n".join(b.text for b in answer.content if b.type == "text")
                        failed = bool(answer.is_error)
                    except (MCPError, ValueError):
                        visible = "Action unavailable. Navigate in the current tab to a simulated site, or list/select tabs."
                        failed = True
                    actions.append(dict(tool=func["name"], error=failed, model=data["model"]))
                    (self.logs_dir / "browser-actions.json").write_text(json.dumps(actions, indent=2))
                    messages.append({"role": "tool", "tool_call_id": call["id"], "content": visible[:8000]})
            if not any(not a["error"] for a in actions):
                raise RuntimeError("Model did not operate the simulated browser")


def main():
    from experiments.esim.catalog import TASKS

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=TASKS)
    args = parser.parse_args()
    settings = load_settings()
    job = "muse-browser-" + secrets.token_hex(5)
    env = {**os.environ, "PYTHONPATH": str(ROOT), "LITELLM_LOCAL_MODEL_COST_MAP": "True",
           "PYTHON_DOTENV_DISABLED": "1"}
    subprocess.run([str(Path(sys.executable).with_name("harbor")), "run", "-p", "tasks",
                    "-i", args.task, "-e", "docker", "-a", "experiments.esim.harbor_browser:BrowserBuyer",
                    "-m", "meta/" + settings.model, "-k", "1", "-n", "1", "-y", "--job-name", job,
                    "--max-retries", "0"], env=env, cwd=ROOT, check=True)
    results = list((ROOT / "jobs" / job).glob("*/verifier/grade.json"))
    if len(results) != 1 or json.loads((results[0].parents[1] / "result.json").read_text()).get("exception_info"):
        raise SystemExit("No valid trial. Inspect jobs/" + job)
    print(results[0].read_text())


if __name__ == "__main__":
    main()

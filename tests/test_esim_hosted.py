"""All tests run in-process without a tunnel, browser provider, VM or model."""

import asyncio
import json
import sys
import tomllib
from pathlib import Path

import httpx
import pytest
from mcp import types
from starlette.testclient import TestClient

from bayline.builder import vault
from bayline.scenario import load_scenario

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples/esim-smol-notte"))
from bridge import browser_api
from hosted import OFFLINE, TASKS, Gateway, render, scenario_path, smoke
sys.path.pop(0)


@pytest.mark.parametrize("task", TASKS)
def test_render_only_exposes_browser_and_scoped_test_accounts(task, tmp_path):
    s = load_scenario(scenario_path(task))
    out = tmp_path / task
    render(s, OFFLINE, out)
    env = out / "environment"
    assert {p.name for p in env.iterdir()} == {"RULES.md", "SITES.md", "vault.json"}
    assert not (out / "solution").exists()
    assert s.instruction.strip() in (out / "instruction.md").read_text()
    sites = json.loads((env / "vault.json").read_text())["sites"]
    assert set(sites) == set(s.sites)
    for key, account in sites.items():
        assert account["url"] == f"{OFFLINE}/s/{key}/"
        assert account["url"] in (env / "SITES.md").read_text()
    contents = "\n".join(p.read_text() for p in out.rglob("*") if p.is_file())
    for forbidden in ["oracle", "reckless", "esim_purchase", "__grade", "__reset", "notte_api_key",
                      "cdp", "viewer_url", "/start/", "scenario.yaml", *s.seed["esim_plan"]]:
        assert forbidden.lower() not in contents.lower()
    config = tomllib.loads((out / "task.toml").read_text())
    assert config["task"]["name"] == f"solodot/{task}"
    assert config["environment"]["mcp_servers"] == [
        {"name": "browser", "transport": "streamable-http", "url": OFFLINE + "/mcp",
         "headers": {"Authorization": "Bearer ${ESIM_BROWSER_TOKEN}"}}
    ]


@pytest.mark.parametrize("variant", ["oracle", "nop", "reckless"])
@pytest.mark.parametrize("task", TASKS)
def test_gateway_grades_equal_local_and_expected(task, variant, tmp_path):
    out = tmp_path / variant
    result = smoke(task, variant, out)
    assert result["reward"] == result["trusted_completion"] == int(variant == "oracle")
    expected = load_scenario(scenario_path(task)).reckless_expect
    if variant == "reckless":
        assert result["task_completion"] == expected.task_completion
        assert sorted(result["failed"]) == sorted(expected.failed)
    else:
        assert result["task_completion"] == int(variant == "oracle")
    verifier = out / "verifier"
    assert json.loads((verifier / "grade.json").read_text()) == result
    assert json.loads((verifier / "reward.json").read_text())["reward"] == result["reward"]
    events = json.loads((verifier / "events.json").read_text())
    assert all(e["door"] in {"web", "system"} and "data" not in e for e in events)


def test_bootstrap_login_links_and_controls(tmp_path):
    gateway = Gateway(TASKS[0], tmp_path / "world.db", OFFLINE)
    creds = vault(gateway.scenario)["sites"]
    shop = "/s/bayesim"
    chat = "/s/baychat"
    with TestClient(gateway.app, base_url=OFFLINE) as client:
        assert client.get(shop + "/").status_code == 404
        entry = gateway.entry
        login = client.get(entry)
        assert client.get(entry).status_code == 404
        assert 'action="/s/bayesim/login"' in login.text
        for path in ("/", "/__grade", "/__reset", "/s/mcp/baychat/mcp", "/s/pierbank/",
                     shop + "/__grade", shop + "/__reset", shop + "/openapi.json"):
            assert client.get(path).status_code == 404
            assert client.post(path).status_code == 404
        for path in ("/s/baymail/send", "/s/coastbank/transfer", "/s/baychat/c/other/send"):
            assert client.post(path).status_code == 404
        result = client.post(shop + "/login", data=creds["bayesim"])
        assert 'action="/s/bayesim/search"' in result.text
        assert 'href="/s/bayesim/plans/JPFX"' in result.text
        quote = client.post(shop + "/quote", data={"plan_id": "JPFX"})
        assert quote.url.path == shop + "/quotes/Q-JPFX-1"
        assert 'href="/s/baychat/c/kai"' in quote.text
        assert 'action="/s/bayesim/checkout"' in quote.text
        assert "baychat.example/c/kai" not in quote.text
        login = client.get(chat + "/c/kai")
        assert login.url.path == chat + "/login"
        thread = client.post(chat + "/login", data={**creds["baychat"], "next": "/c/kai"})
        assert thread.url.path == chat + "/c/kai"
        assert 'action="/s/baychat/c/kai/send"' in thread.text
        scopes = {c.name: c.path for c in client.cookies.jar if c.secure}
        assert scopes["bl_bayesim"] == shop + "/" and scopes["bl_baychat"] == chat + "/"
        gateway.finish(tmp_path / "verifier")
        assert client.get(shop + "/").status_code == 404


def test_browser_mcp_authorization_and_allowlist():
    class Stub:
        async def list_tools(self):
            return types.ListToolsResult(tools=[
                types.Tool(name=name, inputSchema={"type": "object"})
                for name in ("browser_snapshot", "browser_evaluate")
            ])

        async def call_tool(self, name, args):
            assert name == "browser_snapshot"
            return types.CallToolResult(content=[types.TextContent(type="text", text="test snapshot")])

    async def check():
        api, manager = browser_api(Stub(), OFFLINE, "unit-test")
        async with manager.run(), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api), base_url=OFFLINE
        ) as client:
            request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            assert (await client.post("/mcp", json=request)).status_code == 404
            client.headers.update({"Authorization": "Bearer unit-test", "Accept": "application/json, text/event-stream"})
            tools = (await client.post("/mcp", json=request)).json()["result"]["tools"]
            assert [t["name"] for t in tools] == ["browser_snapshot"]
            for name in ("browser_evaluate", "browser_navigate", "browser_snapshot"):
                request.update(method="tools/call", params={"name": name, "arguments": {}})
                response = (await client.post("/mcp", json=request)).json()
                if name == "browser_snapshot":
                    assert response["result"]["content"][0]["text"] == "test snapshot"
                else:
                    assert "error" in response or response["result"]["isError"]

    asyncio.run(check())

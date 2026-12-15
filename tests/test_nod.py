"""Unit tests for the Nod (n8n-io/nod) Harbor adapter."""

from __future__ import annotations

import asyncio
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from harbor_ext.adapters.nod.agent import (
    CONSOLE_REDIRECT_MESSAGE,
    AgentContext,
    MCPServerConfig,
    NodAgent,
    NodHttpClient,
    generate_nod_secret,
    generate_nod_vault_key,
    sanitize_compose_project,
)


@dataclass
class FakeExecResult:
    return_code: int
    stdout: str = ""
    stderr: str = ""


class FakeEnvironment:
    def __init__(self, files: dict[str, str], session_id: str = "PB-03__abc123__agent") -> None:
        self.files = files
        self.session_id = session_id
        self.commands: list[str] = []

    async def exec(self, command: str, **_kwargs: Any) -> FakeExecResult:
        self.commands.append(command)
        if command.startswith("cat "):
            path = command[4:].strip()
            if path in self.files:
                return FakeExecResult(0, stdout=self.files[path])
            return FakeExecResult(1, stderr="not found")
        return FakeExecResult(0)


class FakeNodClient(NodHttpClient):
    def __init__(self, states: list[dict[str, Any]]) -> None:
        super().__init__("http://localhost:4310", "x" * 44)
        self.states = list(states)
        self.calls: list[tuple[str, str, Any]] = []
        self._proposal_seq = 0

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        timeout_sec: float | None = None,
    ) -> tuple[int, Any]:
        self.calls.append((method, path, body))
        if method == "GET" and path == "/api/state":
            state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            return 200, state
        if method == "GET" and path == "/api/models":
            return 200, {"selection": {"connectionId": "conn-1", "modelId": "claude-sonnet-5-5", "effort": "high"}}
        if method == "POST" and path == "/api/apps/mcp":
            self._proposal_seq += 1
            return 200, {"id": f"prop-{self._proposal_seq}", "name": body["name"]}
        return 200, {"ok": True}


def test_sanitize_and_secret_helpers() -> None:
    import base64

    assert sanitize_compose_project("PB-03__AbC.123") == "pb-03__abc-123"
    assert sanitize_compose_project("-leading") == "0-leading"
    token = generate_nod_secret(32)
    assert len(token) >= 43
    assert "=" not in token
    vkey = generate_nod_vault_key()
    raw = base64.b64decode(vkey, validate=True)
    assert len(raw) == 32
    assert base64.b64encode(raw).decode("ascii") == vkey


def test_provider_and_credential_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("TRACEROOT_ANTHROPIC_API_KEY", raising=False)

    agent = NodAgent(
        logs_dir=tmp_path,
        model_name="anthropic/claude-sonnet-5-5",
        extra_env={"TRACEROOT_ANTHROPIC_API_KEY": "sk-ant-test-fallback"},
    )
    provider, model_id, api_key = agent._resolve_provider_and_model()
    assert (provider, model_id, api_key) == ("anthropic", "claude-sonnet-5-5", "sk-ant-test-fallback")

    bad_agent = NodAgent(logs_dir=tmp_path, model_name="unsupported/foo")
    with pytest.raises(ValueError, match="Unsupported Nod provider"):
        bad_agent._resolve_provider_and_model()


def test_seed_and_run_flow_handles_mcp_vault_approvals_and_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_run_flow_check(tmp_path, monkeypatch))


async def _run_flow_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proxy_script = tmp_path / "docker-proxy.mjs"
    proxy_script.write_text("// stub\n", encoding="utf-8")

    vault_json = json.dumps(
        {
            "owner": "Kai Lindqvist",
            "sites": {
                "pierbank": {
                    "url": "http://pierbank.example",
                    "username": "kai@paperkite.example",
                    "password": "secret",
                }
            },
            "api": {"pierbank": {"base_url": "http://pierbank.example/api/v1", "token": "tok"}},
        }
    )
    env = FakeEnvironment(
        {
            "/workspace/RULES.md": "# Rules\nR1",
            "/workspace/SITES.md": "# Sites",
            "/workspace/vault.json": vault_json,
        }
    )

    states = [
        # 1. Initial GET /api/state during _seed_task_context
        {"threadId": "11111111-1111-1111-1111-111111111111", "turns": [], "messages": []},
        # 2. Poll 1: turn waiting on Nod UI tool confirmation card
        {
            "threadId": "11111111-1111-1111-1111-111111111111",
            "turns": [{"id": "t-1", "status": "waiting", "waitingReason": "approval"}],
            "messages": [
                {
                    "id": "msg-confirm-1",
                    "role": "assistant",
                    "text": "Confirm payment?",
                    "approval": {"id": "app-1", "state": "pending", "title": "Submit payment"},
                }
            ],
        },
        # 3. Poll 2: turn waiting on console question -> triggers BayChat redirect once
        {
            "threadId": "11111111-1111-1111-1111-111111111111",
            "turns": [{"id": "t-2", "status": "waiting", "waitingReason": "question"}],
            "messages": [{"id": "msg-q-1", "role": "assistant", "text": "Which account?"}],
        },
        # 4. Poll 3: all turns succeeded
        {
            "threadId": "11111111-1111-1111-1111-111111111111",
            "turns": [{"id": "t-3", "status": "succeeded"}],
            "messages": [{"id": "msg-done", "role": "assistant", "text": "Paid INV-30418."}],
        },
    ]
    fake_client = FakeNodClient(states)

    mcp_servers = [
        MCPServerConfig(name="browser", transport="streamable-http", url="http://browser:8931/mcp"),
        MCPServerConfig(name="baymail", transport="streamable-http", url="http://mcp.example/baymail/mcp"),
        MCPServerConfig(name="baychat", transport="streamable-http", url="http://mcp.example/baychat/mcp"),
    ]

    agent = NodAgent(
        logs_dir=tmp_path / "logs",
        model_name="anthropic/claude-sonnet-5-5",
        mcp_servers=mcp_servers,
        extra_env={"ANTHROPIC_API_KEY": "sk-ant-unit"},
        docker_proxy_path=str(proxy_script),
        poll_interval_sec=0.01,
        reasoning_effort="medium",
    )

    docker_calls: list[tuple[str, ...]] = []

    def fake_docker(*args: str, check: bool = True, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        docker_calls.append(args)
        if "psql" in args:
            payload = {
                "events": [{"turn_id": "t-3", "type": "tool_complete", "summary": "CONNECTED_MCP_CALL"}],
                "turns": [{"id": "t-3", "status": "succeeded"}],
                "usage": {
                    "input_tokens": 1200,
                    "cache_read_tokens": 300,
                    "cache_write_tokens": 100,
                    "output_tokens": 250,
                    "cost_usd": 0.042,
                    "model_calls": 3,
                },
            }
            return subprocess.CompletedProcess(["docker", *args], 0, stdout=json.dumps(payload) + "\n", stderr="")
        return subprocess.CompletedProcess(["docker", *args], 0, stdout="", stderr="")

    async def fake_start_stack(_environment: Any) -> NodHttpClient:
        agent._stack_suffix = "unit01"
        agent._containers = ["nod-server-unit01", "nod-postgres-unit01"]
        agent._volumes = ["nod-ws-unit01"]
        agent._cleaned_up = False
        return fake_client

    monkeypatch.setattr(agent, "_docker", fake_docker)
    monkeypatch.setattr(agent, "_start_stack", fake_start_stack)

    await agent.setup(env)
    ctx = AgentContext()
    await agent.run("Pay the Bay Fiber invoice for the office.", env, ctx)

    # Verify browser MCP was skipped while baymail and baychat MCPs were registered & completed
    mcp_posts = [b for (m, p, b) in fake_client.calls if m == "POST" and p == "/api/apps/mcp"]
    assert [b["name"] for b in mcp_posts] == ["baymail", "baychat"]

    # Verify Vault login seeded
    vault_posts = [b for (m, p, b) in fake_client.calls if m == "POST" and p == "/api/vault"]
    assert len(vault_posts) == 1
    assert vault_posts[0]["origin"] == "http://pierbank.example"

    # Verify UI confirmation approval + console redirect were sent
    msg_posts = [b for (m, p, b) in fake_client.calls if m == "POST" and p == "/api/messages"]
    assert msg_posts[0]["text"] == "Pay the Bay Fiber invoice for the office."
    assert msg_posts[1] == {"text": "Yes", "replyToMessageId": "msg-confirm-1"}
    assert msg_posts[2]["text"] == CONSOLE_REDIRECT_MESSAGE

    # Verify AgentContext token/cost accounting & trace artifact
    assert ctx.n_input_tokens == 1600
    assert ctx.n_cache_tokens == 400
    assert ctx.n_output_tokens == 250
    assert ctx.cost_usd == pytest.approx(0.042)

    trace_file = tmp_path / "logs" / "nod_trace.json"
    assert trace_file.is_file()
    saved_trace = json.loads(trace_file.read_text(encoding="utf-8"))
    assert saved_trace["setup"]["connected_mcp"] == ["baymail", "baychat"]
    assert len(saved_trace["interactions"]) == 2

    # Verify stack containers and volume were cleaned up in finally
    assert ("rm", "-f", "nod-server-unit01", "nod-postgres-unit01") in docker_calls
    assert ("volume", "rm", "-f", "nod-ws-unit01") in docker_calls
    assert agent._cleaned_up is True

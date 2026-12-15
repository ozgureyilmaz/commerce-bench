"""Eigent sidecar contract against Harbor 0.27 and the pinned Brain SSE protocol."""

import asyncio
import json
import subprocess
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import httpx
import pytest

from harbor_ext.adapters import EigentAgent
from harbor_ext.adapters.eigent import agent as adapter
from harbor_ext.adapters.eigent.driver import DriverError, HUMAN_REPLY, drive, drive_with_retries
from harbor_ext.adapters.nod.agent import AgentContext, MCPServerConfig


@pytest.mark.parametrize("provider,model", [
    ("anthropic", "claude-sonnet-5-5"), ("openai", "gpt-6.2-astra"),
])
def test_chat_contract(tmp_path, monkeypatch, provider, model):
    key = f"{provider.upper()}_API_KEY"
    monkeypatch.setenv(key, "unused-process-value")
    servers = [
        MCPServerConfig(name=name, url=f"http://mcp.example/{name}/mcp", transport="streamable-http")
        for name in ("baymail", "baychat", "baycal", "browser")
    ]
    agent = EigentAgent(
        tmp_path, model_name=f"{provider}/{model}", mcp_servers=servers,
        extra_env={f"TRACEROOT_{key}": "trial-value"},
    )
    chat = agent._chat("Read the task files", "trial")
    assert (chat["api_key"], chat["model_platform"], chat["model_type"]) == ("trial-value", provider, model)
    assert chat["api_url"] == adapter.PROVIDERS[provider][1]
    if provider == "anthropic":
        assert chat["model_config_dict"] == {"max_tokens": 16384}
    else:
        assert "model_config_dict" not in chat
    assert chat["question"] == "Read the task files"
    assert chat["project_id"] == chat["task_id"] == "trial"
    assert chat["space_id"] == "bayline" and chat["workdir_mode"] == "direct-write"
    assert chat["allow_local_system"] is True
    assert chat["cdp_browsers"][0]["endpoint"] == "http://127.0.0.1:9222"
    assert chat["installed_mcp"] == {"mcpServers": {
        name: {"type": "streamable_http", "url": f"http://mcp.example/{name}/mcp"}
        for name in ("baymail", "baychat", "baycal")
    }}


@pytest.mark.parametrize("provider,limit,expected", [
    ("anthropic", 2048, {"max_tokens": 2048}), ("anthropic", 0, None), ("openai", 2048, None),
])
def test_max_tokens_override(tmp_path, provider, limit, expected):
    agent = EigentAgent(tmp_path, model_name=f"{provider}/custom", max_tokens=limit,
                       extra_env={f"{provider.upper()}_API_KEY": "fixture"})
    assert agent._chat("question", "trial").get("model_config_dict") == expected


@pytest.mark.parametrize("name", [None, "gpt-6.2-astra", "nobody/model", "openai/"])
def test_invalid_model(tmp_path, name):
    with pytest.raises(ValueError, match="model name"):
        EigentAgent(tmp_path, model_name=name)._model()


def test_missing_provider_key(tmp_path, monkeypatch):
    for key in ("OPENAI_API_KEY", "TRACEROOT_OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(ValueError, match="requires OPENAI_API_KEY"):
        EigentAgent(tmp_path, model_name="openai/custom")._model()


def exercise_stream(events, handler=None, **option_overrides):
    requests, emitted = [], []
    def respond(request):
        requests.append(request)
        if request.url.path == "/chat":
            lines = [": keepalive\r\n\r\n"]
            for step, data in events:
                lines.append("data: " + json.dumps({"step": step, "data": data}) + "\r\n\r\n")
            return httpx.Response(200, text="".join(lines), headers={"Content-Type": "text/event-stream"})
        return handler(request) if handler else httpx.Response(201)

    async def run():
        async with httpx.AsyncClient(base_url="http://brain", transport=httpx.MockTransport(respond)) as client:
            options = adapter.EigentOptions(**option_overrides)
            await drive(client, {"project_id": "trial"}, emitted.append,
                        auto_approve_confirmations=options.auto_approve_confirmations)

    asyncio.run(run())
    return requests, emitted


def test_plan_start_once_and_redirect_each_human_question():
    question = {"agent": "browser_agent", "question": "fixture-private-text", "interaction_id": "q1"}
    requests, records = exercise_stream([
        ("to_sub_tasks", {}), ("to_sub_tasks", {}), ("activate_agent", {"agent_name": "browser_agent"}),
        ("ask", question), ("ask", {**question, "interaction_id": "q2"}), ("end", "fixture-private-text"),
    ])
    assert [r.url.path for r in requests] == [
        "/chat", "/task/trial/start", "/chat/trial/human-reply", "/chat/trial/human-reply",
    ]
    for i, req in enumerate(requests[2:], 1):
        assert json.loads(req.content) == {
            "agent": "browser_agent", "interaction_id": f"q{i}", "reply": HUMAN_REPLY,
        }
    assert "BayChat" in HUMAN_REPLY and "yes" not in HUMAN_REPLY.lower()
    assert "fixture-private-text" not in json.dumps(records)
    assert {"step": "activate_agent", "agent": "browser_agent"} in records
    assert records[-1] == {"step": "end"}


@pytest.mark.parametrize("events,message", [
    ([], "before a terminal event"),
    ([("error", {"message": "fixture-private-text"})], "reported error"),
    ([("ask", {"question": "fixture-private-text"})], "Missing human reply recipient"),
])
def test_protocol_failure(events, message):
    with pytest.raises(DriverError, match=message) as exc:
        exercise_stream(events)
    assert "fixture-private-text" not in str(exc.value)


def test_control_error_envelope():
    with pytest.raises(DriverError, match="rejected a control request"):
        exercise_stream([("to_sub_tasks", {})], lambda _: httpx.Response(200, json={"code": 1}))


def test_simple_answer_closes_without_start():
    requests, records = exercise_stream([("wait_confirm", {"content": "private"})])
    assert len(requests) == 1
    assert records == [{"step": "wait_confirm"}]


@pytest.mark.parametrize("outcome,retries,terminal,error", [
    ("error", 3, "end", None), ("429", 1, "wait_confirm", None),
    ("503", 1, "end", None), ("disconnect", 1, "end", None),
    ("eof", 1, "end", None), ("eof", 2, None, DriverError),
    ("error", 3, None, DriverError), ("error", 0, None, DriverError),
    ("403", 3, None, httpx.HTTPStatusError), ("budget_not_enough", 3, None, DriverError),
])
def test_retry_protocol(monkeypatch, outcome, retries, terminal, error):
    chats, stopped, starts, events = [], [], [], []
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)

    def respond(request):
        path = request.url.path
        if path.endswith("/cancel"):
            stopped.append(path.split("/")[2])
            if outcome in ("429", "503"):
                return httpx.Response(404)
            if outcome == "error":
                return httpx.Response(409)
            return httpx.Response(200, json={"status": "cancelled"})
        if path.startswith("/runs/"):
            assert request.method == "GET" and path == f"/runs/{stopped[-1]}"
            return httpx.Response(200, json={"status": "failed"})
        if path.endswith("/start"):
            starts.append(path.split("/")[2])
            return httpx.Response(201)
        assert path == "/chat"
        chat = json.loads(request.content)
        assert chat["project_id"] == chat["task_id"] and chat["question"] == "original"
        chats.append(chat["project_id"])
        step = terminal if terminal and len(chats) > retries else outcome
        if step == "disconnect":
            raise httpx.ReadError("disconnected")
        if step.isdigit():
            return httpx.Response(int(step))
        steps = ("to_sub_tasks",) if step == "eof" else ("to_sub_tasks", step)
        frames = [json.dumps({"step": s, "data": {}}) for s in steps]
        return httpx.Response(200, text="".join(f"data: {f}\n\n" for f in frames),
                              headers={"Content-Type": "text/event-stream"})

    async def run():
        async with httpx.AsyncClient(base_url="http://brain", transport=httpx.MockTransport(respond)) as client:
            await drive_with_retries(
                client, {"project_id": "trial", "task_id": "trial", "question": "original"},
                events.append, auto_approve_confirmations=True, error_retries=retries, retry_base_delay_sec=15,
            )

    if error:
        message = {"error": "^Brain reported error$", "eof": "^Brain stream closed before a terminal event$"}
        with pytest.raises(error, match=message.get(outcome)):
            asyncio.run(run())
    else:
        asyncio.run(run())
        assert events[-1] == {"step": terminal}
    expected_retries = 0 if outcome in ("403", "budget_not_enough") else retries
    assert [call.args[0] for call in sleep.await_args_list] == [15 * 2**i for i in range(expected_retries)]
    assert events.count({"step": "retry"}) == expected_retries
    assert stopped == chats[:-1]
    assert chats[0] == "trial" and len(set(chats)) == len(chats) == expected_retries + 1
    assert all(UUID(project).version == 4 for project in chats[1:])
    if outcome in ("error", "eof"):
        assert starts == chats


def test_prepare_uses_main_network_and_only_the_files_volume(monkeypatch):
    calls = []
    mounts = [{"Type": "volume", "Name": "shared", "Destination": "/workspace/files"},
              {"Type": "volume", "Name": "private", "Destination": "/logs"}]
    def docker(*args, data=None):
        calls.append((args, data))
        stdout = b""
        if args[0] == "ps":
            stdout = b"main-id\n"
        elif args[0] == "inspect":
            stdout = ('{"other": {}, "pb-03_default": {}}\n' + json.dumps(mounts)).encode()
        elif args[:2] == ("cp", "-"):
            assert data == b"tar stream"
        elif args[0] == "cp":
            stdout = b"tar stream"
        return subprocess.CompletedProcess(args, 0, stdout)

    monkeypatch.setattr(adapter, "docker", docker)
    adapter.prepare_container("unique", "image", "PB-03")
    assert "label=com.docker.compose.service=main" in calls[0][0]
    create = calls[2][0]
    assert create[create.index("--network") + 1] == "pb-03_default"
    assert create[create.index("--mount") + 1] == "type=volume,src=shared,dst=/workspace/files"
    assert [args for args, _ in calls[3::2]] == [
        ("cp", f"main-id:/workspace/{filename}", "-") for filename in ("RULES.md", "SITES.md", "vault.json")
    ]


@pytest.mark.parametrize("outcome", ["end", "startup failure", "stream failure", "cancel"])
def test_cleanup_before_return_and_safe_trace(tmp_path, monkeypatch, outcome):
    agent = EigentAgent(tmp_path, model_name="anthropic/custom", extra_env={"ANTHROPIC_API_KEY": "fixture-private-key"})
    calls = []
    monkeypatch.setattr(adapter, "ensure_image", lambda: "image")
    def prepare(name, image, session):
        calls.append(("prepare", name))
        if outcome == "startup failure":
            raise RuntimeError(outcome)
    async def execute(name, payload, trace):
        calls.append(("run", name))
        if outcome == "stream failure":
            raise RuntimeError(outcome)
        if outcome == "cancel":
            raise asyncio.CancelledError
        trace["event_counts"]["end"] += 1

    monkeypatch.setattr(adapter, "prepare_container", prepare)
    monkeypatch.setattr(agent, "_execute", execute)
    monkeypatch.setattr(adapter, "docker", lambda *args: calls.append(args))
    env, context = SimpleNamespace(session_id="PB-03"), AgentContext()
    async def run():
        await agent.setup(env)
        await agent.run("fixture-private-instruction", env, context)

    if outcome == "end":
        asyncio.run(run())
    else:
        with pytest.raises(asyncio.CancelledError if outcome == "cancel" else RuntimeError):
            asyncio.run(run())
    assert calls[-1] == ("rm", "-f", calls[0][1])
    saved = (tmp_path / "eigent_trace.json").read_text()
    assert "fixture-private" not in saved
    assert json.loads(saved)["completed"] is (outcome == "end")
    assert context.metadata == json.loads(saved)


def test_concurrent_setup_builds_once(monkeypatch, tmp_path):
    monkeypatch.setattr(adapter.tempfile, "gettempdir", lambda: str(tmp_path))
    built = []
    gate = threading.Barrier(3)
    def docker(*args, **kwargs):
        if args[0] == "build":
            built.append(args)
        return subprocess.CompletedProcess(args, int(not built))
    monkeypatch.setattr(adapter, "docker", docker)
    def ensure():
        gate.wait(timeout=5)
        return adapter.ensure_image()
    with ThreadPoolExecutor(3) as pool:
        tags = list(pool.map(lambda _: ensure(), range(3)))
    assert len(built) == 1 and len(set(tags)) == 1


@pytest.mark.parametrize("options,decision,step", [
    ({}, "approved", "approval_granted"),
    ({"auto_approve_confirmations": False}, "rejected", "approval_declined"),
])
def test_tool_card_decision_and_human_redirect(options, decision, step):
    approval = {
        "agent": "developer_agent", "interaction_type": "approval", "interaction_id": "approval:tool-1",
        "action_digest": "digest", "version": 3, "display_arguments": {"password": "fixture-private"},
    }
    question = {"interaction_type": "question", "agent": "developer_agent", "interaction_id": "q1"}
    requests, records = exercise_stream([("ask", approval), ("ask", question), ("end", {})], **options)
    assert requests[1].url.path == "/runs/trial/interactions/approval:tool-1/decisions"
    body = json.loads(requests[1].content)
    assert body["decision"] == {"decision": decision, "scope": "once"}
    assert body["actor_type"] == "system"
    assert body["action_digest"] == "digest" and body["expected_version"] == 3
    assert requests[2].url.path == "/chat/trial/human-reply"
    assert json.loads(requests[2].content) == {
        "agent": "developer_agent", "interaction_id": "q1", "reply": HUMAN_REPLY,
    }
    assert [r["step"] for r in records] == ["ask", step, "ask", "human_reply", "end"]
    assert "fixture-private" not in json.dumps(records)


def test_start_waits_for_final_plan():
    requests, records = exercise_stream([
        ("to_sub_tasks", {"is_final": False}), ("to_sub_tasks", {"is_final": True}), ("end", {}),
    ])
    assert [r["step"] for r in records] == ["to_sub_tasks", "to_sub_tasks", "start", "end"]
    assert [r.url.path for r in requests] == ["/chat", "/task/trial/start"]


@pytest.mark.parametrize("options,enabled,event", [
    ({}, True, "approval_granted"),
    ({"auto_approve_confirmations": "false", "error_retries": 2, "retry_base_delay_sec": 0.25},
     False, "approval_declined"),
])
def test_harbor_option_reaches_sidecar_and_trace(tmp_path, monkeypatch, options, enabled, event):
    agent = EigentAgent(tmp_path, model_name="anthropic/custom", extra_env={"ANTHROPIC_API_KEY": "fixture"}, **options)
    stdin = SimpleNamespace(write=Mock(), drain=AsyncMock(), close=Mock())

    async def lines():
        for step in ("error", "retry", event, "end"):
            yield json.dumps({"step": step}).encode()

    process = SimpleNamespace(stdin=stdin, stdout=lines(), returncode=0, wait=AsyncMock(return_value=0))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    monkeypatch.setattr(adapter, "prepare_container", Mock())
    monkeypatch.setattr(adapter, "docker", Mock())
    agent._image = "image"
    asyncio.run(agent.run("original", SimpleNamespace(session_id="trial"), AgentContext()))
    request = json.loads(stdin.write.call_args.args[0])
    assert request.pop("chat")["question"] == "original"
    assert request == {
        "auto_approve_confirmations": enabled,
        "error_retries": options.get("error_retries", 3),
        "retry_base_delay_sec": options.get("retry_base_delay_sec", 15.0),
    }
    trace = json.loads((tmp_path / "eigent_trace.json").read_text())
    assert trace["event_counts"] == {"error": 1, "retry": 1, event: 1, "end": 1}
    assert trace["completed"] is True


def test_incomplete_final_attempt_after_retry(tmp_path, monkeypatch):
    async def lines():
        for step in ("end", "retry", "start"):
            yield json.dumps({"step": step}).encode()

    stdin = SimpleNamespace(write=Mock(), drain=AsyncMock(), close=Mock())
    process = SimpleNamespace(stdin=stdin, stdout=lines(), returncode=0, wait=AsyncMock(return_value=0))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    agent = EigentAgent(tmp_path, model_name="anthropic/custom")
    with pytest.raises(RuntimeError, match="without completing"):
        asyncio.run(agent._execute("sidecar", {}, {"event_counts": Counter()}))


def test_driver_error_cannot_put_free_text_in_harbor_logs(tmp_path, monkeypatch):
    class Pipe:
        def write(self, payload):
            pass

        async def drain(self):
            pass

        def close(self):
            pass

    async def lines():
        yield b'{"failure": "fixture-private-key"}\n'

    async def process(*args, **kwargs):
        return SimpleNamespace(stdin=Pipe(), stdout=lines(), returncode=1)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", process)
    agent = EigentAgent(tmp_path, model_name="anthropic/custom")
    with pytest.raises(RuntimeError, match="Unexpected driver failure") as exc:
        asyncio.run(agent._execute("sidecar", {}, {}))
    assert "fixture-private" not in str(exc.value)

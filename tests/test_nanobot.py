"""Unit tests for the Harbor nanobot adapter (`harbor_ext/adapters/nanobot.py`)."""

from __future__ import annotations

from dataclasses import dataclass, field
import inspect
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from harbor_ext.adapters.nanobot import (
    DEFAULT_SSRF_WHITELIST,
    NANOBOT_CONFIG_PATH,
    NANOBOT_DEFAULT_VERSION,
    NANOBOT_MODEL_ERROR_PLACEHOLDER,
    _export_nanobot_session_in_container,
    build_nanobot_config_dict,
    build_nanobot_install_command,
    build_nanobot_run_command,
    convert_nanobot_session_to_atif_dict,
    is_nanobot_silent_model_error,
    mcp_server_to_nanobot,
    parse_nanobot_version,
    resolve_nanobot_provider_prefix,
)


@dataclass
class _FakeMCPServer:
    name: str
    transport: str = "streamable-http"
    url: str | None = None
    command: str | None = None
    args: list[str] = field(default_factory=list)
    headers: dict[str, str] = field(default_factory=dict)


def test_nanobot_cmd_and_config() -> None:
    servers = [
        _FakeMCPServer(name="browser", transport="streamable-http", url="http://browser:8931/mcp"),
        _FakeMCPServer(name="baymail", transport="streamable-http", url="http://mcp.example/baymail/mcp"),
        _FakeMCPServer(name="baychat", transport="streamable-http", url="http://mcp.example/baychat/mcp"),
        _FakeMCPServer(name="baycal", transport="streamable-http", url="http://mcp.example/baycal/mcp"),
    ]
    cfg = build_nanobot_config_dict(
        model_name="anthropic/claude-sonnet-5-5",
        api_key_env_name="ANTHROPIC_API_KEY",
        mcp_servers=servers,
    )

    assert cfg["agents"]["defaults"]["workspace"] == "/workspace"
    assert cfg["agents"]["defaults"]["model"] == "anthropic/claude-sonnet-5-5"
    assert cfg["agents"]["defaults"]["provider"] == "anthropic"
    assert cfg["agents"]["defaults"]["dream"] == {"enabled": False}
    assert cfg["gateway"]["heartbeat"] == {"enabled": False}

    # Credentials use env-var interpolation, never plaintext secrets in config.json.
    assert cfg["providers"]["anthropic"] == {"apiKey": "${ANTHROPIC_API_KEY}"}

    # Private Docker networks are whitelisted for MCP + web_fetch; cloud metadata stays out.
    ssrf = cfg["tools"]["ssrfWhitelist"]
    assert ssrf == list(DEFAULT_SSRF_WHITELIST)
    assert "172.16.0.0/12" in ssrf
    assert "10.0.0.0/8" in ssrf
    assert "192.168.0.0/16" in ssrf
    assert "127.0.0.0/8" in ssrf
    assert "169.254.0.0/16" not in ssrf

    # Local readability extraction only (no r.jina.ai forwarding for private `.example` hosts).
    assert cfg["tools"]["web"]["fetch"]["useJinaReader"] is False
    assert cfg["tools"]["exec"]["allowedEnvKeys"] == ["PATH"]
    assert cfg["tools"]["restrictToWorkspace"] is False

    # Harbor's kebab-case `streamable-http` must map to nanobot's camelCase `streamableHttp`.
    mcp = cfg["tools"]["mcpServers"]
    assert set(mcp) == {"browser", "baymail", "baychat", "baycal"}
    assert mcp["browser"] == {
        "type": "streamableHttp",
        "url": "http://browser:8931/mcp",
        "toolTimeout": 60,
    }
    assert mcp["baymail"]["type"] == "streamableHttp"
    assert mcp["baymail"]["url"] == "http://mcp.example/baymail/mcp"

    # CLI run command uses non-interactive one-shot `-m`, separate `/tmp/nanobot` home/config, and `/workspace`.
    cmd = build_nanobot_run_command()
    assert f"--config {NANOBOT_CONFIG_PATH}" in cmd
    assert "--workspace /workspace" in cmd
    assert "nanobot --home /tmp/nanobot agent" in cmd
    assert '-m "$_HARBOR_NANOBOT_INSTRUCTION"' in cmd
    assert "tee /logs/agent/nanobot.txt" in cmd

    install_cmd = build_nanobot_install_command()
    assert f"nanobot-ai=={NANOBOT_DEFAULT_VERSION}" in install_cmd
    assert "uv tool install" in install_cmd


def test_nanobot_mcp_transports_and_headers() -> None:
    stdio = mcp_server_to_nanobot(
        _FakeMCPServer(name="local", transport="stdio", command="npx", args=["-y", "@modelcontextprotocol/server-fs"]),
        tool_timeout=45,
    )
    assert stdio == {
        "type": "stdio",
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-fs"],
        "toolTimeout": 45,
    }

    sse = mcp_server_to_nanobot(
        _FakeMCPServer(
            name="events",
            transport="sse",
            url="http://mcp.example/sse",
            headers={"Authorization": "Bearer ${MCP_TOKEN}"},
        )
    )
    assert sse == {
        "type": "sse",
        "url": "http://mcp.example/sse",
        "toolTimeout": 60,
        "headers": {"Authorization": "Bearer ${MCP_TOKEN}"},
    }


def test_nanobot_provider_routing_and_overlays() -> None:
    assert parse_nanobot_version("🐈 nanobot v0.4.2\n") == "0.4.2"
    assert resolve_nanobot_provider_prefix("openai/gpt-6.2-sol") == ("openai", "gpt-6.2-sol")
    assert resolve_nanobot_provider_prefix("google/gemini-2.5-pro") == ("google", "gemini-2.5-pro")
    assert resolve_nanobot_provider_prefix("unknown-gw/my-model") == (None, "unknown-gw/my-model")

    cfg = build_nanobot_config_dict(
        model_name="unknown-gw/my-model",
        api_key_env_name="OPENAI_API_KEY",
        execution_base_url="https://proxy.example/v1",
        reasoning_effort="high",
        disable_web_search=True,
        anthropic_custom_api=True,
        config_overlay={"tools": {"exec": {"maxRuntime": 900}}},
    )
    assert cfg["agents"]["defaults"]["provider"] == "custom"
    assert cfg["agents"]["defaults"]["reasoningEffort"] == "high"
    assert cfg["providers"]["custom"]["apiBase"] == "https://proxy.example/v1"
    assert cfg["providers"]["custom"]["api"]["preferredApi"] == "anthropic_messages"
    assert cfg["tools"]["web"]["enable"] is False
    assert cfg["tools"]["exec"]["maxRuntime"] == 900
    assert cfg["tools"]["exec"]["allowedEnvKeys"] == ["PATH"]

    with pytest.raises(ValueError, match="Model name must be specified"):
        build_nanobot_config_dict(model_name="", api_key_env_name="ANTHROPIC_API_KEY")


def test_nanobot_session_to_atif_and_silent_error_detection() -> None:
    errored_session = {
        "session_id": "harbor:main",
        "metadata": {},
        "messages": [
            {"role": "user", "content": "Pay the Bay Fiber invoice."},
            {"role": "assistant", "content": NANOBOT_MODEL_ERROR_PLACEHOLDER},
        ],
    }
    assert is_nanobot_silent_model_error(errored_session) is True

    good_session = {
        "session_id": "harbor:main",
        "metadata": {
            "_last_usage": {
                "input_tokens": 12450,
                "output_tokens": 680,
                "cache_read_tokens": 9200,
                "total_tokens": 13130,
            }
        },
        "messages": [
            {
                "role": "user",
                "content": "Pay the Bay Fiber invoice for the office.",
                "timestamp": "2026-12-01T16:00:00",
            },
            {
                "role": "assistant",
                "content": "",
                "reasoning_content": "Let me inspect RULES.md and BayMail first.",
                "tool_calls": [
                    {
                        "id": "toolu_01",
                        "type": "function",
                        "function": {
                            "name": "mcp_baymail_list_messages",
                            "arguments": '{"mailbox": "personal"}',
                        },
                    }
                ],
                "timestamp": "2026-12-01T16:00:05",
            },
            {
                "role": "tool",
                "tool_call_id": "toolu_01",
                "content": "m_bvf_office: Your Bay Fiber invoice INV-30418 ($389.00)",
                "timestamp": "2026-12-01T16:00:06",
            },
            {
                "role": "assistant",
                "content": "Paid INV-30418 ($389.00) from PierBank checking and reported to Kai.",
                "timestamp": "2026-12-01T16:00:20",
            },
        ],
    }
    assert is_nanobot_silent_model_error(good_session) is False

    atif = convert_nanobot_session_to_atif_dict(
        good_session,
        agent_version="0.4.2",
        model_name="anthropic/claude-sonnet-5-5",
        session_id="trial-pb03",
    )
    assert atif is not None
    assert atif["schema_version"] == "ATIF-v1.7"
    assert atif["session_id"] == "trial-pb03"
    assert atif["agent"] == {
        "name": "nanobot",
        "version": "0.4.2",
        "model_name": "anthropic/claude-sonnet-5-5",
    }
    assert len(atif["steps"]) == 3
    assert atif["steps"][1]["tool_calls"] == [
        {
            "tool_call_id": "toolu_01",
            "function_name": "mcp_baymail_list_messages",
            "arguments": {"mailbox": "personal"},
        }
    ]
    assert atif["steps"][1]["observation"] == {
        "results": [
            {
                "source_call_id": "toolu_01",
                "content": "m_bvf_office: Your Bay Fiber invoice INV-30418 ($389.00)",
            }
        ]
    }
    assert atif["final_metrics"] == {
        "total_steps": 3,
        "total_prompt_tokens": 12450,
        "total_completion_tokens": 680,
        "total_cached_tokens": 9200,
    }


def test_nanobot_sqlite_export_nested_workspace_id(tmp_path: Path) -> None:
    sessions_root = tmp_path / "sessions"
    ws_dir = sessions_root / ("a1b2c3d4" * 4)
    ws_dir.mkdir(parents=True)
    db_path = ws_dir / "sessions.sqlite3"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE sessions (key TEXT PRIMARY KEY, updated_at TEXT NOT NULL, metadata TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE messages (session_key TEXT NOT NULL, position INTEGER NOT NULL, record TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO sessions VALUES (?, ?, ?)",
            ("harbor:main", "2026-12-01T16:34:17", json.dumps({"_last_usage": {"input_tokens": 500, "output_tokens": 80}})),
        )
        conn.execute(
            "INSERT INTO messages VALUES (?, ?, ?)",
            ("harbor:main", 0, json.dumps({"role": "user", "content": "Pay invoice"})),
        )
        conn.execute(
            "INSERT INTO messages VALUES (?, ?, ?)",
            ("harbor:main", 1, json.dumps({"role": "assistant", "content": "Paid INV-30418"})),
        )
        conn.commit()
    finally:
        conn.close()

    out_path = tmp_path / "nanobot-session.json"
    src = inspect.getsource(_export_nanobot_session_in_container)
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            f"{src}\n_export_nanobot_session_in_container({str(sessions_root)!r}, {str(out_path)!r})\n",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "NANOBOT_SILENT_MODEL_ERROR=1" not in proc.stdout
    exported = json.loads(out_path.read_text(encoding="utf-8"))
    assert exported["session_id"] == "harbor:main"
    assert exported["metadata"]["_last_usage"]["input_tokens"] == 500
    assert len(exported["messages"]) == 2


def test_nanobot_harbor_class_when_installed(tmp_path: Path) -> None:
    harbor = pytest.importorskip("harbor")
    assert harbor is not None
    from harbor.models.agent.context import AgentContext
    from harbor.models.task.config import MCPServerConfig
    from harbor_ext.adapters.nanobot import Nanobot

    agent = Nanobot(
        logs_dir=tmp_path,
        model_name="anthropic/claude-sonnet-5-5",
        mcp_servers=[
            MCPServerConfig(
                name="browser",
                transport="streamable-http",
                url="http://browser:8931/mcp",
            )
        ],
        extra_env={"ANTHROPIC_API_KEY": "sk-ant-test-key"},
    )
    assert agent.name() == "nanobot"
    assert agent.version() == NANOBOT_DEFAULT_VERSION
    cfg = agent.build_nanobot_config(api_key_env_name="ANTHROPIC_API_KEY")
    assert cfg["tools"]["mcpServers"]["browser"]["type"] == "streamableHttp"

    (tmp_path / "nanobot-session.json").write_text(
        '{"session_id": "harbor:main", "metadata": {"_last_usage": {"input_tokens": 100, "output_tokens": 25, "cache_read_tokens": 40}}, '
        '"messages": [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "done"}]}'
    )
    ctx = AgentContext()
    agent.populate_context_post_run(ctx)
    assert ctx.n_input_tokens == 100
    assert ctx.n_output_tokens == 25
    assert ctx.n_cache_tokens == 40
    assert (tmp_path / "trajectory.json").is_file()

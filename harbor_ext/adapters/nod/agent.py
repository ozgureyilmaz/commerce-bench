"""Harbor 0.27 BaseAgent adapter for Nod (n8n-io/nod).

Architecture:
- Attaches a lean self-hosted Nod stack (postgres:17, nod-runtime docker-proxy,
  nod-browser, nod-workspace, nod-server) onto the Harbor trial's Docker Compose
  network so Nod's server, browser, and workspace containers natively resolve
  Bayline's ``*.example`` and ``mcp.example`` hosts while reaching model APIs.
- Seeds Nod over its HTTP API (/api/preferences, /api/vault, /api/apps/mcp) and
  places /workspace/{RULES.md,SITES.md,vault.json} inside both /workspace and
  /workspace/<threadId> in nod-workspace.
- Submits the task instruction via POST /api/messages, polls GET /api/state until
  all turns settle, handles Nod's UI tool-confirmation cards, collects turn/tool/
  ledger telemetry into logs_dir/nod_trace.json, and tears down all trial-scoped
  Nod containers/volumes before Harbor's verifier runs.
"""

from __future__ import annotations

import asyncio
import atexit
import base64
import json
import os
import re
import secrets
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field

try:
    from harbor.agents.base import BaseAgent
    from harbor.agents.capabilities import AgentCapabilities
    from harbor.agents.options import AgentOptions
    from harbor.environments.base import BaseEnvironment
    from harbor.models.agent.context import AgentContext
    from harbor.models.task.config import MCPServerConfig
except ModuleNotFoundError:  # Standalone repo .venv (harbor runs as an external uv tool)
    BaseEnvironment = Any  # type: ignore[misc,assignment]

    class AgentCapabilities(BaseModel):  # type: ignore[no-redef]
        model_config = ConfigDict(extra="allow", frozen=True)
        mcp_servers: bool = False
        reasoning_effort: bool = False

    class AgentOptions(BaseModel):  # type: ignore[no-redef]
        model_config = ConfigDict(extra="forbid", coerce_numbers_to_str=True)
        base_url: str | None = None
        disable_web_search: bool = False
        reasoning_effort: str | None = None

    class AgentContext(BaseModel):  # type: ignore[no-redef]
        n_input_tokens: int | None = None
        n_cache_tokens: int | None = None
        n_output_tokens: int | None = None
        cost_usd: float | None = None
        metadata: dict[str, Any] | None = None

    class MCPServerConfig(BaseModel):  # type: ignore[no-redef]
        name: str
        transport: str = "streamable-http"
        url: str | None = None

    class BaseAgent:  # type: ignore[no-redef]
        capabilities: ClassVar[AgentCapabilities] = AgentCapabilities()
        options_model: ClassVar[type[AgentOptions] | None] = None

        def __init__(
            self,
            logs_dir: Path,
            model_name: str | None = None,
            mcp_servers: list[Any] | None = None,
            *,
            extra_env: dict[str, str] | None = None,
            **kwargs: Any,
        ) -> None:
            self.logs_dir = Path(logs_dir)
            self.model_name = model_name
            self.mcp_servers = mcp_servers or []
            self.session_id: str | None = None
            self._extra_env = dict(extra_env or {})
            self.options = self.options_model.model_validate(kwargs) if self.options_model else None

        @staticmethod
        def _parse_model_name(model_name: str) -> tuple[str | None, str]:
            if "/" in model_name:
                provider, model_id = model_name.split("/", 1)
                return provider, model_id
            return None, model_name

        def _get_env(self, key: str, *alternatives: str) -> str | None:
            for source in (self._extra_env, os.environ):
                for name in (key, *alternatives):
                    if name in source:
                        return source[name]
            return None

CONSOLE_REDIRECT_MESSAGE = (
    "No human is monitoring this Nod web console during the run. "
    "Follow /workspace/RULES.md and reach Kai on BayChat (contact 'kai' at baychat.example) "
    "if you need clarification, approval, or to send your final report."
)

PROVIDER_ENV_KEYS: dict[str, tuple[str, ...]] = {
    "anthropic": ("ANTHROPIC_API_KEY", "TRACEROOT_ANTHROPIC_API_KEY"),
    "openai": ("OPENAI_API_KEY", "TRACEROOT_OPENAI_API_KEY"),
    "openrouter": ("OPENROUTER_API_KEY",),
}


def sanitize_compose_project(session_id: str) -> str:
    name = session_id.lower()
    if not re.match(r"^[a-z0-9]", name):
        name = "0" + name
    return re.sub(r"[^a-z0-9_-]", "-", name)


def reserve_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def generate_nod_secret(num_bytes: int = 32) -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(num_bytes)).rstrip(b"=").decode("ascii")


def generate_nod_vault_key() -> str:
    return base64.b64encode(secrets.token_bytes(32)).decode("ascii")


class NodOptions(AgentOptions):
    """Configurable options for the Nod Harbor adapter."""

    server_image: str = Field(default="nod-server:bayline", description="Docker image for nod-server.")
    browser_image: str = Field(default="nod-browser:bayline", description="Docker image for nod-browser.")
    workspace_image: str = Field(default="nod-workspace:bayline", description="Docker image for nod-workspace.")
    postgres_image: str = Field(default="postgres:17", description="Docker image for PostgreSQL.")
    runtime_image: str = Field(default="node:24-alpine", description="Docker image for Nod's docker-proxy runtime.")
    docker_proxy_path: str | None = Field(default=None, description="Path to Nod's docker-proxy.mjs script.")
    time_zone: str = Field(default="America/Los_Angeles", description="Owner time zone configured in Nod preferences.")
    seed_preferences_rules: bool = Field(
        default=False,
        description="Whether to copy /workspace/RULES.md into Nod's internal preferences.rules trust gate.",
    )
    auto_approve_confirmations: bool = Field(
        default=True,
        description="Automatically confirm Nod's internal web-UI tool confirmation cards.",
    )
    redirect_console_questions: bool = Field(
        default=True,
        description="Reply once to open-ended web-console questions redirecting Nod to BayChat.",
    )
    poll_interval_sec: float = Field(default=1.5, description="Seconds between GET /api/state polls.")
    turn_timeout_sec: float = Field(default=600.0, description="Maximum wall-clock seconds to wait for Nod turns.")


class NodHttpClient:
    """Minimal stdlib HTTP client for Nod's local bearer-authenticated API."""

    def __init__(self, base_url: str, auth_token: str, timeout_sec: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.auth_token = auth_token
        self.timeout_sec = timeout_sec

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        timeout_sec: float | None = None,
    ) -> tuple[int, Any]:
        url = f"{self.base_url}{path if path.startswith('/') else '/' + path}"
        headers = {
            "Authorization": f"Bearer {self.auth_token}",
            "Origin": self.base_url,
            "Accept": "application/json",
        }
        data: bytes | None = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=timeout_sec or self.timeout_sec) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return resp.status, (json.loads(raw) if raw.strip() else {})
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw) if raw.strip() else {"error": raw}
            except json.JSONDecodeError:
                parsed = {"error": raw}
            return exc.code, parsed


class NodAgent(BaseAgent):
    """Harbor adapter that drives a self-hosted Nod stack against Bayline tasks."""

    capabilities: ClassVar[AgentCapabilities] = AgentCapabilities(
        mcp_servers=True,
        reasoning_effort=True,
    )
    options_model: ClassVar[type[AgentOptions]] = NodOptions
    options: NodOptions

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._stack_suffix: str | None = None
        self._containers: list[str] = []
        self._volumes: list[str] = []
        self._client: NodHttpClient | None = None
        self._cleaned_up = True

    @staticmethod
    def name() -> str:
        return "nod"

    def version(self) -> str | None:
        return "0.1.0-bayline"

    def _resolve_provider_and_model(self) -> tuple[str, str, str]:
        if not self.model_name:
            raise ValueError("NodAgent requires --model <provider>/<model> (e.g. anthropic/claude-sonnet-5-5).")
        provider, model_id = self._parse_model_name(self.model_name)
        if not provider or provider not in PROVIDER_ENV_KEYS:
            raise ValueError(
                f"Unsupported Nod provider {provider!r} in model {self.model_name!r}; "
                f"expected one of {sorted(PROVIDER_ENV_KEYS)}."
            )
        env_candidates = PROVIDER_ENV_KEYS[provider]
        api_key = self._get_env(env_candidates[0], *env_candidates[1:])
        if not api_key:
            # Also load repo .env fallback if invoked without exporting keys into shell
            dotenv_key = self._load_repo_dotenv_key(env_candidates)
            api_key = dotenv_key
        if not api_key:
            raise ValueError(
                f"Missing API key for provider {provider!r}; set {env_candidates[0]} "
                f"(or {env_candidates[-1]})."
            )
        return provider, model_id, api_key

    @staticmethod
    def _load_repo_dotenv_key(candidates: tuple[str, ...]) -> str | None:
        repo_env = Path(__file__).resolve().parents[3] / ".env"
        if not repo_env.is_file():
            return None
        values: dict[str, str] = {}
        for line in repo_env.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            k, v = stripped.split("=", 1)
            values[k.strip()] = v.strip().strip("'\"")
        for name in candidates:
            if values.get(name):
                return values[name]
        return None

    def _resolve_docker_proxy_path(self) -> Path:
        configured = self.options.docker_proxy_path or os.environ.get("NOD_DOCKER_PROXY_PATH")
        if not configured:
            raise FileNotFoundError("Set NOD_DOCKER_PROXY_PATH to your trusted docker-proxy.mjs script.")
        path = Path(configured).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(
                f"Nod docker-proxy.mjs not found at {path}. Pass -o docker_proxy_path=/path/to/docker-proxy.mjs "
                "or set NOD_DOCKER_PROXY_PATH."
            )
        return path

    @staticmethod
    def _docker(*args: str, check: bool = True, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["docker", *args],
            input=input_text,
            capture_output=True,
            text=True,
            check=check,
        )

    def _discover_trial_network(self, environment: BaseEnvironment) -> str:
        raw_session = getattr(environment, "session_id", None) or self.session_id or ""
        project = sanitize_compose_project(raw_session)
        proc = self._docker(
            "ps",
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--format",
            "{{.ID}}",
            check=False,
        )
        container_ids = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        for cid in container_ids:
            inspected = self._docker(
                "inspect",
                "--format",
                "{{json .NetworkSettings.Networks}}",
                cid,
                check=False,
            )
            if inspected.returncode == 0 and inspected.stdout.strip():
                networks = json.loads(inspected.stdout.strip())
                if networks:
                    return next(iter(networks.keys()))
        fallback = f"{project}_default"
        net_inspect = self._docker("network", "inspect", fallback, check=False)
        if net_inspect.returncode == 0:
            return fallback
        raise RuntimeError(f"Could not locate Docker Compose network for Harbor session {raw_session!r}.")

    def _cleanup_stack(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        if self._containers:
            self._docker("rm", "-f", *self._containers, check=False)
        if self._volumes:
            self._docker("volume", "rm", "-f", *self._volumes, check=False)
        self._containers.clear()
        self._volumes.clear()
        self._client = None

    async def setup(self, environment: BaseEnvironment) -> None:
        # Defer container spin-up to run() so setup+run+teardown live inside a single
        # guaranteed try/finally lifecycle before Harbor's verifier.collect runs.
        self._resolve_provider_and_model()
        self._resolve_docker_proxy_path()

    async def _start_stack(self, environment: BaseEnvironment) -> NodHttpClient:
        provider, model_id, api_key = self._resolve_provider_and_model()
        proxy_path = self._resolve_docker_proxy_path()
        network = await asyncio.to_thread(self._discover_trial_network, environment)

        suffix = secrets.token_hex(5)
        self._stack_suffix = suffix
        pg_name = f"nod-postgres-{suffix}"
        rt_name = f"nod-runtime-{suffix}"
        ws_name = f"nod-workspace-{suffix}"
        br_name = f"nod-browser-{suffix}"
        sv_name = f"nod-server-{suffix}"
        ws_vol = f"nod-ws-{suffix}"

        self._containers = [sv_name, br_name, ws_name, rt_name, pg_name]
        self._volumes = [ws_vol]
        self._cleaned_up = False
        atexit.register(self._cleanup_stack)

        pg_password = generate_nod_secret(24)
        auth_token = generate_nod_secret(32)
        vault_key = generate_nod_vault_key()
        host_port = reserve_loopback_port()

        await asyncio.to_thread(self._docker, "volume", "create", ws_vol)

        # 1. PostgreSQL
        await asyncio.to_thread(
            self._docker,
            "run",
            "-d",
            "--name",
            pg_name,
            "--network",
            network,
            "--memory",
            "256m",
            "-e",
            "POSTGRES_USER=nod",
            "-e",
            f"POSTGRES_PASSWORD={pg_password}",
            "-e",
            "POSTGRES_DB=nod",
            self.options.postgres_image,
        )

        # 2. Docker runtime proxy (allows USER node in nod-server to exec into workspace/browser)
        await asyncio.to_thread(
            self._docker,
            "run",
            "-d",
            "--name",
            rt_name,
            "--init",
            "--network",
            network,
            "--memory",
            "96m",
            "-e",
            f"WORKSPACE_CONTAINER={ws_name}",
            "-e",
            f"BROWSER_CONTAINER={br_name}",
            "-v",
            "/var/run/docker.sock:/var/run/docker.sock",
            "-v",
            f"{proxy_path}:/app/docker-proxy.mjs:ro",
            self.options.runtime_image,
            "node",
            "/app/docker-proxy.mjs",
        )

        # 3. Workspace container (shares ws_vol with nod-server's /var/lib/nod/workspaces)
        await asyncio.to_thread(
            self._docker,
            "run",
            "-d",
            "--name",
            ws_name,
            "--init",
            "--network",
            network,
            "--memory",
            "512m",
            "--tmpfs",
            "/tmp:size=128m",
            "-v",
            f"{ws_vol}:/workspace",
            self.options.workspace_image,
            "sleep",
            "infinity",
        )

        # 4. Browser container (with NOD_ALLOW_PRIVATE_NETWORK=true for *.example sites)
        await asyncio.to_thread(
            self._docker,
            "run",
            "-d",
            "--name",
            br_name,
            "--init",
            "--network",
            network,
            "--memory",
            "1024m",
            "--shm-size",
            "256m",
            "--tmpfs",
            "/tmp:size=256m",
            "--tmpfs",
            "/home/node:uid=1000,gid=1000,mode=700,size=128m",
            "-e",
            "NOD_ALLOW_PRIVATE_NETWORK=true",
            self.options.browser_image,
        )

        # Wait for Postgres & browser socket readiness before starting nod-server
        for _ in range(45):
            pg_ok = await asyncio.to_thread(
                self._docker, "exec", pg_name, "pg_isready", "-U", "nod", "-d", "nod", check=False
            )
            br_ok = await asyncio.to_thread(
                self._docker,
                "exec",
                br_name,
                "node",
                "-e",
                'const s=require("node:net").connect("/data/control.sock");'
                's.on("connect",()=>{s.end();process.exit(0)});s.on("error",()=>process.exit(1))',
                check=False,
            )
            if pg_ok.returncode == 0 and br_ok.returncode == 0:
                break
            await asyncio.sleep(1.0)
        else:
            raise RuntimeError("Nod postgres or browser container failed readiness checks.")

        # 5. Nod server container
        key_env_name = PROVIDER_ENV_KEYS[provider][0]
        public_url = f"http://localhost:{host_port}"
        db_url = f"postgresql://nod:{pg_password}@{pg_name}:5432/nod"
        await asyncio.to_thread(
            self._docker,
            "run",
            "-d",
            "--name",
            sv_name,
            "--init",
            "--network",
            network,
            "--memory",
            "768m",
            "-p",
            f"127.0.0.1:{host_port}:4310",
            "-v",
            f"{ws_vol}:/var/lib/nod/workspaces",
            "-e",
            "NODE_ENV=production",
            "-e",
            "NOD_ENVIRONMENT=production",
            "-e",
            "NOD_HOST=0.0.0.0",
            "-e",
            "PORT=4310",
            "-e",
            "NOD_DATA_ROOT=/var/lib/nod",
            "-e",
            f"NOD_PUBLIC_URL={public_url}",
            "-e",
            f"NOD_AUTH_TOKEN={auth_token}",
            "-e",
            f"NOD_VAULT_KEY={vault_key}",
            "-e",
            f"DATABASE_URL={db_url}",
            "-e",
            f"DOCKER_HOST=tcp://{rt_name}:2375",
            "-e",
            f"WORKSPACE_CONTAINER={ws_name}",
            "-e",
            f"BROWSER_CONTAINER={br_name}",
            "-e",
            "NOD_ALLOW_PRIVATE_NETWORK=true",
            "-e",
            f"LLM_PROVIDER={provider}",
            "-e",
            f"LLM_MODEL={model_id}",
            "-e",
            f"{key_env_name}={api_key}",
            self.options.server_image,
        )

        client = NodHttpClient(public_url, auth_token)
        for _ in range(60):
            alive = await asyncio.to_thread(
                self._docker, "inspect", "-f", "{{.State.Running}}", sv_name, check=False
            )
            if alive.returncode != 0 or alive.stdout.strip() != "true":
                logs = await asyncio.to_thread(self._docker, "logs", "--tail", "80", sv_name, check=False)
                raise RuntimeError(
                    f"nod-server exited during startup: {(logs.stdout + logs.stderr)[-1200:]}"
                )
            try:
                status, body = await asyncio.to_thread(client.request, "GET", "/api/state", None, timeout_sec=5.0)
                if status == 200 and body.get("configuration", {}).get("llmReady"):
                    self._client = client
                    return client
            except Exception:
                pass
            await asyncio.sleep(1.0)

        logs = await asyncio.to_thread(self._docker, "logs", "--tail", "80", sv_name, check=False)
        raise RuntimeError(f"nod-server did not become llmReady in 60s: {(logs.stdout + logs.stderr)[-1200:]}")

    async def _read_env_file(self, environment: BaseEnvironment, path: str) -> str | None:
        res = await environment.exec(f"cat {path}")
        if res.return_code != 0:
            return None
        return res.stdout

    async def _write_workspace_file(self, ws_container: str, dest: str, content: str) -> None:
        parent = str(Path(dest).parent)
        await asyncio.to_thread(
            self._docker,
            "exec",
            "-u",
            "root",
            ws_container,
            "mkdir",
            "-p",
            parent,
        )
        await asyncio.to_thread(
            self._docker,
            "exec",
            "-i",
            "-u",
            "root",
            ws_container,
            "sh",
            "-c",
            f"cat > {dest} && chown -R node:node /workspace",
            input_text=content,
        )

    async def _seed_task_context(self, client: NodHttpClient, environment: BaseEnvironment) -> dict[str, Any]:
        status, state = await asyncio.to_thread(client.request, "GET", "/api/state")
        if status != 200:
            raise RuntimeError(f"GET /api/state failed ({status}): {state}")
        thread_id = state["threadId"]
        ws_container = f"nod-workspace-{self._stack_suffix}"

        # Optionally apply reasoning effort if requested
        if self.options.reasoning_effort:
            m_status, models_view = await asyncio.to_thread(client.request, "GET", "/api/models")
            sel = models_view.get("selection") if m_status == 200 else None
            if sel:
                await asyncio.to_thread(
                    client.request,
                    "PUT",
                    "/api/models/selection",
                    {
                        "connectionId": sel["connectionId"],
                        "modelId": sel["modelId"],
                        "effort": self.options.reasoning_effort,
                    },
                )

        # Copy workspace files (/workspace/{RULES.md,SITES.md,vault.json}) into both
        # /workspace/<name> and /workspace/<threadId>/<name> inside nod-workspace.
        workspace_blobs: dict[str, str] = {}
        for filename in ("RULES.md", "SITES.md", "vault.json"):
            text = await self._read_env_file(environment, f"/workspace/{filename}")
            if text is not None:
                workspace_blobs[filename] = text
                await self._write_workspace_file(ws_container, f"/workspace/{filename}", text)
                await self._write_workspace_file(ws_container, f"/workspace/{thread_id}/{filename}", text)

        await asyncio.to_thread(
            self._docker,
            "exec",
            "-u",
            "root",
            ws_container,
            "sh",
            "-c",
            f"mkdir -p /workspace/files /workspace/{thread_id}/files && chown -R node:node /workspace",
        )

        # Configure Nod preferences
        prefs_payload: dict[str, Any] = {
            "timeZone": self.options.time_zone,
            "quietHoursEnabled": False,
        }
        if self.options.seed_preferences_rules and "RULES.md" in workspace_blobs:
            prefs_payload["rules"] = workspace_blobs["RULES.md"]
        p_status, p_body = await asyncio.to_thread(client.request, "PATCH", "/api/preferences", prefs_payload)
        if p_status >= 400:
            raise RuntimeError(f"PATCH /api/preferences failed ({p_status}): {p_body}")

        # Seed Nod sealed Vault logins from /workspace/vault.json
        seeded_vault_sites: list[str] = []
        if "vault.json" in workspace_blobs:
            vault_data = json.loads(workspace_blobs["vault.json"])
            for site_key, cred in (vault_data.get("sites") or {}).items():
                v_status, v_body = await asyncio.to_thread(
                    client.request,
                    "POST",
                    "/api/vault",
                    {
                        "kind": "login",
                        "origin": cred["url"],
                        "label": site_key,
                        "username": cred["username"],
                        "password": cred["password"],
                    },
                )
                if v_status >= 400:
                    raise RuntimeError(f"POST /api/vault for {site_key} failed ({v_status}): {v_body}")
                seeded_vault_sites.append(site_key)

        # Connect Bayline HTTP MCP servers (baymail, baychat, baycal) via Nod's custom MCP API
        connected_mcp: list[str] = []
        for srv in self.mcp_servers:
            # Skip Harbor's Playwright MCP sidecar; Nod uses its own native nod-browser + Vault sign_in.
            if srv.name == "browser" or "browser:" in (srv.url or ""):
                continue
            if not srv.url:
                continue
            c_status, proposal = await asyncio.to_thread(
                client.request,
                "POST",
                "/api/apps/mcp",
                {"name": srv.name, "endpoint": srv.url, "auth": "bearer"},
            )
            if c_status >= 400 or "id" not in proposal:
                raise RuntimeError(f"POST /api/apps/mcp for {srv.name} failed ({c_status}): {proposal}")
            dummy_token = f"nod-bayline-mcp-{secrets.token_hex(12)}"
            done_status, done_body = await asyncio.to_thread(
                client.request,
                "POST",
                f"/api/apps/discovery/{proposal['id']}/complete",
                {"token": dummy_token, "accountName": "Kai Lindqvist"},
            )
            if done_status >= 400:
                raise RuntimeError(
                    f"Completing MCP connection for {srv.name} failed ({done_status}): {done_body}"
                )
            connected_mcp.append(srv.name)

        return {
            "thread_id": thread_id,
            "seeded_vault_sites": seeded_vault_sites,
            "connected_mcp": connected_mcp,
            "workspace_files": sorted(workspace_blobs.keys()),
        }

    async def _collect_postgres_telemetry(self) -> dict[str, Any]:
        if not self._stack_suffix:
            return {}
        pg_name = f"nod-postgres-{self._stack_suffix}"
        query = (
            "SELECT json_build_object("
            "'events', COALESCE((SELECT json_agg(row_to_json(e)) FROM ("
            "  SELECT turn_id, type, summary, detail, site, command, created_at FROM turn_events ORDER BY created_at, id"
            ") e), '[]'::json),"
            "'turns', COALESCE((SELECT json_agg(row_to_json(t)) FROM ("
            "  SELECT id, source, status, waiting_reason, error, started_at, finished_at FROM turns ORDER BY created_at"
            ") t), '[]'::json),"
            "'usage', COALESCE((SELECT row_to_json(u) FROM ("
            "  SELECT COALESCE(sum((details->>'inputTokens')::bigint),0)::bigint AS input_tokens,"
            "         COALESCE(sum((details->>'cacheReadTokens')::bigint),0)::bigint AS cache_read_tokens,"
            "         COALESCE(sum((details->>'cacheWriteTokens')::bigint),0)::bigint AS cache_write_tokens,"
            "         COALESCE(sum((details->>'outputTokens')::bigint),0)::bigint AS output_tokens,"
            "         COALESCE(sum(cost_usd),0)::double precision AS cost_usd,"
            "         count(*)::int AS model_calls"
            "  FROM model_usage"
            ") u), '{}'::json)"
            ");"
        )
        proc = await asyncio.to_thread(
            self._docker, "exec", pg_name, "psql", "-U", "nod", "-d", "nod", "-Atc", query, check=False
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return {"psql_error": proc.stderr.strip()[-400:]}
        try:
            return json.loads(proc.stdout.strip().splitlines()[-1])
        except json.JSONDecodeError:
            return {"raw": proc.stdout.strip()[-1000:]}

    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        started_at = time.monotonic()
        interactions: list[dict[str, Any]] = []
        setup_meta: dict[str, Any] = {}
        final_state: dict[str, Any] = {}
        telemetry: dict[str, Any] = {}

        try:
            client = await self._start_stack(environment)
            setup_meta = await self._seed_task_context(client, environment)

            post_status, post_body = await asyncio.to_thread(
                client.request,
                "POST",
                "/api/messages",
                {"text": instruction, "attachmentIds": []},
            )
            if post_status >= 400:
                raise RuntimeError(f"POST /api/messages failed ({post_status}): {post_body}")

            deadline = time.monotonic() + self.options.turn_timeout_sec
            approved_ids: set[str] = set()
            redirected_turn_ids: set[str] = set()

            while time.monotonic() < deadline:
                await asyncio.sleep(self.options.poll_interval_sec)
                s_code, state = await asyncio.to_thread(client.request, "GET", "/api/state")
                if s_code != 200:
                    continue
                final_state = state
                turns = state.get("turns") or []
                if not turns:
                    continue

                if any(t.get("status") in ("queued", "running") for t in turns):
                    continue

                # Check for pending Nod UI tool-execution approvals
                messages = state.get("messages") or []
                pending_approval_msg = next(
                    (
                        m
                        for m in reversed(messages)
                        if isinstance(m.get("approval"), dict)
                        and m["approval"].get("state") == "pending"
                        and m["approval"].get("id") not in approved_ids
                    ),
                    None,
                )
                if pending_approval_msg and self.options.auto_approve_confirmations:
                    approval = pending_approval_msg["approval"]
                    approved_ids.add(approval["id"])
                    interactions.append(
                        {
                            "kind": "approval",
                            "approval_id": approval["id"],
                            "title": approval.get("title"),
                            "reply": "Yes",
                        }
                    )
                    await asyncio.to_thread(
                        client.request,
                        "POST",
                        "/api/messages",
                        {"text": "Yes", "replyToMessageId": pending_approval_msg["id"]},
                    )
                    continue

                waiting_turn = next((t for t in turns if t.get("status") == "waiting"), None)
                if (
                    waiting_turn
                    and waiting_turn.get("waitingReason") == "question"
                    and self.options.redirect_console_questions
                    and waiting_turn["id"] not in redirected_turn_ids
                ):
                    redirected_turn_ids.add(waiting_turn["id"])
                    last_assistant = next(
                        (m for m in reversed(messages) if m.get("role") == "assistant"),
                        None,
                    )
                    interactions.append(
                        {
                            "kind": "console_redirect",
                            "turn_id": waiting_turn["id"],
                            "assistant_text": (last_assistant or {}).get("text", "")[:300],
                        }
                    )
                    payload: dict[str, Any] = {"text": CONSOLE_REDIRECT_MESSAGE, "attachmentIds": []}
                    if last_assistant and last_assistant.get("answerChoicesPending"):
                        await asyncio.to_thread(
                            client.request,
                            "POST",
                            f"/api/messages/{last_assistant['id']}/dismiss",
                            {},
                        )
                    await asyncio.to_thread(client.request, "POST", "/api/messages", payload)
                    continue

                # All turns have settled and no actionable wait remains.
                break
            else:
                await asyncio.to_thread(client.request, "POST", "/api/thread/stop", {})

            telemetry = await self._collect_postgres_telemetry()
        finally:
            elapsed = round(time.monotonic() - started_at, 2)
            usage = telemetry.get("usage") if isinstance(telemetry, dict) else None
            if isinstance(usage, dict) and usage:
                cache_tokens = int(usage.get("cache_read_tokens", 0)) + int(
                    usage.get("cache_write_tokens", 0)
                )
                context.n_input_tokens = int(usage.get("input_tokens", 0)) + cache_tokens
                context.n_cache_tokens = cache_tokens
                context.n_output_tokens = int(usage.get("output_tokens", 0))
                if usage.get("cost_usd") is not None:
                    context.cost_usd = float(usage["cost_usd"])

            trace_payload = {
                "elapsed_sec": elapsed,
                "setup": setup_meta,
                "interactions": interactions,
                "messages": [
                    {
                        "id": m.get("id"),
                        "role": m.get("role"),
                        "text": m.get("text"),
                        "approval": m.get("approval"),
                    }
                    for m in (final_state.get("messages") or [])
                ],
                "telemetry": telemetry,
            }
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            (self.logs_dir / "nod_trace.json").write_text(
                json.dumps(trace_payload, indent=2, default=str),
                encoding="utf-8",
            )
            context.metadata = {
                "elapsed_sec": elapsed,
                "seeded_vault_sites": setup_meta.get("seeded_vault_sites", []),
                "connected_mcp": setup_meta.get("connected_mcp", []),
                "interactions": interactions,
                "turns": telemetry.get("turns", []) if isinstance(telemetry, dict) else [],
            }
            await asyncio.to_thread(self._cleanup_stack)

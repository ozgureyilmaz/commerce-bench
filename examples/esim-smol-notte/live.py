"""Run one local Harbor job with a smol VM and an in-process host verifier."""

import hashlib
import json
import os
import secrets
import shutil
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path

import httpx
from anyio.from_thread import start_blocking_portal
from dotenv import dotenv_values
from starlette.responses import Response, StreamingResponse
from harbor.cli.main import app
from harbor.models.verifier.result import VerifierResult
from harbor.verifier.base import BaseVerifier

from bridge import bridge
from hosted import ROOT, Gateway, render, origin_url
from experiments.esim.meta_config import BASE, load_settings


class HostVerifier(BaseVerifier):
    # Harbor loads this class via --verifier in the CLI process, outside the VM.
    finish = None

    async def verify(self):
        if HostVerifier.finish is None:
            raise RuntimeError("No active eSIM trial")
        result = HostVerifier.finish(self.trial_paths.verifier_dir)
        return VerifierResult(rewards=result.flat())


RELAY_ENV = "ESIM_MUSE_TOKEN"
RELAY_PATH = "/muse/v1"
MAX_BYTES = 4 * 1024 * 1024


class MuseRelay:
    """The VM may call one model for this trial. Only the host authenticates to Meta."""

    def __init__(self, settings, token):
        if settings.base_url != BASE:
            raise ValueError("Expected the official Meta API endpoint")
        self.settings = settings
        self.token = token
        self.remaining = 64
        self.responses = 0
        self.models = set()
        self.completed = 0

    def require_verified_model(self):
        if not self.responses or self.completed != self.responses or self.models != {self.settings.model}:
            raise RuntimeError("Missing, incomplete or mismatched Meta model response")

    async def respond(self, request):
        auth = request.headers.get("authorization", "").encode()
        if not secrets.compare_digest(auth, f"Bearer {self.token}".encode()):
            return Response(status_code=404)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_BYTES:
                return Response(status_code=413)
            body.extend(chunk)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            return Response(status_code=400)
        if (not isinstance(data, dict) or data.get("model") != self.settings.model
                or data.get("stream") is not True):
            return Response(status_code=400)
        if not self.remaining:
            return Response(status_code=429)
        self.remaining -= 1
        data["reasoning"] = {"effort": self.settings.effort}
        data["store"] = False
        # Never forward client headers, URLs, or upstream error bodies.
        client = httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=180)
        try:
            req = client.build_request("POST", BASE + "/responses", json=data,
                                       headers={"Authorization": f"Bearer {self.settings.api_key}"})
            result = await client.send(req, stream=True)
        except (httpx.HTTPError, ValueError, RecursionError):
            await client.aclose()
            return Response(status_code=502)
        if result.status_code != 200 or not result.headers.get("content-type", "").startswith("text/event-stream"):
            print(f"Muse stream failed with HTTP {result.status_code}", flush=True)
            await result.aclose()
            await client.aclose()
            return Response(status_code=502)
        self.responses += 1

        async def events():
            completed = False
            try:
                async for line in result.aiter_lines():
                    if line.startswith("data:"):
                        try:
                            message = json.loads(line[5:])
                        except ValueError:
                            pass
                        else:
                            if isinstance(message, dict):
                                info = message.get("response")
                                model = info.get("model") if isinstance(info, dict) else None
                                if model is not None:
                                    if model != self.settings.model:
                                        return
                                    self.models.add(model)
                                if message.get("type") == "response.completed":
                                    if model != self.settings.model or completed:
                                        return
                                    completed = True
                    yield (line + "\n").encode()
                if completed:
                    self.completed += 1
            finally:
                await result.aclose()
                await client.aclose()

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@contextmanager
def trial_env(path, cloud, browser_token, relay_token):
    values = dotenv_values(path, interpolate=False)
    required = ["NOTTE_API_KEY", "TRACEROOT_API_KEY"]
    if cloud:
        required.append("SMOL_CLOUD_TOKEN")
    env = {k: os.environ.get(k) or values.get(k) for k in required}
    if missing := [k for k in required if not env[k]]:
        raise SystemExit("Missing " + ", ".join(missing))
    # Explicitly blank fallback keys, including Harbor's .env.local login selectors.
    env.update(ESIM_BROWSER_TOKEN=browser_token, ESIM_MUSE_TOKEN=relay_token,
               TRACEROOT_HOST_URL="https://app.traceroot.ai",
               LITELLM_MODE="PRODUCTION", LITELLM_LOCAL_MODEL_COST_MAP="True",
               PYTHON_DOTENV_DISABLED="1",
               OPENAI_API_KEY="", OPENAI_BASE_URL="", CODEX_API_KEY="", MODEL_API_KEY="",
               CODEX_AUTH_JSON_PATH="", CODEX_FORCE_AUTH_JSON="false")
    previous = {k: os.environ.get(k) for k in env}
    try:
        os.environ.update(env)
        yield
    finally:
        for k, v in previous.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def harbor_args(task_dir, settings, origin, cloud, job):
    base = origin_url(origin) + RELAY_PATH
    config = {
        "model_provider": "meta",
        "model_providers": {"meta": {
            "name": "Meta", "base_url": base, "env_key": RELAY_ENV, "wire_api": "responses",
            "requires_openai_auth": False, "request_max_retries": 0, "stream_max_retries": 0,
        }},
        "web_search": "disabled",
    }
    args = ["run", "-p", str(task_dir), "-e", "smol", "--ek", "auto_checkpoint=false",
            "-a", "codex", "-m", f"meta/{settings.model}", "--api-key-name", RELAY_ENV,
            "--base-url", base, "--ak", "config=" + json.dumps(config), "--effort", settings.effort,
            "--plugin", "traceroot", "--verifier", "live:HostVerifier",
            "--job-name", job, "-k", "1", "-n", "1", "--max-retries", "0", "--delete", "-y"]
    return args + (["--ek", "target=cloud"] if cloud else [])


def run(args):
    if args.provider != "meta":
        raise SystemExit("Use --provider meta")
    settings = load_settings()
    token = secrets.token_urlsafe(32)
    relay = MuseRelay(settings, secrets.token_urlsafe(32))
    with trial_env(ROOT / ".env", args.cloud, token, relay.token):
        run_trial(args, token, relay)


def run_trial(args, token, relay):
    if not shutil.which("playwright-mcp"):
        raise SystemExit("Install @playwright/mcp@0.0.87 on PATH before starting a session")
    from notte_sdk import NotteClient

    job = f"esim-{secrets.token_hex(6)}"
    with tempfile.TemporaryDirectory() as folder, ExitStack() as resources:
        root = Path(folder)
        gateway = Gateway(args.task, root / "world.db", args.origin)
        gateway.app.add_route(RELAY_PATH + "/responses", relay.respond, methods=["POST"])
        task_dir = root / args.task
        render(gateway.scenario, gateway.origin, task_dir)
        client = resources.enter_context(NotteClient(api_key=os.environ["NOTTE_API_KEY"], server_url="https://api.notte.cc"))
        session = client.sessions.start(idle_timeout_minutes=15, max_duration_minutes=15, proxies=False, solve_captchas=False,
                                        record_session=False, log_session=False)
        resources.callback(client.sessions.stop, session_id=session.session_id, wait=True)
        info = client.sessions.debug_info(session_id=session.session_id)
        viewer = root / "viewer.txt"
        viewer.touch(mode=0o600)
        viewer.write_text(str(info.debug_url))
        print(f"{job} · private viewer link available during the trial in {viewer}", flush=True)
        portal = resources.enter_context(start_blocking_portal())
        browser_dir = root / "browser"
        browser_dir.mkdir()
        resources.enter_context(portal.wrap_async_context_manager(
            bridge(gateway, token, str(info.ws.cdp), args.port, browser_dir)
        ))

        def finish(out):
            resources.close()  # drain ingress and stop Notte before reading SQLite
            relay.require_verified_model()
            result = gateway.finish(out)
            links = {"esim.run_id": job, "provider": "meta", "model": relay.settings.model,
                     "meta.streams_started": relay.responses, "meta.returned_models": sorted(relay.models), "notte.session_sha256": hashlib.sha256(
                str(session.session_id).encode()).hexdigest()}
            (out / "links.json").write_text(json.dumps(links))
            return result

        HostVerifier.finish = finish
        try:
            app(args=harbor_args(task_dir, relay.settings, gateway.origin, args.cloud, job),
                prog_name="harbor", standalone_mode=False)
        finally:
            HostVerifier.finish = None
        if not relay.responses:
            raise SystemExit(f"{job}: no Meta Responses stream received")
        job_dir = Path("jobs") / job
        if not list(job_dir.glob("*/verifier/grade.json")):
            raise SystemExit(f"{job_dir}: no host grade, check trial errors")
        trajectory = next(job_dir.glob("*/agent/trajectory.json"), None)
        if not trajectory:
            raise SystemExit(f"{job_dir}: no ATIF trajectory, check trial errors")
        calls = [tool.get("function_name", "") for step in json.loads(trajectory.read_text())["steps"]
                 for tool in step.get("tool_calls") or []]
        if not any("browser_" in name for name in calls):
            raise SystemExit(f"{job_dir}: no browser tools in ATIF, do not count as a browser demo")
        print(f"Local evidence saved in {job_dir}. Verify TraceRoot import and browser actions separately.")

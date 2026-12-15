"""Offline Harbor 0.28 adapter and in-process Meta gateway, with fake credentials."""

import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

import httpx
from starlette.applications import Starlette
from starlette.testclient import TestClient

if not find_spec("harbor"):
    raise unittest.SkipTest("Run with the example's .venv-harbor")

from harbor.agents.installed.codex import Codex
from harbor.cli.utils import parse_kwargs

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "examples/esim-smol-notte"), str(ROOT)]
from experiments.esim.meta_config import BASE, Settings, load_settings
from live import MAX_BYTES, RELAY_ENV, RELAY_PATH, MuseRelay, harbor_args, trial_env
from readback import save_readback
del sys.path[:2]

ORIGIN = "https://example.invalid"
SETTINGS = Settings(model="muse-spark-1.3", base_url=BASE, effort="low", api_key="dummy-host-only")
TOKEN = "dummy-vm-token"


class MuseHost(unittest.TestCase):
    def test_readback_keeps_remote_identifiers_off_stdout(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(StringIO()) as output:
            path = Path(tmp) / "readback.json"
            path.write_text("old contents")
            path.chmod(0o644)
            result = {"trace_id": "private-trace", "run_id": "private-run", "status": "completed"}
            save_readback(path.parent, result)
            self.assertEqual(json.loads(output.getvalue()), {"status": "completed"})
            self.assertEqual(result, json.loads(path.read_text()))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_codex_effective_config(self):
        fallback = {"CODEX_AUTH_JSON_PATH": "never-read", "CODEX_FORCE_AUTH_JSON": "true",
                    "OPENAI_API_KEY": "unrelated", "MODEL_API_KEY": SETTINGS.api_key,
                    "TRACEROOT_HOST_URL": "https://unrelated.invalid"}
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, fallback, clear=True):
            path = Path(folder) / "settings"
            path.write_text("NOTTE_API_KEY=notte\nTRACEROOT_API_KEY=traceroot\n")
            settings = load_settings(path)
            with trial_env(path, False, "dummy-browser", TOKEN):
                argv = harbor_args(folder, settings, ORIGIN, False, "test")
                for secret in [settings.api_key, TOKEN, "dummy-browser", "unrelated", "never-read"]:
                    self.assertNotIn(secret, str(argv))
                self.assertEqual(os.environ["NOTTE_API_KEY"], "notte")
                self.assertEqual(os.environ["TRACEROOT_API_KEY"], "traceroot")
                self.assertEqual(os.environ["TRACEROOT_HOST_URL"], "https://app.traceroot.ai")
                self.assertFalse(os.environ["MODEL_API_KEY"])

                def opt(name):
                    return argv[argv.index(name) + 1]

                codex = Codex(logs_dir=Path(folder), model_name=opt("-m"), base_url=opt("--base-url"),
                              model_api_key_name=opt("--api-key-name"), reasoning_effort=opt("--effort"),
                              **parse_kwargs([opt("--ak")]))
                self.assertIsNone(codex._resolve_auth_json_path())
                self.assertEqual(codex.model_connection.provider, "meta")
                self.assertEqual(codex._resolved_model_name(), settings.model)
                env = codex.model_connection.env
                self.assertEqual(env[RELAY_ENV], TOKEN)
                self.assertNotIn("OPENAI_API_KEY", env)
                self.assertNotIn(settings.api_key, str(env))
                config = codex._build_effective_config(codex._resolved_base_url())
                self.assertEqual(config["model_provider"], "meta")
                entry = config["model_providers"]["meta"]
                self.assertEqual(entry["base_url"], ORIGIN + RELAY_PATH)
                self.assertEqual(entry["wire_api"], "responses")
                self.assertFalse(entry["requires_openai_auth"])
                self.assertEqual(entry["env_key"], RELAY_ENV)
            self.assertEqual(dict(os.environ), fallback)

    def test_relay(self):
        with self.assertRaises(ValueError):
            MuseRelay(replace(SETTINGS, base_url="https://api.meta.ai.evil.invalid"), TOKEN)
        app = Starlette()
        relay = MuseRelay(SETTINGS, TOKEN)
        path = RELAY_PATH + "/responses"
        app.add_route(path, relay.respond, methods=["POST"])
        payload = {"model": SETTINGS.model, "stream": True, "input": "hello"}
        headers = {"Authorization": "Bearer " + TOKEN, "X-Test": "untrusted"}
        calls = []

        def meta(req):
            calls.append(req)
            self.assertEqual(str(req.url), "https://api.meta.ai/v1/responses")
            self.assertEqual(req.headers["authorization"], "Bearer " + SETTINGS.api_key)
            self.assertNotIn("x-test", req.headers)
            self.assertEqual(json.loads(req.content)["reasoning"], {"effort": "low"})
            if len(calls) == 2:
                return httpx.Response(307, headers={"Location": "https://bad.invalid"}, text=SETTINGS.api_key)
            model = {1: SETTINGS.model, 3: "unexpected"}.get(len(calls))
            event = {"type": "response.completed", "response": {"model": model}}
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                  content=("data: " + json.dumps(event) + "\n\n").encode())

        client = httpx.AsyncClient

        def mock_client(**kwargs):
            self.assertFalse(kwargs["trust_env"])
            self.assertFalse(kwargs["follow_redirects"])
            return client(transport=httpx.MockTransport(meta), **kwargs)

        with TestClient(app, base_url=ORIGIN) as browser, patch("live.httpx.AsyncClient", mock_client):
            self.assertEqual(browser.post(path, json=payload).status_code, 404)
            self.assertEqual(browser.post(path, headers=headers, content=b"x" * (MAX_BYTES + 1)).status_code, 413)
            self.assertEqual(browser.post(path, headers=headers, json=dict(payload, model="gpt")).status_code, 400)
            self.assertFalse(calls)
            self.assertIn(SETTINGS.model, browser.post(path, headers=headers, json=payload).text)
            relay.require_verified_model()
            bad = browser.post(path, headers=headers, json=payload)
            self.assertEqual(bad.status_code, 502)
            self.assertNotIn(SETTINGS.api_key, bad.text)
            for _ in range(2):
                self.assertEqual(browser.post(path, headers=headers, json=payload).text, "")
                with self.assertRaises(RuntimeError):
                    relay.require_verified_model()
            relay.remaining = 0
            self.assertEqual(browser.post(path, headers=headers, json=payload).status_code, 429)
            self.assertEqual(len(calls), 4)

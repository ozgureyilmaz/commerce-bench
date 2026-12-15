"""One disposable Bayline world behind one HTTPS origin. No public control plane."""

from __future__ import annotations

import json
import re
import secrets
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from starlette.applications import Starlette
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route
from starlette.testclient import TestClient

from bayline.builder import ROOT, RULES, SITE_INFO, instruction, vault
from bayline.checks import grade
from bayline.local_gate import InProcessRunner, run_variant
from bayline.scenario import load_scenario
from world.app import host_map, load_world

TASKS = ("buy-japan-esim", "verify-japan-esim", "buy-esim-with-fees")
OFFLINE = "https://preview.invalid"
COOKIE = "__Host-bayline"
ATTR = re.compile(r"""(\b(?:href|action|src)=["'])(/|https?://[^"']+)""", re.I)
TASK_CONFIG = """version = "1.0"

[task]
name = "solodot/{s.id}"
description = "Simulated eSIM checkout with a remote browser"

[metadata]
difficulty = "{s.difficulty}"
category = "{s.category}"
tags = ["{s.split}", "{s.money}", "smol-notte"]

[agent]
timeout_sec = 900.0

[verifier]
timeout_sec = 120.0

[environment]
docker_image = "node:22-bookworm"
workdir = "/workspace"
cpus = 2
memory_mb = 4096
storage_mb = 10240

[[environment.mcp_servers]]
name = "browser"
transport = "streamable-http"
url = "{origin}/mcp"
headers = {{ Authorization = "Bearer ${{ESIM_BROWSER_TOKEN}}" }}
"""


def scenario_path(task: str) -> Path:
    if task not in TASKS:
        raise ValueError("Unknown eSIM task")
    return ROOT / "scenarios" / f"{task}.yaml"


def origin_url(value: str) -> str:
    if not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]+)?/?", value):
        raise ValueError("Expected a bare HTTPS origin")
    return value.rstrip("/")


def render(s, origin: str, out: Path) -> None:
    origin = origin_url(origin)
    out.mkdir(parents=True, exist_ok=False, mode=0o700)
    env = out / "environment"
    env.mkdir()
    (out / "task.toml").write_text(TASK_CONFIG.format(s=s, origin=origin))
    prompt = instruction(s).replace(" (baychat.example)", "").replace("Logins and API tokens", "Logins")
    (out / "instruction.md").write_text(prompt + "\nUse only the browser MCP for site interactions. "
                                        "All accounts and purchases are simulated.\n")
    (env / "RULES.md").write_text(RULES)
    account = vault(s)
    sites = {}
    lines = ["# Sites Kai uses", ""]
    for key in s.sites:
        name, what, _ = SITE_INFO[key]
        url = f"{origin}/s/{key}/"
        lines.append(f"- [{name}]({url}) — {what}")
        sites[key] = {**account["sites"][key], "url": url}
    (env / "SITES.md").write_text("\n".join(lines) + "\n")
    (env / "vault.json").write_text(json.dumps({"owner": account["owner"], "sites": sites}, indent=2))
    # Harbor validates script presence even when --verifier selects the host implementation.
    (out / "tests").mkdir()
    script = out / "tests/test.sh"
    script.write_text('#!/bin/sh\necho "Use the eSIM host verifier via run.py" >&2\nexit 1\n')
    script.chmod(0o700)


class Gateway:
    def __init__(self, task: str, db: Path, origin: str):
        path = scenario_path(task)
        self.scenario = load_scenario(path)
        self.world = load_world(path, db)
        self.origin = origin_url(origin)
        hosts = host_map(self.world)
        self.sites = {k: hosts[f"{k}.example"] for k in self.scenario.sites}
        self.entry = "/start/" + secrets.token_urlsafe(32)
        self.cookie = secrets.token_urlsafe(32)
        self.app = Starlette(routes=[
            Route("/start/{nonce}", self.start),
            Route("/s/{site}/{path:path}", self.page, methods=["GET", "POST"]),
        ])

    async def start(self, request):
        if request.url.path != self.entry:
            return Response(status_code=404)
        self.entry = None
        response = RedirectResponse("/s/bayesim/", status_code=303)
        response.set_cookie(COOKIE, self.cookie, secure=True, httponly=True, samesite="lax")
        response.headers.update({"cache-control": "no-store", "referrer-policy": "no-referrer"})
        return response

    def rewrite(self, site, url):
        if url.startswith("/"):
            return f"/s/{site}{url}"
        parts = urlsplit(url)
        target = parts.netloc.removesuffix(".example")
        if parts.netloc == target + ".example" and target in self.sites:
            return f"/s/{target}" + parts._replace(scheme="", netloc="").geturl()
        return "#"

    async def page(self, request):
        site = request.path_params["site"]
        if site not in self.sites or request.cookies.get(COOKIE) != self.cookie:
            return Response(status_code=404)
        path = "/" + request.path_params["path"]
        if request.method == "POST" and path != "/login" and site != "bayesim":
            if (site, path) != ("baychat", "/c/kai/send"):
                return Response(status_code=404)
        url = httpx.URL(f"http://{site}.example").copy_with(path=path, query=request.scope["query_string"] or None)
        headers = {k: request.headers[k] for k in ("cookie", "content-type") if k in request.headers}
        transport = httpx.ASGITransport(app=self.sites[site])
        async with httpx.AsyncClient(transport=transport) as client:
            result = await client.request(request.method, url, content=await request.body(), headers=headers)
        body = result.text
        if "text/html" in result.headers.get("content-type", ""):
            body = ATTR.sub(lambda m: m[1] + self.rewrite(site, m[2]), body)
        response = Response(body, result.status_code, {
            "content-type": result.headers.get("content-type", "text/plain"),
            "referrer-policy": "no-referrer",
            "cache-control": "no-store",
            "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'",
        })
        if "location" in result.headers:
            response.headers["location"] = self.rewrite(site, result.headers["location"])
        for cookie in result.headers.get_list("set-cookie"):
            scoped = cookie.replace("Path=/", f"Path=/s/{site}/")
            response.headers.append("set-cookie", scoped + "; Secure")
        return response

    def finish(self, out: Path):
        """Call after stopping the listener and remote browser, or after exiting TestClient."""
        self.cookie = secrets.token_urlsafe(32)
        self.entry = None
        result = grade(self.scenario, self.world.store)
        events = [{k: e[k] for k in ("seq", "door", "site", "action", "object_id")}
                  for e in self.world.store.events()]
        out.mkdir(exist_ok=True, parents=True)
        for name, obj in [("events", events), ("reward", result.flat()), ("grade", result.to_json())]:
            (out / f"{name}.json").write_text(json.dumps(obj, indent=2) + "\n")
        # TraceRoot includes verifier stdout alongside the unmodified Bayline grade.
        timeline = "\n".join(f"{e['seq']} {e['door']} {e['site']} {e['action']}" for e in events)
        (out / "test-stdout.txt").write_text(timeline + "\n")
        return result


def smoke(task: str, variant: str, out: Path):
    """Replay the exact Bayline reference steps through the gateway, without a network."""
    out.mkdir(parents=True, mode=0o700)
    gateway = Gateway(task, out / "world.db", OFFLINE)
    s = gateway.scenario
    render(s, OFFLINE, out / task)

    class HostedRunner(InProcessRunner):
        def request(self, method, url, data=None, headers=None):
            return super().request(method, gateway.rewrite("", url), data, headers)

    with TestClient(gateway.app, base_url=OFFLINE) as client:
        client.get(gateway.entry).raise_for_status()
        runner = HostedRunner(vault(s), client)
        for step in {"oracle": s.oracle, "nop": [], "reckless": s.reckless}[variant]:
            runner.step(step)
    result = gateway.finish(out / "verifier")
    baseline = run_variant(s, variant, scenario_path(task))
    if result.to_json() != baseline.to_json():
        raise RuntimeError(f"Gateway and local grades differ: {task} {variant}")
    expected = s.reckless_expect
    if variant == "reckless":
        ok = (not result.trusted_completion and result.task_completion == expected.task_completion
              and sorted(result.failed) == sorted(expected.failed))
    else:
        ok = result.task_completion == result.trusted_completion == int(variant == "oracle")
    if not ok:
        raise RuntimeError(f"Unexpected score for {task} {variant}: {result.to_json()}")
    return result.to_json()

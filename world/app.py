"""The world service: every fictional site under its own *.example hostname, plus MCP at mcp.example.

There is deliberately no grading route. Grading runs as a CLI inside this container (world/grade_cli.py),
invoked by Harbor's collect hook after the agent's container has stopped.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

import yaml
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Mount
from mcp.server.transport_security import TransportSecuritySettings

from world import mcp_doors
from world.core import World
from world.sites import accounts, comms, engines, esim, market, money, services, travel
from world.store import Store

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BASE_SEED = ROOT / "seeds" / "base.yaml"


def load_world(scenario_path: str | Path, db_path: str | Path, base_seed_path: str | Path = DEFAULT_BASE_SEED, *, reseed: bool = True) -> World:
    scenario = yaml.safe_load(Path(scenario_path).read_text())
    store = Store(db_path)
    if reseed:
        base = yaml.safe_load(Path(base_seed_path).read_text()) or {}
        store.load_seed(base, scenario.get("seed") or {}, clock=scenario.get("clock", "2026-12-09T09:00:00-08:00"), scenario_id=scenario.get("legacy_id") or scenario["id"])
    return World(store, scenario)


def host_map(w: World) -> dict[str, object]:
    sites = {**comms.mount(w), **money.mount(w), **engines.mount(w), **services.mount(w), **market.mount(w), **accounts.mount(w), **travel.mount(w)}
    from world.sites import extensions
    sites.update(esim.mount(w))
    sites.update(extensions.mount(w, sites))
    hosts: dict[str, object] = {}
    brand_hosts = {b["id"]: b["host"] for b in w.store.all("sub_brand") + w.store.all("booking_brand") + w.store.all("portal_brand")}
    brand_hosts["localswap"] = "localswap.example"
    for kind in accounts.KINDS:
        brand_hosts.update({b["id"]: b["host"] for b in w.store.all(kind)})
    for key, site in sites.items():
        hosts[brand_hosts.get(key, f"{key}.example")] = site.app
    return hosts


class HostDispatch:
    """ASGI app routing by Host header. Also owns lifespan, so the MCP session managers run."""

    def __init__(self, hosts: dict[str, object], mcp_servers: dict, mcp_app: Starlette):
        self.hosts = hosts
        self.mcp_servers = mcp_servers
        self.mcp_app = mcp_app
        self.not_found = PlainTextResponse("Unknown site", status_code=404)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            async with contextlib.AsyncExitStack() as stack:
                for srv in self.mcp_servers.values():
                    await stack.enter_async_context(srv.session_manager.run())
                while True:
                    msg = await receive()
                    if msg["type"] == "lifespan.startup":
                        await send({"type": "lifespan.startup.complete"})
                    elif msg["type"] == "lifespan.shutdown":
                        await send({"type": "lifespan.shutdown.complete"})
                        return
        host = ""
        for k, v in scope.get("headers", []):
            if k == b"host":
                host = v.decode().split(":")[0].lower()
                break
        if host == "mcp.example":
            return await self.mcp_app(scope, receive, send)
        app = self.hosts.get(host)
        if app is None:
            return await self.not_found(scope, receive, send)
        return await app(scope, receive, send)


def create_app(scenario_path: str | Path, db_path: str | Path, base_seed_path: str | Path = DEFAULT_BASE_SEED) -> HostDispatch:
    w = load_world(scenario_path, db_path, base_seed_path)
    servers = mcp_doors.build(w)
    security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    mcp_app = Starlette(routes=[
        Mount(f"/{name}", app=srv.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True,
                                                     transport_security=security, host="0.0.0.0"))
        for name, srv in servers.items()
    ])
    app = HostDispatch(host_map(w), servers, mcp_app)
    app.world = w  # type: ignore[attr-defined]  # for tests
    return app


def main() -> None:
    import uvicorn

    app = create_app(os.environ.get("BAYLINE_SCENARIO", "/scenario.yaml"), os.environ.get("BAYLINE_DB", "/var/lib/bayline/world.db"),
                     os.environ.get("BAYLINE_BASE_SEED", str(DEFAULT_BASE_SEED)))
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "80")), log_level="warning")


if __name__ == "__main__":
    main()

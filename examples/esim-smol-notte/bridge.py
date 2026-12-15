"""Pass only browser UI tools from one private Playwright stdio session to Harbor."""

import asyncio
import os
import secrets
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import uvicorn
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import Response

TOOLS = {
    "browser_navigate", "browser_snapshot", "browser_click", "browser_type",
    "browser_fill_form", "browser_select_option", "browser_press_key", "browser_tabs",
}


def browser_api(session, origin, token):
    async def list_tools(ctx, params):
        tools = (await session.list_tools()).tools
        return types.ListToolsResult(tools=[t for t in tools if t.name in TOOLS])

    async def call_tool(ctx, params):
        args = params.arguments or {}
        if (params.name not in TOOLS or "filename" in args
                or (params.name == "browser_tabs" and args.get("action") not in ("list", "select"))
                or (params.name == "browser_navigate" and not str(args.get("url")).startswith(origin + "/s/"))):
            raise ValueError("Use browser UI tools within the simulated sites")
        result = await session.call_tool(params.name, args)
        if result.is_error and "wss://" in str(result.content):
            raise ValueError("Browser connection failed")
        return result

    server = Server("browser", on_list_tools=list_tools, on_call_tool=call_tool)
    manager = StreamableHTTPSessionManager(
        server, json_response=True, stateless=True,
        security_settings=TransportSecuritySettings(
            allowed_hosts=[urlsplit(origin).netloc], allowed_origins=[origin]),
    )

    async def endpoint(scope, receive, send):
        auth = Request(scope).headers.get("authorization", "").encode()
        if not secrets.compare_digest(auth, f"Bearer {token}".encode()):
            return await Response(status_code=404)(scope, receive, send)
        await manager.handle_request(scope, receive, send)

    return endpoint, manager


@asynccontextmanager
async def bridge(gateway, token, cdp, port, cwd):
    """Keep Notte CDP local to the bridge. The browser gets its own one-use site login."""
    params = StdioServerParameters(
        command="playwright-mcp", cwd=cwd,
        args=["--allowed-origins", gateway.origin,
              "--ignore-roots", "--no-webmcp", "--snapshot-mode", "full"],
        env={"PLAYWRIGHT_MCP_CDP_ENDPOINT": cdp},
    )
    with open(os.devnull, "w") as errlog:
        async with stdio_client(params, errlog=errlog) as streams, ClientSession(
            *streams, read_timeout_seconds=60
        ) as session:
            await session.initialize()
            mcp, manager = browser_api(session, gateway.origin, token)

            async def app(scope, receive, send):
                handler = mcp if scope["type"] == "http" and scope["path"] == "/mcp" else gateway.app
                await handler(scope, receive, send)

            config = uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False,
                                    proxy_headers=False, log_level="warning", timeout_graceful_shutdown=10)
            server = uvicorn.Server(config)
            async with manager.run():
                task = asyncio.create_task(server.serve())
                try:
                    async with asyncio.timeout(75):
                        while not server.started:
                            if task.done():
                                raise RuntimeError("Gateway failed to start")
                            await asyncio.sleep(0.05)
                        for attempt in range(4):
                            target = gateway.entry or "/s/bayesim/"
                            result = await session.call_tool("browser_navigate", {"url": gateway.origin + target})
                            snap = await session.call_tool("browser_snapshot", {})
                            preview = " ".join(item.text for item in snap.content if item.type == "text")
                            if gateway.entry is None and not snap.is_error and "BayESIM" in preview and "Sign in" in preview:
                                print("Notte verified the BayESIM login screen", flush=True)
                                break
                            print(f"Notte navigation {attempt+1}, reached={gateway.entry is None}", flush=True)
                            await asyncio.sleep(2 * (attempt + 1))
                        else:
                            raise RuntimeError("Notte could not reach the login screen")
                    yield
                    if task.done():
                        raise RuntimeError("Gateway stopped early")
                finally:
                    server.should_exit = True
                    await task

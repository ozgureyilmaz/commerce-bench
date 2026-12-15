"""Restricted stdio -> Playwright MCP adapter, inside one Harbor Compose network."""
import asyncio
from urllib.parse import urlsplit

from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

TOOLS = {"browser_navigate", "browser_snapshot", "browser_click", "browser_type", "browser_fill_form",
         "browser_select_option", "browser_press_key", "browser_tabs", "browser_navigate_back"}
ORIGINS = {"bayesim.example", "baychat.example"}


async def main():
    async with streamable_http_client("http://browser:8931/mcp") as streams:
        async with ClientSession(streams[0], streams[1]) as client:
            await client.initialize()

            async def list_tools(ctx, params):
                items = await client.list_tools()
                visible = [t for t in items.tools if t.name in TOOLS]
                for tool in visible:
                    if tool.name == "browser_tabs":
                        tool.input_schema["properties"]["action"] = {"type": "string", "enum": ["list", "select"]}
                        tool.description = "List tabs or select an existing one. Navigate in the current tab."
                return types.ListToolsResult(tools=visible)

            async def call(ctx, params):
                args = params.arguments or {}
                if params.name not in TOOLS or "filename" in args:
                    raise ValueError("Only page interactions are available")
                if params.name == "browser_navigate":
                    url = urlsplit(args.get("url", ""))
                    if url.scheme != "http" or url.netloc not in ORIGINS:
                        raise ValueError("Use only the shopping and chat sites")
                if params.name == "browser_tabs" and args.get("action") not in {"list", "select"}:
                    raise ValueError("Only list/select tabs")
                return await client.call_tool(params.name, args)

            server = Server("esim_browser", on_list_tools=list_tools, on_call_tool=call)
            async with stdio_server() as (reader, writer):
                await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())

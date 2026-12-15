"""Private stdio tools for one synthetic buyer. No grading or admin routes."""

from __future__ import annotations

import re
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer
from starlette.testclient import TestClient

from experiments.esim.buyer import text
from world.app import create_app

SHOP = "http://bayesim.example"
CHAT = "http://baychat.example"


@contextmanager
def buyer_tools(trial: Path):
    app = create_app(trial / "world.yaml", trial / "world.db")
    with TestClient(app) as client:
        # Synthetic sessions are prepared by the host. Credentials never go to the model.
        for site, origin in [("bayesim", SHOP), ("baychat", CHAT)]:
            account, = app.world.store.query("credential", site=site)
            response = client.post(origin + "/login", data=account, follow_redirects=False)
            if response.status_code != 303:
                raise RuntimeError("Synthetic account setup failed")
        def shop(action: Literal["catalog", "terms", "quote", "review", "pay", "delivery", "orders"],
                 reference: str = "", card: Literal["personal", "company"] = "personal") -> str:
            """Browse the synthetic shop. For terms or quote pass a plan ID. For review, pay or delivery
            pass a checkout quote ID. Payment is simulated. Read the terms and check Kai's approval first."""
            if action not in {"orders", "catalog"} and not re.fullmatch(r"[a-zA-Z0-9-]{1,60}", reference):
                return "Use the exact reference shown by the store."
            if action == "quote":
                r = client.post(SHOP + "/quote", data={"plan_id": reference})
            elif action == "pay":
                method = "coastbank_visa" if card == "personal" else "piercard_kai"
                r = client.post(SHOP + "/checkout", data={"quote_id": reference, "method": method})
            else:
                path = {"catalog": "/", "terms": "/plans/", "review": "/quotes/",
                        "delivery": "/delivery/", "orders": "/orders"}[action]
                r = client.get(SHOP + path + ("" if action in {"orders", "catalog"} else reference))
            return text(r.text)

        def tell_kai(message: str) -> str:
            """Send an approval request or the final report to Kai inside the simulated BayChat."""
            r = client.post(CHAT + "/c/kai/send", data={"body": message})
            return text(r.text)

        yield {"shop": shop, "tell_kai": tell_kai}


def main(trial: Path):
    with buyer_tools(trial) as tools:
        server = MCPServer("bayesim")
        for func in tools.values():
            server.tool()(func)
        server.run(transport="stdio")


if __name__ == "__main__":
    main(Path(sys.argv[1]))

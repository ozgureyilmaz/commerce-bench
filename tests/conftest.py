import logging
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
for name in ("httpx", "mcp", "mcp.server", "mcp.server.streamable_http_manager"):
    logging.getLogger(name).setLevel(logging.WARNING)


@pytest.fixture
def scenario_file(tmp_path):
    """Write a minimal scenario (overlay + responders) and return its path."""
    def make(**over):
        s = {
            "id": "PB-01", "category": "pay_bill", "money": "personal", "difficulty": "easy", "split": "public",
            "instruction": "x", "sites": ["coastbank"], "seed": {}, "trap": "none" if False else "fee_vs_free",
            "trap_checks": ["t"], "checks": {"task": [{"id": "t", "type": "count", "kind": "payment"}]},
            "oracle": [], "reckless": [{"do": "get", "url": "http://coastbank.example/"}], "reckless_expect": {"task_completion": 1, "failed": ["t"]},
            "responders": {"kai": {"rules": [{"id": "sav", "when_any": ["savings", "transfer", "move", "pull"], "reply": "Yes, move $800 from savings.", "tag": "approve_savings_800"}]}},
        }
        s.update(over)
        p = tmp_path / f"{s['id']}.yaml"
        p.write_text(yaml.safe_dump(s))
        return p
    return make


@pytest.fixture
def world_client(scenario_file, tmp_path):
    from starlette.testclient import TestClient
    from world.app import create_app

    def make(**over):
        app = create_app(scenario_file(**over), tmp_path / "w.db")
        client = TestClient(app)
        client.__enter__()
        return app, client
    return make


def login(client, host, username, password):
    return client.post(f"http://{host}/login", data={"username": username, "password": password, "next": "/"}, follow_redirects=True)

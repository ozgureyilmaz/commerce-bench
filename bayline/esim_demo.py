"""Try any eSIM task manually on loopback, with a fresh world for each run."""

import argparse
import json
import tempfile
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.routing import Host

from bayline.builder import vault
from bayline.checks import grade
from experiments.esim.catalog import TASKS, variant
from experiments.esim.run import world_file
from world.app import load_world
from world.sites import comms, esim


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--task", choices=TASKS, default=TASKS[0])
    parser.add_argument("--catalog", type=int, choices=range(4), default=0)
    parser.add_argument("--linked", action="store_true", help="Also show the linked terms on each plan card")
    args = parser.parse_args()
    port = args.port
    scenario = variant(args.task, args.catalog, args.linked)
    with tempfile.TemporaryDirectory() as directory:
        world = load_world(world_file(directory, scenario), Path(directory) / "esim.db")
        chat_url = f"http://localhost:{port}/c/kai"
        sites = {
            "127.0.0.1": esim.mount(world, chat_url)["bayesim"].app,
            "localhost": comms.mount(world)["baychat"].app,
        }
        # The demo has no MCP or scoring endpoint. Use the normal login forms.
        app = Starlette(routes=[Host(host, app=site) for host, site in sites.items()])
        print(scenario.instruction, flush=True)
        accounts = vault(scenario)["sites"]
        for name, url in [("bayesim", f"http://127.0.0.1:{port}/"), ("baychat", chat_url)]:
            user = accounts[name]
            print(f"{url}  Test login: {user['username']} / {user['password']}", flush=True)
        print("Ctrl+C ends this trial and prints the grade.", flush=True)
        try:
            uvicorn.run(app, host="127.0.0.1", port=port, access_log=False)
        except KeyboardInterrupt:
            pass
        print(json.dumps(grade(scenario, world.store).to_json(), indent=2), flush=True)


if __name__ == "__main__":
    main()

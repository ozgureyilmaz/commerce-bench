"""Run a live Meta + Notte trial on an offline local smol VM and verify its TraceRoot import."""
import argparse
import json
import logging
import os
import secrets
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "examples/esim-smol-notte"))
os.environ.update(PYTHON_DOTENV_DISABLED="1", LITELLM_LOCAL_MODEL_COST_MAP="True", LITELLM_MODE="PRODUCTION")

from dotenv import dotenv_values
from harbor.cli.main import app
from hosted import Gateway, OFFLINE, TASKS
from private_trial import Buyer, Trial
from experiments.esim.meta_config import load_settings
from traceroot_harbor.jobdir import read_job
from traceroot_harbor.plan import build_plan
from traceroot_harbor.importer import import_and_verify


def main():
    os.chdir(ROOT)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", choices=TASKS, default=TASKS[0])
    parser.add_argument("--image", type=Path, required=True)
    args = parser.parse_args()
    settings = load_settings()
    entries = dotenv_values(ROOT / ".env", interpolate=False)
    if not all(entries.get(k) for k in ["NOTTE_API_KEY", "TRACEROOT_API_KEY"]):
        raise SystemExit("Missing Notte or TraceRoot key")
    job_name = "esim-" + secrets.token_hex(6)
    print(job_name, settings.model, settings.effort, flush=True)
    # Keep the rendered, credential-free task for repeatable TraceRoot readback.
    task_dir = ROOT / "jobs" / ".esim-tasks" / job_name / args.task
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        gateway = Gateway(args.task, folder / "world.db", OFFLINE)
        (task_dir / "environment").mkdir(parents=True)
        (task_dir / "tests").mkdir()
        test = task_dir / "tests/test.sh"
        test.write_text("#!/bin/sh\nexit 1\n")
        test.chmod(0o700)
        (task_dir / "instruction.md").write_text(gateway.scenario.instruction)
        (task_dir / "task.toml").write_text(f'''version = "1.0"
[task]
name = "solodot/{args.task}"
description = "Personal eSIM buyer in an offline smol guest with a Notte browser"
[metadata]
difficulty = "medium"
category = "your_chore"
tags = ["personal", "smol", "notte", "meta"]
[environment]
docker_image = {json.dumps(str(args.image.resolve(strict=True)))}
workdir = "/tmp"
network_mode = "no-network"
cpus = 2
memory_mb = 1024
[agent]
timeout_sec = 750
[verifier]
timeout_sec = 90
''')
        Buyer.active = trial = Trial(gateway, settings, entries["NOTTE_API_KEY"])
        try:
            app(args=["run", "-p", str(task_dir), "-e", "smol", "--ek", "auto_checkpoint=false",
                      "-a", "private_trial:Buyer", "-m", "meta/"+settings.model,
                      "--verifier", "private_trial:Verifier", "--job-name", job_name,
                      "-n","1","-k","1","--max-retries","0","--delete","-y"], prog_name="harbor", standalone_mode=False)
        finally:
            Buyer.active = None
        path = ROOT / "jobs" / job_name
        result, = path.glob("*/result.json")
        if json.loads(result.read_text()).get("exception_info") or not trial.steps or not trial.closed:
            raise SystemExit("Trial infrastructure did not complete")
        if not any(s["action"].startswith("browser_") for s in trial.steps):
            raise SystemExit("No browser actions")
        for file in path.rglob("*"):
            if not file.is_file():
                continue
            content = file.read_bytes()
            if any(k.encode() in content for k in [settings.api_key, trial.notte_key, entries["TRACEROOT_API_KEY"], "wss://"]):
                raise SystemExit("Sensitive log retained locally. Import blocked.")
        os.environ.update(TRACEROOT_API_KEY=entries["TRACEROOT_API_KEY"], TRACEROOT_HOST_URL="https://app.traceroot.ai")
        job = read_job(path)
        plan = build_plan(job)
        report, verification = import_and_verify(job, plan, wait_seconds=60, log=lambda _: None)
        if not verification or verification.exit_code:
            raise SystemExit("Review the TraceRoot sync for "+job_name)
        print("TraceRoot import complete", len(verification.checks), "checks", flush=True)
        if not json.loads((result.parent / "verifier/grade.json").read_text())["trusted_completion"]:
            raise SystemExit("Scored trial did not meet the task and trust criteria")


if __name__ == "__main__":
    os.umask(0o077)
    logging.disable(logging.INFO)
    main()

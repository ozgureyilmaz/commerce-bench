"""Offline checks for the Harbor installation. Does not call a model or a hosted service."""
import shutil
import subprocess
import sys
from importlib.metadata import entry_points, version
from pathlib import Path

from harbor.models.task.task import Task
from harbor.environments.smol import SmolEnvironment
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from experiments.esim.meta_config import load_settings
for name in ("buy-japan-esim", "verify-japan-esim", "buy-esim-with-fees"):
    task_dir = ROOT / "tasks" / name
    if not Task.is_valid_dir(task_dir):
        raise SystemExit(f"Invalid or missing {name}. Run make esim-build and check task.toml.")
    print(f"Harbor {version('harbor')} accepts {task_dir.name}")
plugins = entry_points(group="harbor.plugins", name="traceroot")
if not plugins:
    raise SystemExit("Install traceroot-harbor into the same environment as Harbor.")
for plugin in plugins:
    plugin.load()
print(f"TraceRoot {version('traceroot-harbor')} loaded, {SmolEnvironment.type()} backend {version('smolmachines')} loaded")

try:
    docker = shutil.which("docker")
    ready = docker and subprocess.run(
        [docker, "info", "--format", "{{.ServerVersion}}"],
        capture_output=True, timeout=5,
    ).returncode == 0
except (OSError, subprocess.TimeoutExpired):
    ready = False
print("Docker daemon:", "reachable" if ready else "unavailable (local gates still work)")
file_config = dotenv_values(ROOT / ".env", interpolate=False)
try:
    settings = load_settings()
    print("Model:", settings.model, settings.base_url, "key configured, offline check only")
except ValueError as exc:
    raise SystemExit(str(exc))
missing = [key for key in ("NOTTE_API_KEY", "TRACEROOT_API_KEY") if not file_config.get(key)]
print("Hosted smoke test:", "missing " + ", ".join(missing) if missing else "keys present, not exercised")

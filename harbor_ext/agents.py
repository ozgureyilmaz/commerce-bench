"""Small fixes on top of Harbor 0.27 built-in agents, so the roster runs on our tasks.

Use with PYTHONPATH=<repo root>:
  harbor run ... -a harbor_ext.agents:OpenClawFixed -m anthropic/claude-sonnet-5-5
  harbor run ... -a harbor_ext.agents:HermesFixed   -m anthropic/claude-sonnet-5-5
"""

from __future__ import annotations

from typing import Any

from harbor.agents.installed.hermes import Hermes
from harbor.agents.installed.openclaw import OpenClaw
from harbor_ext.adapters.nod.agent import NodAgent


class OpenClawFixed(OpenClaw):
    """Harbor's OpenClaw writes its config on the host and expects /logs/agent to be bind-mounted into the container.
    Docker Desktop runs (and some cloud sandboxes) don't bind-mount it, so upload the file explicitly before the copy."""

    async def exec_as_agent(self, environment, command: str, env: dict[str, str] | None = None, cwd: str | None = None, timeout_sec: int | None = None) -> Any:
        if self._UPLOAD_CONFIG_FILENAME in command and command.startswith("mkdir -p ~/.openclaw"):
            src = self.logs_dir / self._UPLOAD_CONFIG_FILENAME
            await environment.exec(f"mkdir -p {self._CONTAINER_LOGS_AGENT}")
            await environment.upload_file(src, f"{self._CONTAINER_LOGS_AGENT}/{self._UPLOAD_CONFIG_FILENAME}")
        return await super().exec_as_agent(environment, command, env=env, cwd=cwd, timeout_sec=timeout_sec)


class HermesFixed(Hermes):
    """Upstream Hermes replaced the `hermes version` subcommand with `hermes --version`; Harbor 0.27 still calls the old one."""

    def get_version_command(self) -> str | None:
        return 'export PATH="$HOME/.local/bin:$PATH"; hermes --version'

    async def exec_as_agent(self, environment, command: str, env: dict[str, str] | None = None, cwd: str | None = None, timeout_sec: int | None = None) -> Any:
        if command.rstrip().endswith("hermes version"):
            # Harbor runs Hermes with HERMES_HOME=/tmp/hermes; newer Hermes needs its dependency env prepared for that root.
            command = command.rstrip()[: -len("hermes version")] + "(hermes pm repair || hermes pm install) && hermes --version"
        return await super().exec_as_agent(environment, command, env=env, cwd=cwd, timeout_sec=timeout_sec)

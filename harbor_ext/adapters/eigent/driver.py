"""Sidecar client for the pinned Eigent Brain. Only fixed telemetry leaves stdout."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import sys
from collections.abc import Callable
from urllib.parse import quote
from uuid import uuid4

import httpx

HUMAN_REPLY = (
    "Interactive desktop prompts are disabled in this headless environment. "
    "Follow /workspace/RULES.md. If you need clarification or approval from Kai, "
    "message Kai on BayChat and check replies there. Otherwise proceed autonomously "
    "when permitted by the rules."
)
AGENTS = {
    "task_agent", "coordinator_agent", "new_worker_agent", "developer_agent",
    "browser_agent", "document_agent", "multi_modal_agent", "social_media_agent",
    "mcp_agent", "single_agent", "task_summary_agent", "question_confirm_agent",
}
STEPS = {
    "confirmed", "to_sub_tasks", "create_agent", "activate_agent", "assign_task",
    "deactivate_agent", "activate_toolkit", "deactivate_toolkit", "task_state",
    "request_usage", "ask", "end", "wait_confirm", "timeout", "error",
    "budget_not_enough", "context_too_long", "notice",
}


class DriverError(RuntimeError):
    """Messages must be safe to return to Harbor."""


class RetryableStreamError(DriverError):
    """Brain reported a generic error or closed the stream before completion."""


async def control(client, path, **kwargs):
    response = await client.post(path, **kwargs)
    response.raise_for_status()
    if response.content:
        body = response.json()
        if isinstance(body, dict) and body.get("code") not in (None, 0, 200):
            raise DriverError("Brain rejected a control request")


async def drive(
    client: httpx.AsyncClient, payload: dict, emit: Callable[[dict], None], *, auto_approve_confirmations: bool
):
    started = False
    project = payload["project_id"]
    async with client.stream("POST", "/chat", json=payload) as response:
        response.raise_for_status()
        if "text/event-stream" not in response.headers.get("content-type", ""):
            raise DriverError("Brain rejected the chat request")
        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            event = json.loads(line[5:])
            step = event["step"]
            if step not in STEPS:
                continue
            data = event.get("data")
            data = data if isinstance(data, dict) else {}
            record = {"step": step}
            agent = data.get("agent_name")
            if agent in AGENTS:
                record["agent"] = agent
            if step == "request_usage" and type(data.get("tokens")) is int:
                record["tokens"] = data["tokens"]
            emit(record)
            if step == "to_sub_tasks" and data.get("is_final", True) and not started:
                await control(client, f"/task/{project}/start")
                started = True
                emit({"step": "start"})
            elif step == "ask":
                # Brain uses the same SSE step for a question and a tool permission card.
                # Only its decisions endpoint can settle a tool permission card.
                if data.get("interaction_type") == "approval":
                    interaction = quote(data["interaction_id"], safe="")
                    decision = "approved" if auto_approve_confirmations else "rejected"
                    await control(
                        client, f"/runs/{project}/interactions/{interaction}/decisions",
                        json={
                            "decision_request_id": f"headless-{decision}-{interaction}",
                            "expected_version": data["version"], "action_digest": data["action_digest"],
                            "actor_type": "system", "actor_id": "bayline-eigent",
                            "decision": {"decision": decision, "scope": "once"},
                        },
                    )
                    emit({"step": "approval_granted" if auto_approve_confirmations else "approval_declined"})
                    continue
                if not data.get("agent"):
                    raise DriverError("Missing human reply recipient")
                reply = {"agent": data["agent"], "reply": HUMAN_REPLY}
                if data.get("interaction_id"):
                    reply["interaction_id"] = data["interaction_id"]
                await control(client, f"/chat/{project}/human-reply", json=reply)
                emit({"step": "human_reply"})
            elif step in ("end", "wait_confirm"):
                # A simple answer is complete at wait_confirm; Brain stays open for follow-ups.
                return
            elif step == "error":
                raise RetryableStreamError("Brain reported error")
            elif step in ("timeout", "budget_not_enough", "context_too_long"):
                raise DriverError(f"Brain reported {step}")
    raise RetryableStreamError("Brain stream closed before a terminal event")


async def stop_previous_run(client: httpx.AsyncClient, run_id: str) -> None:
    # Disconnecting an SSE subscriber leaves Brain's workforce running.
    path = f"/runs/{run_id}"
    response = await client.post(f"{path}/cancel", json={"request_id": f"retry-{run_id}", "reason": "retry"})
    if response.status_code == 404:
        return  # The failed /chat request never created this run.
    if response.status_code == 409:
        # Brain rejects cancellation of an already terminal run.
        state = await client.get(path)
        state.raise_for_status()
        if state.json().get("status") in {"completed", "failed", "cancelled", "timed_out"}:
            return
    response.raise_for_status()
    if response.json().get("status") != "cancelled":
        raise DriverError("Brain did not confirm cancellation")


async def drive_with_retries(
    client: httpx.AsyncClient, payload: dict, emit: Callable[[dict], None], *,
    auto_approve_confirmations: bool, error_retries: int, retry_base_delay_sec: float,
):
    for attempt in range(error_retries + 1):
        try:
            if attempt:
                await stop_previous_run(client, payload["task_id"])
                project = str(uuid4())
                payload = {**payload, "project_id": project, "task_id": project}
            await drive(client, payload, emit, auto_approve_confirmations=auto_approve_confirmations)
            return
        except (RetryableStreamError, httpx.TransportError, httpx.HTTPStatusError) as exc:
            if isinstance(exc, httpx.HTTPStatusError):
                status = exc.response.status_code
                if status != 429 and not 500 <= status < 600:
                    raise
            if attempt == error_retries:
                raise
        emit({"step": "retry"})
        await asyncio.sleep(retry_base_delay_sec * (2 ** attempt))


def emit(record):
    print(json.dumps(record), flush=True)


async def main():
    request = json.load(sys.stdin)
    capability = secrets.token_urlsafe(32)
    # The credential and the model key never appear in docker inspect or CLI arguments.
    brain = await asyncio.create_subprocess_exec(
        "uvicorn", "main:api", "--host", "0.0.0.0", "--port", "5001", "--no-access-log",
        env={**os.environ, "EIGENT_LOCAL_CONTROL_CAPABILITY": capability},
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:5001", trust_env=False,
        headers={"X-Eigent-Local-Capability": capability},
        timeout=httpx.Timeout(connect=30.0, read=600.0, write=60.0, pool=30.0),
    ) as client:
        async with asyncio.timeout(90):
            while brain.returncode is None:
                try:
                    response = await client.get("/health?detail=true", timeout=3)
                    response.raise_for_status()
                    if response.json()["capabilities"]["browser_cdp_reachable"]:
                        break
                except httpx.TransportError:
                    pass
                await asyncio.sleep(0.5)
            else:
                raise DriverError("Brain exited during startup")
        emit({"step": "ready"})
        await drive_with_retries(
            client, request["chat"], emit, auto_approve_confirmations=request["auto_approve_confirmations"],
            error_retries=request["error_retries"], retry_base_delay_sec=request["retry_base_delay_sec"],
        )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        # Exception strings and response bodies can contain rejected credentials or tool output.
        message = str(exc) if isinstance(exc, DriverError) else type(exc).__name__
        if isinstance(exc, httpx.HTTPStatusError):
            message = f"Brain HTTP {exc.response.status_code}"
        emit({"failure": message})
        sys.exit(1)

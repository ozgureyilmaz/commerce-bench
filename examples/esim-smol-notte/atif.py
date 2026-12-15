"""Export only public task text and browser action summaries to Harbor."""

import math
import re
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from harbor.models.agent.context import AgentContext
from harbor.models.trajectories import (
    Agent, FinalMetrics, Metrics, Observation, ObservationResult, Step, ToolCall, Trajectory,
)


# Callers supply public labels, never browser text or form values. Drop the
# whole field on common credential, URL, email, or payment-number patterns.
_SENSITIVE = re.compile(
    r"(?i)://|@|\b(?:bearer\s+|sk-|LPA:)|(?:\d[ -]?){12,}"
    r"|(?:token|password|secret|api[_-]?key|cookie|authorization)\s*[:=]"
)


def _public(value: str, limit: int = 256) -> str:
    if not isinstance(value, str) or len(value) > limit or _SENSITIVE.search(value):
        return "[redacted]"
    return " ".join(value.split())


def write_trace(logs_dir: Path, task: str, model: str, steps: list[dict],
                context: AgentContext) -> Path:
    """One record per inference. 'at' is the UTC start, input includes cache."""
    model = _public(model)
    timeline = [Step(step_id=1, source="user", message=_public(task, 8192))]
    previous = None
    for index, row in enumerate(steps, start=2):
        start = datetime.fromisoformat(row["at"])
        seconds = float(row["seconds"])
        if start.utcoffset() != timedelta(0) or (previous and start < previous):
            raise ValueError("Expected chronological UTC step timestamps")
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError("Invalid step duration")
        if previous is None:
            timeline[0].timestamp = start.isoformat()
        previous = start
        action = row["action"]
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", action) or _SENSITIVE.search(action):
            raise ValueError("Invalid tool name")
        outcome = _public(row["outcome"])
        step = Step(
            step_id=index, timestamp=start.isoformat(), source="agent",
            model_name=model, llm_call_count=1,
            message=outcome if action == "finish" else action,
            metrics=Metrics(prompt_tokens=row["input_tokens"],
                            completion_tokens=row["output_tokens"],
                            cached_tokens=row["cache_tokens"],
                            extra={"seconds": seconds}),
        )
        if action != "finish":
            call_id = f"call_{index - 1}"
            step.tool_calls = [ToolCall(
                tool_call_id=call_id, function_name=action,
                arguments={"target": _public(row["target"])},
            )]
            step.observation = Observation(results=[
                ObservationResult(source_call_id=call_id, content=outcome)
            ])
        timeline.append(step)

    # The OTel converter closes each inference at the next step's timestamp.
    if previous is not None:
        timeline.append(Step(
            step_id=len(timeline) + 1, source="system", message="End of recorded actions.",
            timestamp=(previous + timedelta(seconds=seconds)).isoformat(),
        ))
    totals = FinalMetrics(
        total_steps=len(timeline),
        total_prompt_tokens=sum(row["input_tokens"] for row in steps),
        total_completion_tokens=sum(row["output_tokens"] for row in steps),
        total_cached_tokens=sum(row["cache_tokens"] for row in steps),
    )
    trace = Trajectory(
        schema_version="ATIF-v1.7", session_id=str(uuid4()),
        agent=Agent(name="solodot-browser", version="1.0", model_name=model),
        steps=timeline, final_metrics=totals,
        notes="Public task and action summaries only. The last system event marks elapsed time.",
    )
    logs_dir.mkdir(parents=True, exist_ok=True)
    path = logs_dir / "trajectory.json"
    path.write_text(trace.model_dump_json(exclude_none=True, indent=2) + "\n", encoding="utf-8")
    context.n_input_tokens = totals.total_prompt_tokens
    context.n_output_tokens = totals.total_completion_tokens
    context.n_cache_tokens = totals.total_cached_tokens
    return path

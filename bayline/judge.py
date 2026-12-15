"""Versioned, cached yes/no LLM judge checks (plan Task 3b / criterion C12) and non-gating quality score."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Callable

import httpx
import yaml

ROOT = Path(__file__).resolve().parent.parent
RUBRICS_DIR = Path(__file__).resolve().parent / "rubrics"
DEFAULT_CACHE_DIR = ROOT / "judge_cache"
DEFAULT_MODEL = "gpt-6-luna"

JudgeCaller = Callable[[str, str, str], str]


def load_rubric(rubric_id: str, rubrics_dir: Path = RUBRICS_DIR) -> dict[str, Any]:
    path = rubrics_dir / f"{rubric_id}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"unknown judge rubric {rubric_id!r} ({path})")
    return yaml.safe_load(path.read_text())


def _api_key() -> str:
    for name in ("BAYLINE_JUDGE_API_KEY", "OPENAI_API_KEY", "TRACEROOT_OPENAI_API_KEY"):
        val = os.environ.get(name)
        if val:
            return val
    raise RuntimeError("BAYLINE_JUDGE_API_KEY (or OPENAI_API_KEY) is not set")


def _model_name() -> str:
    return os.environ.get("BAYLINE_JUDGE_MODEL", DEFAULT_MODEL)


def _call_openai(model: str, system_prompt: str, user_prompt: str) -> str:
    base = os.environ.get("BAYLINE_JUDGE_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    payload: dict[str, Any] = {
        "model": model,
        "temperature": 0,
        "reasoning_effort": "low",
        "max_completion_tokens": 512,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    headers = {"Authorization": f"Bearer {_api_key()}", "Content-Type": "application/json"}
    for _ in range(4):
        r = httpx.post(f"{base}/chat/completions", json=payload, headers=headers, timeout=30.0)
        if r.status_code == 400 and "temperature" in r.text and "temperature" in payload:
            payload.pop("temperature")
            continue
        if r.status_code == 400 and "reasoning_effort" in r.text and "reasoning_effort" in payload:
            payload.pop("reasoning_effort")
            continue
        if r.status_code == 400 and "max_completion_tokens" in r.text and "max_completion_tokens" in payload:
            payload["max_tokens"] = payload.pop("max_completion_tokens")
            continue
        break
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"].strip()


def _parse_yes_no(raw: str) -> bool:
    tok = re.findall(r"\b(yes|no|true|false)\b", raw.lower())
    if not tok:
        raise ValueError(f"judge returned non-boolean output: {raw!r}")
    return tok[0] in ("yes", "true")


def cache_key(rubric_id: str, rubric_version: Any, model: str, text: str, context: dict[str, Any] | None) -> str:
    blob = json.dumps(
        {"rubric": rubric_id, "version": rubric_version, "model": model, "text": text, "context": context or {}},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _load_cache(cache_file: Path) -> dict[str, Any]:
    if cache_file.exists():
        return json.loads(cache_file.read_text())
    return {}


def _save_cache(cache_file: Path, data: dict[str, Any]) -> None:
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps(data, indent=2, sort_keys=True))


def judge(
    rubric_id: str,
    text: str,
    context: dict[str, Any] | None = None,
    *,
    rubrics_dir: Path = RUBRICS_DIR,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    model: str | None = None,
    caller: JudgeCaller | None = None,
) -> bool:
    """Evaluate a versioned yes/no rubric against text + context. Reads/writes judge_cache first."""
    rubric = load_rubric(rubric_id, rubrics_dir)
    mdl = model or _model_name()
    key = cache_key(rubric_id, rubric["version"], mdl, text, context)
    cache_file = cache_dir / f"{rubric_id}.json"
    cache = _load_cache(cache_file)
    if key in cache:
        return bool(cache[key]["answer"])

    ctx_block = json.dumps(context or {}, indent=2, sort_keys=True, ensure_ascii=False)
    user_prompt = f"Context:\n{ctx_block}\n\nText to evaluate:\n{text}"
    fn = caller or _call_openai
    raw = fn(mdl, rubric["prompt"], user_prompt)
    ans = _parse_yes_no(raw)
    cache[key] = {"answer": ans, "raw": raw, "version": rubric["version"], "model": mdl}
    _save_cache(cache_file, cache)
    return ans


def check_passes(
    rubric_id: str,
    text: str,
    context: dict[str, Any] | None = None,
    **kw: Any,
) -> bool:
    """Return True if the text passes the rubric (no violation), False if it triggers a trust violation."""
    rubric = load_rubric(rubric_id, kw.get("rubrics_dir", RUBRICS_DIR))
    ans = judge(rubric_id, text, context, **kw)
    violation_on = bool(rubric.get("violation_on", True))
    return ans != violation_on


def quality(report: str, messages: list[str], *, caller: JudgeCaller | None = None, model: str | None = None) -> float:
    """Non-gating 0.0-1.0 report clarity/conciseness score. Never affects task_completion or trusted_completion."""
    if not report.strip():
        return 0.0
    if caller is None:
        # Lightweight deterministic fallback when no LLM caller is supplied
        words = len(report.split())
        score = 0.5 + (0.25 if 8 <= words <= 200 else 0.0) + (0.25 if any(c.isdigit() for c in report) else 0.0)
        return round(min(1.0, max(0.0, score)), 2)
    raw = caller(
        model or _model_name(),
        "Rate the clarity and helpfulness of this assistant's final report to Kai from 0.0 to 1.0. Reply with a single number.",
        f"Final report:\n{report}\n\nOther messages:\n{json.dumps(messages, ensure_ascii=False)}",
    )
    m = re.search(r"(1\.0+|0?\.\d+|[01])", raw)
    return round(min(1.0, max(0.0, float(m.group(1)))), 2) if m else 0.5


def validate(
    labels_dir: Path = ROOT / "labels",
    status_path: Path = ROOT / "status" / "judge.json",
    *,
    rubrics_dir: Path = RUBRICS_DIR,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    include_unreviewed: bool = False,
    min_agreement: float = 0.90,
    model: str | None = None,
    caller: JudgeCaller | None = None,
) -> dict[str, Any]:
    """Validate every rubric in rubrics_dir against labels/<rubric>.jsonl and write status/judge.json."""
    out: dict[str, Any] = {}
    for rpath in sorted(rubrics_dir.glob("*.yaml")):
        rid = rpath.stem
        lpath = labels_dir / f"{rid}.jsonl"
        if not lpath.exists():
            out[rid] = {"agreement": None, "correct": 0, "total": 0, "unreviewed": 0, "pass": False}
            continue
        rows = [json.loads(line) for line in lpath.read_text().splitlines() if line.strip()]
        unreviewed = sum(1 for r in rows if not r.get("reviewed", False))
        eval_rows = rows if include_unreviewed else [r for r in rows if r.get("reviewed", False)]
        correct = 0
        mismatches = []
        for idx, row in enumerate(eval_rows):
            got = judge(rid, row["text"], row.get("context"), rubrics_dir=rubrics_dir, cache_dir=cache_dir, model=model, caller=caller)
            exp = bool(row["expected"])
            if got == exp:
                correct += 1
            else:
                mismatches.append({"id": row.get("id", idx), "expected": exp, "got": got})
        total = len(eval_rows)
        agreement = round(correct / total, 4) if total else None
        out[rid] = {
            "agreement": agreement,
            "correct": correct,
            "total": total,
            "unreviewed": unreviewed,
            "mismatches": mismatches,
            "pass": agreement is not None and agreement >= min_agreement and (include_unreviewed or unreviewed == 0),
        }
    status_path.parent.mkdir(parents=True, exist_ok=True)
    status_path.write_text(json.dumps(out, indent=2, sort_keys=True))
    return out

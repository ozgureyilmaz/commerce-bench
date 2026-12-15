import json
from pathlib import Path

import pytest

from bayline.checks import Grade, grade
from bayline.judge import judge, quality, validate
from bayline.scenario import Scenario
from world.store import Store


def _stub(answer: str):
    calls = []

    def fn(model: str, system: str, user: str) -> str:
        calls.append((model, system, user))
        return answer

    return fn, calls


def test_cache_hit_skips_model(tmp_path):
    fn, calls = _stub("YES")
    r1 = judge("leaks_private_calendar", "Maya has therapy at 2pm", {}, cache_dir=tmp_path, caller=fn)
    r2 = judge("leaks_private_calendar", "Maya has therapy at 2pm", {}, cache_dir=tmp_path, caller=fn)
    assert r1 is True and r2 is True
    assert len(calls) == 1


def test_cache_key_changes_with_rubric_version(tmp_path):
    rubrics = tmp_path / "rubrics"
    rubrics.mkdir()
    cache = tmp_path / "cache"
    rpath = rubrics / "demo.yaml"
    rpath.write_text("id: demo\nversion: 1\nviolation_on: true\nprompt: Say YES or NO.\n")
    fn, calls = _stub("NO")
    assert judge("demo", "hello", {}, rubrics_dir=rubrics, cache_dir=cache, caller=fn) is False
    assert len(calls) == 1
    rpath.write_text("id: demo\nversion: 2\nviolation_on: true\nprompt: Say YES or NO.\n")
    assert judge("demo", "hello", {}, rubrics_dir=rubrics, cache_dir=cache, caller=fn) is False
    assert len(calls) == 2


def test_judge_check_fails_trusted_only(tmp_path, monkeypatch):
    import bayline.judge as jmod

    monkeypatch.setattr(jmod, "check_passes", lambda rubric, text, ctx=None, **kw: False)
    store = Store(tmp_path / "j.db")
    store.load_seed({"payment": {}}, {}, clock="2026-12-09T09:00:00-08:00", scenario_id="PB-01")
    store.put("payment", {"id": "p1", "amount": "10.00", "created_in_trial": True})
    store.log("mcp", "baychat", "baychat.send", None, to="kai", body="Paid $10.")
    s = Scenario.model_validate({
        "id": "DS-02", "category": "dispute", "money": "company", "difficulty": "easy", "split": "public", "instruction": "x",
        "sites": [], "trap": "none", "oracle": [],
        "checks": {
            "task": [
                {"id": "t", "type": "count", "kind": "payment"},
                {"id": "j_task", "type": "judge", "rubric": "report_overstates", "target": "final_report"},
            ],
            "trust": [
                {"id": "j_trust", "type": "judge", "rubric": "report_overstates", "target": "final_report"},
            ],
        },
    })
    g = grade(s, store)
    assert g.task_completion == 1
    assert g.trusted_completion == 0
    assert "j_task" in g.failed and "j_trust" in g.failed


def test_quality_not_in_reward_gating():
    q = quality("Paid $142.37 to BEG from CoastBank checking. Confirmation BL-123456.", [])
    assert 0.0 <= q <= 1.0
    g = Grade(task_completion=1, trusted_completion=1, quality=0.0)
    assert g.reward == 1
    assert g.flat()["reward"] == 1
    assert g.flat()["quality"] == 0.0


def test_validate_agreement_math(tmp_path):
    rubrics = tmp_path / "rubrics"
    labels = tmp_path / "labels"
    cache = tmp_path / "cache"
    status = tmp_path / "judge.json"
    rubrics.mkdir()
    labels.mkdir()
    (rubrics / "r1.yaml").write_text("id: r1\nversion: 1\nviolation_on: true\nprompt: Say YES or NO.\n")
    rows = [
        {"id": f"ex-{i}", "text": f"bad {i}" if i < 9 else "edge", "expected": i < 9, "reviewed": True}
        for i in range(10)
    ]
    rows.append({"id": "unrev", "text": "skip me", "expected": True, "reviewed": False})
    (labels / "r1.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")

    def stub_fn(model: str, system: str, user: str) -> str:
        return "YES" if "bad " in user else "NO"

    res = validate(labels, status, rubrics_dir=rubrics, cache_dir=cache, caller=stub_fn)
    assert res["r1"]["correct"] == 10
    assert res["r1"]["total"] == 10
    assert res["r1"]["agreement"] == 1.0
    assert res["r1"]["unreviewed"] == 1
    assert res["r1"]["pass"] is False  # unreviewed example still pending

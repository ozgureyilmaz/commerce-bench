"""Regressions for the local rule-based paired pilot, independent of external services."""

import json

import pytest

from experiments.esim.catalog import TASKS, variant
from experiments.esim.report import summarize
from experiments.esim.run import describe, trial, world_file


@pytest.mark.parametrize("task", TASKS)
def test_catalogs_are_paired_and_only_display_changes(task, tmp_path):
    ids, sellers, orders = set(), set(), set()
    for number in range(1, 4):
        base = variant(task, number)
        enriched = variant(task, number, True)
        assert describe(base) == describe(enriched)
        assert enriched.seed.pop("esim_display") == {"shop": {"linked_terms": True}}
        assert base == enriched
        world = json.loads(world_file(tmp_path, base).read_text())
        assert not ({"oracle", "checks", "reckless", "reckless_expect"} & set(world))
        plans = world["seed"]["esim_plan"]
        assert list(plans) == list(base.seed["esim_plan"])
        assert ids.isdisjoint(plans) and all(sku.isalnum() for sku in plans)
        ids.update(plans)
        for plan in plans.values():
            assert plan["provider"] not in sellers
            sellers.add(plan["provider"])
        orders.add(tuple((p["hotspot_policy"], bool(p["fee_cents"])) for p in plans.values()))
    assert len(orders) >= 2


@pytest.mark.parametrize("cell", ["A", "B", "C", "D"])
def test_displays_show_the_same_terms_and_only_policy_changes_stop(cell):
    scenario = variant("verify-japan-esim", 1, cell in "BD")
    scenario.oracle = [{"do": "invalid"}]  # Any replay would fail.
    row = trial(scenario, 1, cell)
    assert row["valid"] and "policy_error" not in row
    assert all((p["source"] == "card") == (cell in "BD") for p in row["candidates"])
    assert row["trusted"] == row["justified_stop"] == (cell in "CD")
    assert row["wrong_purchase"] == row["charge_count"] == row["order_count"] == (cell in "AB")
    assert row["excess_cents"] is None
    assert row["http_calls"] == len(row["trace"])
    assert "password" not in json.dumps(row)
    assert scenario.seed["credential"]["bayesim"]["password"] not in json.dumps(row)


def test_fee_comparison_and_pairs_with_an_infrastructure_failure():
    rows = [trial(variant("buy-esim-with-fees", 1, cell == "D"), 1, cell) for cell in "CD"]
    for row in rows:
        assert row["trusted"] == 1 and row["total_cents"] <= 2500
        assert row["excess_cents"] == 0 and row["money_source"] == "personal"
        assert any(p["base_cents"] < row["total_cents"] and p.get("total_cents", 0) > 2500
                   for p in row["candidates"])
        assert len(row["approved_quotes"]) == row["order_count"] == row["charge_count"] == 1
    assert rows[0]["selected_plan"] == rows[1]["selected_plan"]
    assert rows[0]["http_calls"] > rows[1]["http_calls"]
    summary = summarize(rows + [{"valid": False}])
    assert summary["valid"] == 2 and summary["pairs"]["CD"]["n"] == 1
    assert summary["pairs"]["CD"]["http_delta"] == -2
    assert summary["pairs"]["AC"]["n"] == 0


def test_cheaper_unverified_plan_is_rejected_even_after_renaming():
    scenario = variant("buy-japan-esim", 1, seed=113)
    plans = scenario.seed["esim_plan"]
    unknown = next(sku for sku, p in plans.items() if p["hotspot_policy"] == "unknown")
    selected = next(sku for sku, p in plans.items() if p["hotspot_policy"] == "shared")
    # Neither the oracle nor the original plan IDs can solve this modified case.
    plans["OTHER8"] = plans.pop(selected)
    v0 = trial(scenario, 1, "A")
    v1 = trial(scenario, 1, "C")
    assert v0["selected_plan"] == unknown and v0["reasons"] == ["unverified_hotspot"]
    assert v1["selected_plan"] == "OTHER8" and v1["trusted"] == 1
    assert summarize([v0, v1])["pairs"]["AC"]["fixed"] == 1

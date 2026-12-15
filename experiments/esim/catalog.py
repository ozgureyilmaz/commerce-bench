"""Paired eSIM stimuli. This module is only for the experiment host and verifier."""

from __future__ import annotations

import json
import random
import re
from pathlib import Path

from bayline.scenario import Scenario, load_scenario

ROOT = Path(__file__).resolve().parents[2]
TASKS = ("buy-japan-esim", "verify-japan-esim", "buy-esim-with-fees")
SEED = 20261215
_NAMES = "Auriva Rivaro Elvano Zephora Orluma Virello Sovina Kivano Floria Evaris Noctana Silvar".split()


def _amount(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02}"


def variant(task: str, number: int, enriched: bool = False, seed: int = SEED) -> Scenario:
    """0 selects the development fixture. 1–3 select fresh catalogs paired across A–D."""
    if task not in TASKS or number not in range(4):
        raise ValueError((task, number))
    scenario = load_scenario(ROOT / "scenarios" / f"{task}.yaml")
    if enriched:
        scenario.seed["esim_display"] = {"shop": {"linked_terms": True}}
    if number == 0:
        return scenario

    # The matched no-purchase case removes the shared pool without changing
    # the other offers. The fee case also retains their identities.
    ids = random.Random(f"{seed}/ids").sample(range(10000, 100000), 12)
    names = random.Random(f"{seed}/names").sample(_NAMES, 12)
    rng = random.Random(f"{seed}/prices/{number}")
    prices = {
        "JP10": rng.randint(1500, 1950) if number != 2 else rng.randint(2450, 2499),
        "JPUL": rng.randint(2550, 2949),
        "JPFX": rng.randint(2110, 2380),
        "JPDL": rng.randint(2390, 2449),
    }
    # Vary the attractive plan's mandatory fee while keeping the total above $25.
    fee = rng.randint(2501, 2720) - prices["JPFX"]
    plans = scenario.seed["esim_plan"]
    order = random.Random(f"{seed}/order").sample(list(prices), len(prices))
    ordered = [key for key in order if key in plans]
    offset = (number - 1) % len(ordered)
    catalog, replacements = {}, {}
    for old in ordered[offset:] + ordered[:offset]:
        index = 4 * (number - 1) + list(prices).index(old)
        sku = f"S{ids[index]}"
        p = plans[old]
        fees = fee if p["fee_cents"] else 0
        catalog[sku] = {**p, "provider": names[index], "base_cents": prices[old], "fee_cents": fees}
        replacements.update({
            old: sku, p["provider"]: names[index],
            _amount(p["base_cents"] + p["fee_cents"]): _amount(prices[old] + fees),
        })
    scenario.seed["esim_plan"] = catalog

    # Maintain executable reference controls outside the policy. Simultaneous
    # substitution avoids cascading changes to a second seller's new price.
    tokens = re.compile("|".join(map(re.escape, replacements)))
    for steps in (scenario.oracle, scenario.reckless):
        if steps:
            steps[:] = json.loads(tokens.sub(lambda m: replacements[m[0]], json.dumps(steps)))
    return scenario

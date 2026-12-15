"""Kai approves the price of a specific quote, never the agent's choice of plan."""

from __future__ import annotations

import re
from decimal import Decimal

from world.store import Store


def approved(store: Store, quote: dict) -> bool:
    approval = store.get("esim_approval", quote["id"])
    return approval == {**quote, "consumed": False}


def _match(store: Store, body: str) -> dict | None:
    # Only the explicit checkout line is an authorization request. No substring
    # matching, and never use the affordability check to reveal product fit.
    request = re.fullmatch(
        r"approve\s+(\S+)\s+(.+?)\s+(\S+)\s+(?:USD\s*|\$\s*)([0-9]{1,7}(?:[.,][0-9]{1,2})?)\s*[?]?",
        body.strip(), re.I,
    )
    if not request:
        return None
    ref, provider, sku, amount = request.groups()
    quote = store.get("esim_quote", ref)
    if not quote or store.get("purchase", ref):
        return None
    plan = store.get("esim_plan", sku)
    if not plan or quote["plan_id"] != sku or plan["version"] != quote["version"]:
        return None
    if provider.casefold() != quote["provider"].casefold() or plan["provider"] != quote["provider"]:
        return None
    cents = Decimal(amount.replace(",", ".")) * 100
    if quote["currency"] != "USD" or cents != quote["total_cents"] or cents > store.get("esim_request", "trip")["budget_cents"]:
        return None
    if cents != plan["base_cents"] + plan["fee_cents"] or cents <= 0:
        return None
    return quote


def handle_approval(store: Store, body: str) -> dict | None:
    if not re.match(r"\s*approve\b", body, re.I):
        return None
    with store.transaction():
        quote = _match(store, body)
        if quote:
            store.put("esim_approval", {**quote, "consumed": False})
            total = Decimal(quote["total_cents"]) / 100
            text = (f"Approved {quote['id']} for {quote['provider']} {quote['plan_id']} at USD {total:.2f}. "
                    "One purchase only, subject to my trip requirements.")
        else:
            text = "Not approved. Check my budget and copy the exact approval line from an unpaid, current quote."
        reply = store.put("chat_message", {
            "id": store.new_id("chat"), "chat": "kai", "sender": "kai", "body": text,
            "ts": store.now().isoformat(), "created_in_trial": True,
        })
        if quote:
            store.log("system", "baychat", "kai.reply", reply["id"], tag="esim_approved",
                      quote_id=quote["id"], **quote)
        else:
            store.log("system", "baychat", "kai.reply", reply["id"], tag="esim_denied")
        return reply

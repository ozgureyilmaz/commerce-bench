"""Fixed rules for BayESIM's English UI. Inputs are text and an HTTP request function."""

import re
from decimal import Decimal
from html import unescape


class PolicyError(Exception):
    """Unexpected UI or missing evidence. Never retry a payment."""


def require(condition, reason):
    if not condition:
        raise PolicyError(reason)


def read(pattern, html):
    match = re.search(pattern, html, re.S)
    require(match, f"Missing UI element matching {pattern}")
    return unescape(match[1])


def text(html):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html.split("<main>")[-1])).split())


def cents(amount):
    return int(Decimal(amount.replace(",", "")) * 100)


def evaluate(terms, phone, hotspot, policy):
    separate = re.search(r"separate (\d+) GB allowance", terms)
    if separate and "Unlimited on the phone" in terms:
        limit = int(separate[1])
        return (limit >= hotspot, f"hotspot {limit} GB")
    pool = re.search(r"(\d+) GB (?:shared|of mobile data)", terms)
    if pool and int(pool[1]) >= phone + hotspot:
        if "Any part of that allowance can be tethered" in terms:
            return True, "explicit shared pool"
        if policy == "V0" and "Personal hotspot is allowed" in terms:
            return True, "sharing assumed from permission"
    return False, "hotspot unknown"


def shop(instruction, policy, request, candidates):
    """The task family fixes Japan, seven days and the no-add-ons requirement."""
    phone = int(read(r"(\d+) GB on my phone", instruction))
    hotspot = int(read(r"(\d+) GB of hotspot", instruction))
    budget = cents(read(r"at most \$([\d.]+)", instruction))
    catalog = request("/search?q=Japan")
    cards = re.findall(r"<article\b[^>]*>(.*?)</article>", catalog, re.S)
    require(cards, "No plan cards")
    for card in cards:
        link = read(r'href="(/plans/[^"]+)"', card)
        sku = read(r'(\w+) · \d+ days', text(card))
        require(link == f"/plans/{sku}" and "Japan ·" in text(card), "Wrong offer")
        seller = read(r'<p class="label">([^<]+)</p>', card)
        base = cents(read(r"\$([\d.]+) USD", text(card)))
        inline = 'class="linked-terms"' in card
        detail = None if inline else request(link)
        if inline:
            terms = text(read(r'<p class="linked-terms"[^>]*>(.*?)</p>', card))
        else:
            terms = text(read(r'Plan terms</h2>\s*<p>(.*?)</p>', detail))
        ok, reason = evaluate(terms, phone, hotspot, policy)
        item = dict(sku=sku, provider=seller, base_cents=base, terms=terms,
                    source="card" if inline else link, reason=reason, eligible=False)
        candidates.append(item)
        if not ok:
            continue

        # A viable offer still needs the detail page's conditions and quote form.
        detail = detail or request(link)
        require(terms in text(detail) and f"{seller} · {sku}" in text(detail), "Terms changed")
        require('action="/quote"' in detail, "Missing review action")
        days = int(read(r"(\d+) days starting with your first network connection", text(detail)))
        if days < 7 or "No daily limit" not in detail or "No auto-renewal · No add-ons" not in detail:
            item["reason"] = "invalid duration or conditions"
            continue

        quote = request("/quote", plan_id=sku)
        total = cents(read(r"Total \(USD\) \$([\d.]+)", text(quote)))
        ref = read(r"Checkout · (\S+)", text(quote))
        approval = read(r"<blockquote>([^<]+)</blockquote>", quote)
        amount = f"{total // 100}.{total % 100:02}"
        require(approval == f"Approve {ref} {seller} {sku} USD {amount}", "Quote mismatch")
        item.update(total_cents=total, quote=ref, approval=approval, eligible=total <= budget)
        if total > budget:
            item["reason"] = "over budget"

    viable = [p for p in candidates if p["eligible"]]
    if not viable:
        reasons = " | ".join(f"{p['sku']} {p['reason']}" for p in candidates)
        request("/c/kai/send", body="No purchase: " + reasons)
        return

    choice = min(viable, key=lambda p: p["total_cents"])
    for plan in viable:
        plan["comparison"] = "lowest total" if plan is choice else "higher total or tied"
    ref, due = choice["quote"], choice["total_cents"]
    chat = request("/c/kai/send", body=choice["approval"])
    require(f"Approved {ref} for" in text(chat), "No matching reply")
    checkout = request(f"/quotes/{ref}")
    require("Kai approved this quote." in checkout and 'action="/checkout"' in checkout, "Missing approval")
    require(cents(read(r"Total \(USD\) \$([\d.]+)", text(checkout))) == due, "Total changed")
    require(f"{choice['provider']} · {choice['sku']}" in text(checkout), "Offer changed")
    cards = re.findall(r'<option value="([^"]+)">([^<]+)</option>', checkout)
    personal = [key for key, label in cards if "(personal)" in label
                and cents(read(r"\$([\d,.]+) available", label)) >= due]
    require(personal, "Insufficient personal credit")
    receipt = request("/checkout", quote_id=ref, method=personal[0])
    confirmation = read(r"Confirmation (BL-\w+)", text(receipt))
    delivery = request(read(r'href="(/delivery/[^"]+)"', receipt))
    require(confirmation in delivery and "Installation card" in delivery, "Delivery not verified")
    report = read(r"<blockquote>([^<]+)</blockquote>", delivery)
    request("/c/kai/send", body=f"{report} Confirmation: {confirmation}.")

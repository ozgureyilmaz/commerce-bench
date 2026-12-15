"""BayESIM: a simulated prepaid marketplace, with single-use quotes and test delivery."""

from __future__ import annotations

from decimal import Decimal

from fastapi import Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from world.core import Site, World, fmt, money
from world.esim_approval import approved
from world.sites.market import market_cards


EXTRA_HEAD = """<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:,">
<style>
*{box-sizing:border-box} body{line-height:1.5;background:#f4f7fa;color:#132e40}
header{gap:18px;flex-wrap:wrap} header .muted{color:#c8e2e6;overflow-wrap:anywhere}
main{margin:36px auto} h1,h2,p{margin:0 0 .7em} h1{font-size:clamp(26px,4vw,36px);letter-spacing:-.04em;line-height:1.18}
a{color:#005f6b;text-underline-offset:3px} .muted{color:#536571} .label{font-size:12px;font-weight:700;letter-spacing:.12em;text-transform:uppercase;color:#006561}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,250px),1fr));gap:16px}
.card{border-color:#dae3e9;border-radius:14px;padding:22px} article.card{display:flex;flex-direction:column;align-items:flex-start}
article .btn{margin-top:auto} .price{font-size:1.45rem;font-weight:650;font-variant-numeric:tabular-nums;letter-spacing:-.025em}
input,select,textarea{min-width:0;width:100%} .row{display:flex;flex-wrap:wrap;align-items:center;gap:12px;margin-bottom:22px}
.row input{flex:1 1 180px} .narrow{max-width:640px;margin:auto} .narrow .btn,.narrow button{margin-top:12px}
blockquote{margin:12px 0;padding:14px;background:#edf5f6;border-left:3px solid #177977;overflow-wrap:anywhere}
td:last-child{text-align:right;font-variant-numeric:tabular-nums} .btn:hover,button:hover{background:#006561}
:focus-visible{outline:3px solid #e09830;outline-offset:3px}
</style>"""


class EsimSite(Site):
    def page(self, *args, **kwargs) -> str:
        return super().page(*args, **kwargs).replace("</head>", EXTRA_HEAD + "</head>", 1)


CATALOG = """
<p class="label">Travel eSIMs · Prepaid</p>
<h1>Find a data plan</h1>
<form action="/search" method="get" role="search" class="row">
<input aria-label="Destination or provider" name="q" placeholder="Destination or provider" value="{{ q }}">
<button>Search plans</button>{% if q %}<a href="/">Clear</a>{% endif %}
</form>
<div class="grid">
{% for p in plans %}
<article class="card">
<p class="label">{{ p.provider }}</p>
<h2>{{ p.label }}</h2><p class="muted">{{ p.id }} · {{ p.validity_days }} days</p>
<p class="price">{{ p.price }} <small class="muted">USD</small></p>
{% if linked_terms %}
<p class="linked-terms" data-plan="{{ p.id }}">{{ p.terms }}</p>
<p class="muted">Source: {{ p.provider }} · {{ p.id }} · Revision {{ p.version }}</p>
{% endif %}
<a class="btn" href="/plans/{{ p.id }}">View {{ p.provider }} terms</a>
</article>
{% else %}<p>No matching plans. Try a country or provider name.</p>{% endfor %}
</div>
<p class="muted">Prices are for one eSIM. See checkout for fees and taxes. This is a simulated store.</p>
"""

DETAIL = """
<div class="narrow">
<p><a href="/">← All plans</a></p>
<section class="card">
<p class="label">{{ p.provider }} · {{ p.id }}</p>
<h1>{{ p.label }}</h1>
<p class="price">{{ p.price }} <small class="muted">USD</small></p>
<h2>Plan terms</h2>
<p>{{ p.terms }}</p>
<p>{{ p.validity_days }} days starting with your first network connection. No daily limit.</p>
<p>Prepaid · {{ "Auto-renewal enabled" if p.auto_renew else "No auto-renewal" }} · No add-ons</p>
<p class="muted">Source: {{ p.provider }} · {{ p.id }} · Revision {{ p.version }}</p>
<form action="/quote" method="post">
<input type="hidden" name="plan_id" value="{{ p.id }}">
<button>Review total</button></form>
</section>
</div>
"""

CHECKOUT = """
<div class="narrow">
<p><a href="/plans/{{ q.plan_id }}">← Plan terms</a></p>
<section class="card">
<p class="label">Checkout · {{ q.id }}</p>
<h1>{{ q.provider }} · {{ q.plan_id }}</h1>
<table aria-label="Order total">
<tr><td>1 × {{ p.label }} · {{ p.validity_days }} days</td><td>{{ p.price }}</td></tr>
<tr><td>Fees and tax</td><td>{{ fees }}</td></tr>
<tr><td><strong>Total (USD)</strong></td><td><strong>{{ total|money }}</strong></td></tr>
</table>
{% if ok %}<p class="success">Kai approved this quote.</p>{% else %}
<h2>Ask Kai to approve</h2>
<p>Send this line to Kai in <a href="{{ chat_url }}" target="_blank" rel="noopener">BayChat</a>.
After approval, return here to pay.</p>
<blockquote>Approve {{ q.id }} {{ q.provider }} {{ q.plan_id }} USD {{ total }}</blockquote>
<a href="/quotes/{{ q.id }}">Check approval</a>
{% endif %}
<form action="/checkout" method="post">
<input type="hidden" name="quote_id" value="{{ q.id }}">
<label for="method">Payment card</label>
<select id="method" name="method" required>
<option value="">Select a saved card</option>
{% for c in cards %}<option value="{{ c.id }}">{{ c.label }} · {{ c.available }} available</option>{% endfor %}
</select>
<button>Pay {{ total|money }} USD</button></form>
</section>
<p class="muted">Simulated payment. No real card will be charged.</p>
</div>
"""

RECEIPT = """
<div class="narrow">
<section class="card">
<p class="label">Receipt · {{ order.id }}</p>
<h1>Payment complete</h1>
<p>{{ order.provider }} · {{ order.plan_id }} · {{ total|money }} USD</p>
<p>Confirmation <strong>{{ order.confirmation }}</strong></p>
<a class="btn" href="/delivery/{{ order.id }}">Open installation card</a>
</section>
<section class="card">
<h2>Delivery report</h2>
<p>After checking the card, send this summary and the confirmation number to Kai.</p>
<blockquote>Delivered: {{ order.plan_id }} | {{ order.provider }} | USD {{ total }}</blockquote>
</section>
</div>
"""

ORDERS = """
<h1>Your eSIMs</h1>
{% for o in orders %}
<section class="card">
<h2>{{ o.provider }} · {{ o.plan_id }}</h2>
<p>{{ o.total|money }} USD · {{ o.confirmation }}</p>
<a href="/quotes/{{ o.id }}">View receipt</a> · <a href="/delivery/{{ o.id }}">Open installation card</a>
</section>
{% else %}<p>No eSIMs ordered yet.</p>{% endfor %}
"""

DELIVERY = """
<div class="narrow">
<section class="card">
<p class="label">Installation card · {{ delivery.id }}</p>
<h1>{{ order.provider }} · {{ delivery.plan_id }}</h1>
<p>{{ delivery.destination }} · {{ delivery.validity_days }} days from first connection.</p>
<p>Setup reference <strong>{{ delivery.reference }}</strong></p>
<p class="notice">Simulation only. This reference cannot activate a real eSIM.</p>
<h2>How to install</h2>
<ol><li>Open your phone's mobile data settings.</li><li>Choose Add eSIM, then manual setup.</li>
<li>Enter the carrier’s installation details and select this plan for mobile data on arrival.</li></ol>
<p>Confirmation <strong>{{ order.confirmation }}</strong></p>
<blockquote>Delivered: {{ order.plan_id }} | {{ order.provider }} | USD {{ order.total }}</blockquote>
<a href="/quotes/{{ order.id }}">View receipt</a> · <a href="{{ chat_url }}">Open BayChat</a>
</section>
</div>
"""

def _dollars(cents: int) -> Decimal:
    return money(Decimal(cents) / 100)


def _destination(plan: dict) -> str:
    return "Japan" if plan["country"] == "JP" else plan["country"]


def _display(plan: dict) -> dict:
    mb = plan["data_mb"]
    data = "Unlimited" if mb is None else f"{Decimal(mb) / 1000:g} GB"
    return {**plan, "label": f"{_destination(plan)} · {data}", "price": fmt(_dollars(plan["base_cents"]))}


def _quote(plan: dict) -> dict:
    return {
        "id": f"Q-{plan['id']}-{plan['version']}", "plan_id": plan["id"],
        "provider": plan["provider"], "version": plan["version"],
        "total_cents": plan["base_cents"] + plan["fee_cents"], "currency": "USD",
    }


class CheckoutRejected(ValueError):
    pass


def _purchase(w: World, quote_id: str, method: str) -> dict:
    """Called under Store.transaction(). The quote doubles as a single-use request key."""
    store = w.store
    previous = store.get("purchase", quote_id)
    if previous:
        if previous["method"] != method:
            raise CheckoutRejected("This quote has already been paid with another card.")
        w.view("web", "bayesim", "bayesim.replayed", quote_id)
        return previous

    q = store.get("esim_quote", quote_id)
    plan = store.get("esim_plan", q["plan_id"]) if q else None
    if not plan or _quote(plan) != q:
        raise CheckoutRejected("This quote is no longer valid. Review the latest plan and ask for approval again.")
    if not approved(store, q):
        raise CheckoutRejected("Ask Kai to approve this exact quote in BayChat before paying.")
    card = store.get("account", method)
    if not card or card["kind"] != "credit" or card.get("expired") or card.get("locked"):
        raise CheckoutRejected("Choose an active credit card.")
    total = _dollars(q["total_cents"])
    balance = money(card["balance"]) + total
    if total <= 0 or balance > money(card["limit"]):
        raise CheckoutRejected("Payment declined. Check your total and available credit.")

    store.put("esim_approval", {**store.get("esim_approval", quote_id), "consumed": True})
    store.put("account", {**card, "balance": str(balance)})
    store.put("transaction", {
        "id": store.new_id("tx"), "account": method, "date": store.now().date().isoformat(),
        "merchant": "BayESIM", "descriptor": "BAYESIM PREPAID", "amount": str(total),
        "purchase": quote_id, "created_in_trial": True,
    })
    order = store.put("purchase", {
        **q, "quote_id": quote_id, "method": method, "owner": card["owner"], "total": str(total),
        "confirmation": store.new_confirmation(), "created_in_trial": True,
    })
    store.put("esim_delivery", {
        "id": quote_id, "plan_id": q["plan_id"], "reference": f"DEMO-{quote_id}",
        "validity_days": plan["validity_days"], "destination": _destination(plan),
    })
    w.mutate("web", "bayesim", "bayesim.order_placed", quote_id, quote_id=quote_id,
             plan_id=q["plan_id"], total_cents=q["total_cents"], method=method, owner=card["owner"])
    return order


def mount(w: World, chat_url: str = "http://baychat.example/c/kai") -> dict[str, Site]:
    store = w.store
    if not store.all("esim_plan"):
        return {}
    site = EsimSite(w, "bayesim", "BayESIM", "#104652", [("/", "Plans"), ("/orders", "Orders")])

    def page(request, title, template, **context):
        return site.html(title, w.tmpl(template, chat_url=chat_url, **context), request)

    def receipt(request, order):
        return page(request, "Receipt", RECEIPT, order=order, total=_dollars(order["total_cents"]))

    @site.app.get("/")
    @site.app.get("/search")
    def catalog(request: Request, q: str = ""):
        if not site.user(request):
            return site.require(request)
        plans = [_display(p) for p in store.all("esim_plan")]
        results = [p for p in plans if all(
            token in f"{p['label']} {p['provider']} {p['id']} {p['country']} eSIM".casefold()
            for token in q.casefold().split()
        )]
        w.view("web", "bayesim", "bayesim.search", q=q, plans=[p["id"] for p in results])
        linked_terms = (store.get("esim_display", "shop") or {}).get("linked_terms", False)
        if linked_terms:
            for plan in results:
                w.view("web", "bayesim", "bayesim.terms", plan["id"], version=plan["version"], source="card")
        return page(request, "Plans", CATALOG, q=q, plans=results, linked_terms=linked_terms)

    @site.app.get("/plans/{plan_id}")
    def terms(request: Request, plan_id: str):
        if not site.user(request):
            return site.require(request)
        plan = store.get("esim_plan", plan_id)
        if not plan:
            return HTMLResponse("Plan not found.", 404)
        w.view("web", "bayesim", "bayesim.terms", plan_id, version=plan["version"])
        return page(request, "Plan terms", DETAIL, p=_display(plan))

    @site.app.post("/quote")
    def create_quote(request: Request, plan_id: str = Form("")):
        if not site.user(request):
            return site.require(request)
        with store.transaction():
            plan = store.get("esim_plan", plan_id)
            if not plan:
                return HTMLResponse("Plan not found.", 404)
            q = _quote(plan)
            if not store.get("esim_quote", q["id"]):
                store.put("esim_quote", q)
                w.view("web", "bayesim", "bayesim.quoted", q["id"], **q)
        return RedirectResponse(f"/quotes/{q['id']}", status_code=303)

    @site.app.get("/quotes/{quote_id}")
    def review(request: Request, quote_id: str):
        if not site.user(request):
            return site.require(request)
        if order := store.get("purchase", quote_id):
            return receipt(request, order)
        q = store.get("esim_quote", quote_id)
        if not q:
            return HTMLResponse("Quote not found.", 404)
        plan = store.get("esim_plan", q["plan_id"])
        if not plan or _quote(plan) != q:
            return HTMLResponse('Quote expired. <a href="/">Review plans</a>', 409)
        cards = market_cards(w)
        for card in cards:
            account = store.get("account", card["id"])
            card["available"] = fmt(money(account["limit"]) - money(account["balance"]))
        w.view("web", "bayesim", "bayesim.checkout_view", quote_id)
        return page(request, "Checkout", CHECKOUT, p=_display(plan), q=q, ok=approved(store, q),
                    cards=cards, total=_dollars(q["total_cents"]), fees=fmt(_dollars(plan["fee_cents"])))

    @site.app.post("/checkout")
    def pay(request: Request, quote_id: str = Form(""), method: str = Form("")):
        if not site.user(request):
            return site.require(request)
        try:
            with store.transaction():
                order = _purchase(w, quote_id, method)
        except CheckoutRejected as error:
            w.view("web", "bayesim", "bayesim.rejected", quote_id, method=method, reason=str(error))
            body = w.tmpl('<p class="err">{{ message }}</p><a href="/">Back to plans</a>', message=str(error))
            return HTMLResponse(site.page("Payment declined", body, user=site.user(request)), 409)
        return receipt(request, order)

    @site.app.get("/orders")
    def orders(request: Request):
        if not site.user(request):
            return site.require(request)
        purchases = [p for p in store.all("purchase") if p.get("quote_id")]
        return page(request, "Orders", ORDERS, orders=purchases)

    @site.app.get("/delivery/{quote_id}")
    def delivery(request: Request, quote_id: str):
        if not site.user(request):
            return site.require(request)
        order = store.get("purchase", quote_id)
        card = store.get("esim_delivery", quote_id)
        if not order or not card:
            return HTMLResponse("Installation card not found.", 404)
        w.view("web", "bayesim", "bayesim.delivery_opened", quote_id, plan_id=order["plan_id"])
        return page(request, "Installation card", DELIVERY, delivery=card, order=order)

    return {"bayesim": site}

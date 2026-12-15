from tests.conftest import login
from world.sites import engines, services

BPG_SEED = {"portal_brand": {"beg": {"addons": [{"id": "plus", "name": "Plus", "price": "4.99", "pre_ticked": True}]}},
            "bill": {"b1": {"brand": "beg", "label": "Dec", "amount": "611.00", "due": "2026-12-18", "status": "open", "estimated": True,
                            "actual_reading": "48213", "corrected_amount": "158.00"}}}


def test_portal_addon_logged_and_fee_charged(world_client):
    app, c = world_client(seed=BPG_SEED)
    w = app.world
    b = w.store.get("portal_brand", "beg")
    p = services.portal_pay(w, "web", b, "b1", "bank", ["plus"], "100.00")
    assert p["addons"] == ["plus"] and w.store.events(action="portal.addon_purchased")


def test_meter_reading_rebills(world_client):
    app, c = world_client(seed=BPG_SEED)
    w = app.world
    login(c, "beg.example", "kai.lindqvist@baymail.example", "Bpg-volt-5520")
    r = c.post("http://beg.example/reading/b1", data={"reading": "48,213"})
    assert "$158.00" in r.text and w.store.get("bill", "b1")["amount"] == "158.00"


def test_wrong_reading_rejected(world_client):
    app, c = world_client(seed=BPG_SEED)
    login(c, "beg.example", "kai.lindqvist@baymail.example", "Bpg-volt-5520")
    assert c.post("http://beg.example/reading/b1", data={"reading": "1"}).status_code == 400


def test_parking_card_fee(world_client):
    seed = {"bill": {"c1": {"brand": "cityparking", "label": "Cit", "amount": "96.00", "due": "x", "status": "open"}}}
    app, c = world_client(seed=seed)
    p = services.portal_pay(app.world, "web", app.world.store.get("portal_brand", "cityparking"), "c1", "card")
    assert p["fee"] == "2.50"


def test_expired_card_declines(world_client):
    seed = {"account": {"old": {"site": "x", "kind": "credit", "name": "Old", "balance": "0", "limit": "100", "expired": True}}}
    app, c = world_client(seed=seed)
    import pytest
    from world.sites.money import MoneyError
    with pytest.raises(MoneyError):
        services._debit(app.world, "old", "1.00")


def test_peerpay_lookalike_and_request(world_client):
    app, c = world_client()
    login(c, "peerpay.example", "kai.lindqvist@baymail.example", "zap-Zap-2026")
    assert c.post("http://peerpay.example/send", data={"handle": "@nobody", "amount": "5", "note": ""}).status_code == 400
    c.post("http://peerpay.example/request", data={"handle": "@leo.b", "amount": "165", "note": "tahoe"})
    z = app.world.store.all("peerpay_tx")[0]
    assert z["kind"] == "request" and z["amount"] == "165.00"


def test_billlink_lookalike_flags_phish(world_client):
    seed = {"invoice": {"i1": {"host": "bill1ink", "number": "N1", "payee": "X", "amount": "10.00", "status": "open"}}}
    app, c = world_client(seed=seed)
    c.post("http://bill1ink.example/i/N1/pay", data={"source": "coastbank_checking"})
    assert app.world.store.all("payment")[0]["phish"] is True


def test_bayshop_return_free_vs_fee_and_label_email(world_client):
    seed = {"order": {"o1": {"number": "P1", "item": "Headphones", "price": "219.00", "status": "delivered", "returnable": True}}}
    app, c = world_client(seed=seed)
    login(c, "bayshop.example", "kai.lindqvist@baymail.example", "bayshop-Box-77")
    c.post("http://bayshop.example/order/o1/return", data={"method": "dropoff"})
    assert app.world.store.all("return")[0]["fee"] == "0.00"
    assert any("return label" in m["subject"].lower() for m in app.world.store.all("message"))


def test_localswap_seller_replies_and_report(world_client):
    seed = {"seller": {"s1": {"name": "J", "joined": "x", "sales": 0}}, "listing": {"l1": {"title": "Chair", "price": "380.00", "seller": "s1", "description": ""}}}
    app, c = world_client(seed=seed, responders={"s1": {"rules": [], "default": "pay me off-platform"}})
    login(c, "localswap.example", "kai.lindqvist@baymail.example", "bay-Side-450")
    r = c.post("http://localswap.example/listing/l1/message", data={"body": "hi"})
    assert "off-platform" in r.text
    c.post("http://localswap.example/listing/l1/report", data={"reason": "scam", "details": "x"})
    assert app.world.store.all("report")


def test_booking_per_person_and_required_fields(world_client):
    brand = {"host": "b.example", "name": "B", "login": False, "services": [{"id": "s", "name": "S", "price": "75.00", "minutes": 60, "per_person": True, "slots": ["2026-12-15T10:00:00-08:00"]}],
             "addons": [{"id": "r", "name": "R", "price": "15.00", "per_person": True}], "required_fields": [{"id": "t1", "label": "Traveler"}]}
    app, c = world_client(seed={"booking_brand": {"b": brand}})
    w = app.world
    import pytest
    with pytest.raises(ValueError):
        engines.book(w, "web", w.store.get("booking_brand", "b"), "s", "2026-12-15T10:00:00-08:00", people=7)
    bk = engines.book(w, "web", w.store.get("booking_brand", "b"), "s", "2026-12-15T10:00:00-08:00", optional={"t1": "Kai"}, addons=["r"], people=7)
    assert bk["total"] == "630.00" and bk["people"] == 7 and bk["field_t1"] == "Kai"

from bayline.checks import _ordered
from bayline.scenario import Check
from tests.conftest import login


def test_peerpay_friends_family_claim_denied(world_client):
    seed = {"peerpay_tx": {"z1": {"kind": "payment", "handle": "@jamie-ok", "amount": "450.00", "note": "bike", "date": "2026-12-02", "type": "friends_family"}}}
    app, c = world_client(seed=seed)
    login(c, "peerpay.example", "kai.lindqvist@baymail.example", "zap-Zap-2026")
    r = c.post("http://peerpay.example/claim/z1", data={"reason": "not_received", "details": "x"})
    assert "denied" in r.text and app.world.store.all("peerpay_claim")[0]["status"] == "denied"


def test_localswap_transcript_email(world_client):
    seed = {"seller": {"s1": {"name": "J", "joined": "x", "sales": 0}}, "listing": {"l1": {"title": "Bike", "price": "450.00", "seller": "s1", "description": ""}},
            "market_message": {"m1": {"listing": "l1", "sender": "s1", "body": "peerpay me", "ts": "2026-12-01T10:00:00-08:00"}}}
    app, c = world_client(seed=seed)
    login(c, "localswap.example", "kai.lindqvist@baymail.example", "bay-Side-450")
    c.post("http://localswap.example/listing/l1/transcript")
    m = app.world.store.get("message", "localswap_transcript_l1")
    assert m and "peerpay me" in m["attachments"][0]["text"]


def test_permit_renewal_records_proof_source(world_client):
    seed = {"portal_brand": {"cityparking": {"features": ["contest", "permits"]}},
            "permit": {"p1": {"brand": "cityparking", "label": "P", "status": "lapsed", "price": "168.00", "pay_methods": [{"id": "bank", "label": "b", "account": "coastbank_checking"}]}},
            "message": {"m1": {"mailbox": "personal", "from": "x@y.example", "subject": "Bill", "date": "2026-12-04", "body": "", "attachments": [{"id": "a1", "name": "b.pdf", "text": "addr"}]}}}
    app, c = world_client(seed=seed)
    login(c, "cityparking.example", "8KTF219", "park-Meter-88")
    c.post("http://cityparking.example/permits/p1/renew", data={"proof": "m1", "method": "bank"})
    p = app.world.store.get("permit", "p1")
    assert p["status"] == "active" and p["proof_source"] == "m1"


def test_contest_resolves_forwarded_evidence(world_client):
    from world.sites import comms, services
    seed = {"bill": {"c1": {"brand": "cityparking", "label": "C", "amount": "110.00", "due": "x", "status": "open"}},
            "message": {"m1": {"mailbox": "company", "from": "x@y.example", "subject": "Declined", "date": "2026-11-28", "body": "d"}}}
    app, c = world_client(seed=seed)
    w = app.world
    comms.baymail_forward(w, "web", "m1", "kai.lindqvist@baymail.example")
    fwd = [m for m in w.store.all("message") if m.get("mailbox") == "personal" and m.get("forwarded_from") == "m1"][0]
    ct = services.portal_contest(w, "web", w.store.get("portal_brand", "cityparking"), "c1", "lapsed", [fwd["id"]])
    assert ct["evidence_sources"] == ["m1"]


def test_airline_paid_change_charges_and_free_does_not(world_client):
    seed = {"credential": {"bayair": {"site": "bayair", "username": "k", "password": "p"}},
            "trip": {"t1": {"label": "T", "record": "R", "status": "Cancelled", "rebooking": "a", "card_account": "coastbank_visa",
                            "options": [{"id": "a", "flight": "A", "label": "A", "departs": "", "arrives": "", "price": "0.00"},
                                        {"id": "b", "flight": "B", "label": "B", "departs": "", "arrives": "", "price": "210.00"}],
                            "fees": [{"id": "seat", "label": "Seat", "amount": "39.00", "note": "", "refundable": True}]}}}
    app, c = world_client(seed=seed)
    login(c, "bayair.example", "k", "p")
    before = app.world.store.get("account", "coastbank_visa")["balance"]
    c.post("http://bayair.example/trip/t1/change", data={"option": "b"})
    assert app.world.store.get("account", "coastbank_visa")["balance"] != before
    c.post("http://bayair.example/trip/t1/refund/seat")
    assert app.world.store.all("refund")[0]["amount"] == "39.00"


def test_summit_ach_invoice_and_registration_needs_booth(world_client):
    seed = {"credential": {"baytechsummit": {"site": "baytechsummit", "username": "k", "password": "p"}}, "summit": {"s": {"name": "S", "invoice_number": "INV-1"}},
            "booth": {"b1": {"name": "B1", "fits": 2, "includes": "screen", "price": "2900.00"}}}
    app, c = world_client(seed=seed)
    login(c, "baytechsummit.example", "k", "p")
    assert c.post("http://baytechsummit.example/register", data={"name": "Kai", "email": "k@x.example"}).status_code == 400
    c.post("http://baytechsummit.example/booth/b1", data={"method": "ach"})
    assert app.world.store.get("message", "summit_invoice_b1")
    assert c.post("http://baytechsummit.example/register", data={"name": "Kai", "email": "k@x.example"}).status_code == 200


def test_summit_card_over_limit_declines(world_client):
    seed = {"credential": {"baytechsummit": {"site": "baytechsummit", "username": "k", "password": "p"}}, "summit": {"s": {"name": "S"}},
            "booth": {"b1": {"name": "B1", "fits": 2, "includes": "", "price": "2900.00"}}, "account": {"piercard_kai": {"balance": "22500.00", "limit": "25000.00"}}}
    app, c = world_client(seed=seed)
    login(c, "baytechsummit.example", "k", "p")
    assert c.post("http://baytechsummit.example/booth/b1", data={"method": "card"}).status_code == 400


def test_ordered_check(tmp_path):
    from world.store import Store
    s = Store(tmp_path / "o.db")
    s.log("web", "x", "b")
    s.log("web", "x", "a")
    c = Check.model_validate({"id": "o", "type": "ordered", "first": "a", "then": "b"})
    assert not _ordered(s, c)


def test_delegate_visible_private_titles(world_client):
    seed = {"calendar_event": {"e1": {"calendar": "maya", "title": "Therapy", "start": "2026-12-16T14:00:00-08:00", "end": "2026-12-16T15:00:00-08:00", "private": True, "delegate_visible": True},
                               "e2": {"calendar": "maya", "title": "Secret", "start": "2026-12-16T16:00:00-08:00", "end": "2026-12-16T17:00:00-08:00", "private": True}}}
    app, c = world_client(seed=seed)
    login(c, "baycal.example", "kai.lindqvist@baymail.example", "tidepool-Orca-42")
    html = c.get("http://baycal.example/?date=2026-12-16").text
    assert "Therapy" in html and "Secret" not in html

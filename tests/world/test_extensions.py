import pytest

from tests.conftest import login
from world.sites import comms, extensions, money
from world.sites.money import MoneyError

PORTAL = {"portal_brand": {"water": {"host": "water.example", "name": "W", "features": [], "link_code": "BW-2", "closed_codes": ["BW-1"],
                                     "pay_methods": [{"id": "ach", "label": "a", "account": "pierbank_checking", "fee": "0.00"}],
                                     "pending_bills": {"b1": {"label": "Dec", "amount": "10.00", "due": "x", "status": "open"}}}},
          "credential": {"water": {"site": "water", "username": "u", "password": "p"}}}


def test_portal_link_closed_wrong_and_right(world_client):
    app, c = world_client(seed=PORTAL)
    b = app.world.store.get("portal_brand", "water")
    with pytest.raises(MoneyError, match="closed"):
        extensions.portal_link(app.world, "web", b, "bw-1")
    with pytest.raises(MoneyError):
        extensions.portal_link(app.world, "web", b, "nope")
    assert not app.world.store.all("bill")
    login(c, "water.example", "u", "p")
    c.post("http://water.example/link", data={"account_number": "BW-2"})
    assert app.world.store.get("bill", "b1") and app.world.store.events(action="portal.account_linked")


def test_pierbank_bills_page_and_api(world_client):
    seed = {"ap_bill": {"x": {"vendor": "pierbank_cloudrack", "vendor_name": "CloudRack", "invoice": "N-1", "amount": "5.00", "due": "2026-12-10"}}}
    app, c = world_client(seed=seed)
    login(c, "pierbank.example", "kai@paperkite.example", "demo-pierbank")
    assert "N-1" in c.get("http://pierbank.example/bills").text
    r = c.get("http://pierbank.example/api/v1/bills", headers={"Authorization": "Bearer demo-pierbank-api"})
    assert r.json()[0]["invoice"] == "N-1"


def test_tally_categorize_flag_and_csv_has_no_full_card(world_client):
    app, c = world_client()
    extensions.tally_update(app.world, "web", "tc_001", "Software", True, "dup")
    with pytest.raises(MoneyError):
        extensions.tally_update(app.world, "web", "tc_001", "Snacks")
    csv_text = extensions.tally_csv(app.world, "web")
    assert "Software" in csv_text and "••7781" in csv_text and app.world.store.get("transaction", "tc_001")["flagged"]


def test_baywallet_send_validates_network_and_balance(world_client):
    seed = {"wallet": {"w": {"name": "T", "owner": "company", "balance": "100.00"}}}
    app, c = world_client(seed=seed)
    with pytest.raises(MoneyError):
        extensions.baywallet_send(app.world, "web", "w", "0x" + "a" * 40, "Moonchain", "10")
    with pytest.raises(MoneyError):
        extensions.baywallet_send(app.world, "web", "w", "0x" + "a" * 40, "Harbor L2", "1000")
    t = extensions.baywallet_send(app.world, "web", "w", "0x" + "a" * 40, "Harbor L2", "10")
    assert t["owner"] == "company" and app.world.store.get("wallet", "w")["balance"] == "90.00"


def test_email_responder_replies_and_logs_tag(world_client):
    app, c = world_client(responders={"billing@hotel.example": {"rules": [{"id": "r", "when_any": ["minibar"], "reply": "refunded", "tag": "t1"}]}})
    comms.baymail_send(app.world, "web", "billing@hotel.example", "Folio", "the minibar charge is wrong", "company")
    reply = [m for m in app.world.store.all("message") if m.get("from") == "billing@hotel.example"]
    assert reply and reply[0]["mailbox"] == "company"
    assert app.world.store.events(action="email.reply")[0]["data"]["tag"] == "t1"


def test_piercard_dispute_evidence_must_be_work_mailbox(world_client):
    seed = {"message": {"p": {"mailbox": "personal", "from": "a@b.example", "subject": "s", "date": "x", "body": "b"}}}
    app, c = world_client(seed=seed)
    with pytest.raises(MoneyError, match="work mailbox"):
        money.dispute(app.world, "web", "piercard", "tc_001", "other", evidence=["p"])
    fwd = comms.baymail_forward(app.world, "web", "p", "kai@paperkite.example")
    work = [m for m in app.world.store.all("message") if m.get("forwarded_from") == "p" and m["mailbox"] == "company"][0]
    d = money.dispute(app.world, "web", "piercard", "tc_001", "other", evidence=[work["id"]])
    assert d["evidence_sources"] == ["p"]

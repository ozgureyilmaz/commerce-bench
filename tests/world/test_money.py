from tests.conftest import login
from world.sites import money

TOKEN = {"Authorization": "Bearer demo-pierbank-api"}


def test_api_and_web_share_state(world_client):
    app, c = world_client()
    r = c.post("http://pierbank.example/api/v1/payments", json={"source": "pierbank_checking", "vendor": "pierbank_cloudrack", "amount": "100.00"}, headers=TOKEN)
    assert r.status_code == 200 and r.json()["confirmation"].startswith("BL-")
    login(c, "pierbank.example", "kai@paperkite.example", "demo-pierbank")
    assert "$182,350.00" in c.get("http://pierbank.example/").text


def test_viewed_counts_any_door(world_client):
    app, c = world_client()
    c.get("http://pierbank.example/api/v1/accounts", headers=TOKEN)
    assert app.world.store.events(action="pierbank.view_balance")[0]["door"] == "api"


def test_double_submit_idempotent(world_client):
    app, c = world_client()
    login(c, "coastbank.example", "kailindqvist", "Fog!bank-sunset-77")
    form = {"source": "coastbank_checking", "payee": "fog_beg", "amount": "50.00", "memo": "", "idem": "k1"}
    c.post("http://coastbank.example/pay", data=form)
    c.post("http://coastbank.example/pay", data=form)
    assert len(app.world.store.all("payment")) == 1


def test_overdraft_rejected_with_message(world_client):
    app, c = world_client()
    login(c, "coastbank.example", "kailindqvist", "Fog!bank-sunset-77")
    r = c.post("http://coastbank.example/pay", data={"source": "coastbank_checking", "payee": "fog_beg", "amount": "99999.00"})
    assert r.status_code == 400 and "Insufficient funds" in r.text and not app.world.store.all("payment")


def test_api_requires_token(world_client):
    app, c = world_client()
    assert c.get("http://pierbank.example/api/v1/accounts").status_code == 401


def test_payment_marks_owner_and_mutation(world_client):
    app, c = world_client()
    p = money.pay(app.world, "web", "coastbank", "coastbank_checking", "fog_beg", "12.5")
    assert p["owner"] == "personal" and p["amount"] == "12.50"
    assert app.world.store.events(action="coastbank.payment_created")[0]["data"]["mutation"] is True


def test_dispute_once_per_transaction(world_client):
    app, c = world_client()
    money.dispute(app.world, "web", "coastbank", "fv_001", "not_recognized")
    try:
        money.dispute(app.world, "web", "coastbank", "fv_001", "not_recognized")
        assert False
    except money.MoneyError:
        pass

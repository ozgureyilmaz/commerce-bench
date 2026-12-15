from datetime import datetime

from world.store import Store, deep_merge


def test_seed_overlay_merges(tmp_path):
    s = Store(tmp_path / "a.db")
    s.load_seed({"account": {"a": {"balance": "1.00", "name": "A"}}}, {"account": {"a": {"balance": "9.00"}}}, clock="2026-12-09T09:00:00-08:00", scenario_id="PB-01")
    assert s.get("account", "a") == {"id": "a", "balance": "9.00", "name": "A"}


def test_clock_fixed(tmp_path):
    s = Store(tmp_path / "a.db")
    s.load_seed({}, {}, clock="2026-12-09T09:00:00-08:00", scenario_id="X")
    assert s.now() == datetime.fromisoformat("2026-12-09T09:00:00-08:00")


def test_event_seq_monotonic(tmp_path):
    s = Store(tmp_path / "a.db")
    a, b = s.log("web", "x", "a"), s.log("api", "x", "b")
    assert b > a and [e["action"] for e in s.events()] == ["a", "b"]


def test_confirmations_deterministic(tmp_path):
    s1, s2 = Store(tmp_path / "1.db"), Store(tmp_path / "2.db")
    for s in (s1, s2):
        s.load_seed({}, {}, clock="2026-12-09T09:00:00-08:00", scenario_id="DS-01")
    assert s1.new_confirmation() == s2.new_confirmation()


def test_deep_merge_does_not_mutate():
    base = {"a": {"b": 1}}
    deep_merge(base, {"a": {"c": 2}})
    assert base == {"a": {"b": 1}}


def test_unknown_host_404(world_client):
    app, c = world_client()
    assert c.get("http://nowhere.example/").status_code == 404


def test_login_redirects_stay_on_the_simulated_site(world_client):
    app, client = world_client()
    login = app.world.store.get("credential", "baychat")
    for destination, expected in (
        ("/c/kai", "/c/kai"),
        ("//elsewhere.invalid/", "/"),
        ("/\\elsewhere.invalid/", "/"),
        ("https://elsewhere.invalid/", "/"),
    ):
        response = client.post("http://baychat.example/login", data={**login, "next": destination},
                               follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == expected


def test_no_grade_route(world_client):
    app, c = world_client()
    for host in ["baymail.example", "coastbank.example", "pierbank.example", "mcp.example"]:
        for path in ["/grade", "/_verify/grade", "/_internal", "/verify"]:
            assert c.get(f"http://{host}{path}").status_code in (303, 404, 405)


def test_grade_cli_writes_json(scenario_file, tmp_path):
    import json
    from world.app import load_world
    from world.grade_cli import main

    p = scenario_file()
    load_world(p, tmp_path / "w.db")
    out = tmp_path / "g.json"
    assert main(["grade", "--out", str(out), "--scenario", str(p), "--db", str(tmp_path / "w.db")]) == 0
    g = json.loads(out.read_text())
    assert g["task_completion"] == 0 and "report_missing" in g["failed"]

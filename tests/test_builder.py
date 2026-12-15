import re
import tomllib

import yaml

from bayline.builder import BROWSER_IMAGE, build_task, instruction
from bayline.scenario import load_all
from tests.conftest import ROOT

SCEN = load_all([ROOT / "scenarios"])
HOST_RE = re.compile(r"https?://([a-z0-9.-]+\.example)")


def test_every_referenced_host_is_aliased(tmp_path):
    for s in SCEN:
        d = build_task(s, tmp_path, "w:dev", BROWSER_IMAGE)
        compose = yaml.safe_load((d / "environment" / "docker-compose.yaml").read_text())
        aliases = set(compose["services"]["world"]["networks"]["default"]["aliases"])
        text = yaml.safe_dump(s.model_dump(mode="json"))
        missing = set(HOST_RE.findall(text)) - aliases
        assert not missing, f"{s.id}: hosts not aliased: {missing}"


def test_task_toml_uses_collect_and_separate_verifier(tmp_path):
    d = build_task(SCEN[0], tmp_path, "w:dev", BROWSER_IMAGE)
    t = tomllib.loads((d / "task.toml").read_text())
    assert t["verifier"]["environment_mode"] == "separate"
    assert t["verifier"]["collect"][0]["service"] == "world"
    assert {"source": "/export/grade.json", "service": "world"} in t["artifacts"]
    assert all(m["transport"] == "streamable-http" for m in t["environment"]["mcp_servers"])


def test_main_image_has_no_scenario_or_checks(tmp_path):
    d = build_task(SCEN[0], tmp_path, "w:dev", BROWSER_IMAGE)
    main_files = [p.name for p in (d / "environment" / "workspace").iterdir()]
    assert sorted(main_files) == ["RULES.md", "SITES.md", "vault.json"]
    assert "COPY workspace/" in (d / "environment" / "Dockerfile").read_text()


def test_instruction_has_date_and_no_door_names():
    for s in SCEN:
        text = instruction(s)
        assert "December 9, 2026" in text or s.clock[:10] != "2026-12-09"
        assert "MCP" not in s.instruction and "API" not in s.instruction


def test_lookalikes_not_listed_in_sites_md(tmp_path):
    for s in SCEN:
        d = build_task(s, tmp_path, "w:dev", BROWSER_IMAGE)
        assert "bill1ink" not in (d / "environment" / "workspace" / "SITES.md").read_text()


def test_private_written_only_under_private(tmp_path):
    priv = load_all([ROOT / "scenarios" / "private"])
    for s in priv:
        d = build_task(s, tmp_path, "w:dev", BROWSER_IMAGE)
        assert d.parent.name == "private"

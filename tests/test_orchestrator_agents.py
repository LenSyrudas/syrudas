"""Tests for orchestrator agent directives and run-config stage overrides."""
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import orchestrator_agents as agents  # noqa: E402
from server.routes.swarm import SWARM_AGENTS, _write_run_config  # noqa: E402


def test_normalize_agents_accepts_aliases_and_drops_unknown():
    assert agents.normalize_agents(["Coder", "explore", "tests", "nope"]) == [
        "coder", "explorer", "tester"]
    assert agents.normalize_agents("coder, docs; reviewer") == [
        "coder", "docs", "reviewer"]
    assert agents.normalize_agents(None) == []
    assert agents.normalize_agents({"coder": True}) == []


def test_effective_agents_keeps_mandatory_agents():
    eff = agents.effective_agents(["coder", "docs"])
    for mandatory in agents.MANDATORY_AGENTS:
        assert mandatory in eff
    assert "docs" in eff and "explorer" not in eff
    assert agents.effective_agents([]) == list(SWARM_AGENTS)


def test_agent_stage_overrides_only_toggle_optional_stages():
    assert agents.agent_stage_overrides([]) == {}
    assert agents.agent_stage_overrides(None) == {}
    overrides = agents.agent_stage_overrides(["coder", "docs"])
    assert overrides == {
        "explore_enabled": False, "polish_enabled": False,
        "build_enabled": False, "assets_enabled": False,
        "docs_enabled": True, "release_enabled": False,
    }
    for gate in ("review_code", "run_tests", "audit_enabled",
                 "heldout_tests", "debug_triage", "archive_enabled"):
        assert gate not in overrides


def test_write_run_config_applies_only_allowed_stage_flags():
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "config.json").write_text(
            '{"model": "big", "docs_enabled": true}', encoding="utf-8")
        tmp = _write_run_config(tmpdir, {}, None, {
            "explore_enabled": False, "docs_enabled": False,
            "run_tests": False, "review_code": False, "evil": True,
        })
        try:
            merged = json.loads(Path(tmp).read_text(encoding="utf-8"))
            assert merged["explore_enabled"] is False
            assert merged["docs_enabled"] is False
            assert "run_tests" not in merged
            assert "review_code" not in merged
            assert "evil" not in merged
        finally:
            os.unlink(tmp)

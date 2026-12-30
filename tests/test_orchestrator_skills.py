"""Tests for the top-level orchestrator's skill-card prompts."""
import asyncio
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import model_loader, orchestrator  # noqa: E402
from server import orchestrator_memory as memory  # noqa: E402
from server import orchestrator_planning as planning  # noqa: E402
from server import orchestrator_skills as skills_mod  # noqa: E402


def _write_card(root: Path, name: str, heading: str, line: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{name}.md").write_text(
        f"---\nname: {name}\nsource: test\n---\n{heading}\n- {line}\n",
        encoding="utf-8")


def _engine_dir(tmp_path, monkeypatch):
    engine = tmp_path / "engine"
    skills = engine / "skills"
    cards = [
        ("orchestrating-agents", "# Orchestrating Agents",
         "Always write a self-contained brief."),
        ("grill-with-docs", "# Grill With Docs", "Walk the decision tree."),
        ("to-spec", "# To Spec", "Problem Statement, User Stories."),
        ("wayfinder", "# Wayfinder", "Chart decision tickets."),
        ("research", "# Research", "Use primary sources."),
        ("implement-spec", "# Implement Spec", "Work the task graph frontier."),
        ("improve-codebase-architecture", "# Improve Codebase Architecture",
         "Apply the deletion test."),
        ("codebase-design", "# Codebase Design", "Prefer deep modules."),
        ("domain-modeling", "# Domain Modeling", "Use the glossary."),
        ("tdd", "# Test Quality", "Test through public interfaces."),
        ("to-tickets", "# Tracer-Bullet Planning",
         "Each task is a vertical slice."),
        ("code-review", "# Two-Axis Code Review", "Review Standards and Spec."),
        ("diagnosing-bugs", "# Diagnosing Bugs", "Reproduce before fixing."),
    ]
    for name, heading, line in cards:
        _write_card(skills, name, heading, line)
    monkeypatch.setattr(skills_mod, "_swarm_path", lambda: str(engine))
    return skills


def test_skill_blocks_load_for_each_orchestrator_role(tmp_path, monkeypatch):
    _engine_dir(tmp_path, monkeypatch)
    planner = skills_mod.skill_block("planner")
    assert planner.startswith("# Active Skill Cards")
    for heading in ("Orchestrating Agents", "Grill With Docs", "To Spec",
                    "Wayfinder", "Research", "Implement Spec",
                    "Improve Codebase Architecture", "Codebase Design",
                    "Domain Modeling", "Test Quality",
                    "Tracer-Bullet Planning"):
        assert heading in planner, heading
    assert "truncated" not in planner
    assert len(planner) <= skills_mod.DEFAULT_MAX_CHARS
    critic = skills_mod.skill_block("critic")
    assert "Two-Axis Code Review" in critic
    assert "To Spec" in critic and "Orchestrating Agents" in critic
    bug = skills_mod.skill_block("bug")
    assert "Diagnosing Bugs" in bug and "Test Quality" in bug
    assert skills_mod.skill_block("unknown") == ""


def test_loaded_skills_and_apply_logs(tmp_path, monkeypatch, caplog):
    _engine_dir(tmp_path, monkeypatch)
    names = skills_mod.loaded_skills("planner")
    assert "orchestrating-agents" in names and "to-spec" in names
    assert skills_mod.loaded_skills("unknown") == []
    with caplog.at_level("INFO"):
        out = skills_mod.apply_skills("base", "planner")
    assert out.startswith("base\n\n# Active Skill Cards")
    assert "orchestrator-skills" in caplog.text
    assert "role=planner" in caplog.text
    monkeypatch.setenv("SYRUDAS_ORCHESTRATOR_SKILLS", "0")
    assert skills_mod.loaded_skills("planner") == []


def test_skill_block_disabled_missing_and_budget(tmp_path, monkeypatch):
    _engine_dir(tmp_path, monkeypatch)
    monkeypatch.setenv("SYRUDAS_ORCHESTRATOR_SKILLS", "0")
    assert skills_mod.skill_block("planner") == ""
    monkeypatch.delenv("SYRUDAS_ORCHESTRATOR_SKILLS")
    long_skills = tmp_path / "long"
    _write_card(long_skills, "orchestrating-agents", "# Orchestrating Agents",
                "This is a deliberately long card line. " * 20)
    monkeypatch.setenv("SYRUDAS_ORCHESTRATOR_SKILLS_DIR", str(long_skills))
    block = skills_mod.skill_block("planner", max_chars=400)
    assert len(block) <= 400 and "truncated" in block
    monkeypatch.delenv("SYRUDAS_ORCHESTRATOR_SKILLS_DIR")
    monkeypatch.setattr(skills_mod, "_swarm_path",
                        lambda: str(tmp_path / "nope"))
    assert skills_mod.skill_block("planner") == ""
    assert skills_mod.apply_skills("base", "planner") == "base"


class _FakeResponse:
    def __init__(self, content: str):
        self._content = content

    def raise_for_status(self):
        pass

    def json(self):
        return {"choices": [{"message": {"content": self._content}}]}


class _FakeClient:
    captured: list = []
    reply: str = ""

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json=None):
        _FakeClient.captured.append(json)
        return _FakeResponse(_FakeClient.reply)


def _patch_httpx(monkeypatch):
    _FakeClient.captured = []
    monkeypatch.setattr(planning.httpx, "AsyncClient", _FakeClient)
    monkeypatch.setattr(planning.httpx, "Timeout", lambda *a, **k: None)


def test_plan_tasks_prompt_includes_skill_cards(tmp_path, monkeypatch):
    _engine_dir(tmp_path, monkeypatch)
    monkeypatch.setattr(orchestrator, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(model_loader, "_loader_dir", lambda: tmp_path)
    monkeypatch.setattr(model_loader, "_loader_port", lambda _d: 9999)

    async def fake_ids(port):
        return set()

    async def no_critique(*a, **k):
        return None

    async def no_sessions(ws, limit=5):
        return []

    monkeypatch.setattr(orchestrator, "_loader_model_ids", fake_ids)
    monkeypatch.setattr(planning, "_prior_sessions", no_sessions)
    monkeypatch.setattr(planning, "_critique_plan", no_critique)
    _patch_httpx(monkeypatch)
    plan = {"summary": "one", "tasks": [{
        "id": "t1", "title": "Build", "workspace": str(tmp_path),
        "profile_id": "forge", "task": "build it", "depends_on": []}]}
    _FakeClient.reply = json.dumps(plan)
    profiles = planning._profiles()
    forge = planning.choose_profile("x", "forge")
    result = asyncio.run(planning.plan_tasks(
        "build it", str(tmp_path), profiles, forge, model="codestral"))
    assert result and "build it" in result["tasks"][0]["task"]
    assert "Acceptance criteria:" in result["tasks"][0]["task"]
    system = _FakeClient.captured[0]["messages"][0]["content"]
    assert "# Active Skill Cards" in system
    for heading in ("Orchestrating Agents", "Grill With Docs", "To Spec",
                    "Wayfinder", "Research", "Implement Spec",
                    "Improve Codebase Architecture", "Codebase Design",
                    "Domain Modeling", "Test Quality"):
        assert heading in system, heading
    assert "You command the codex-agent swarm's specialist agents" in system


def test_critique_plan_prompt_includes_skill_cards(tmp_path, monkeypatch):
    _engine_dir(tmp_path, monkeypatch)
    monkeypatch.setattr(orchestrator, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(model_loader, "_loader_dir", lambda: tmp_path)
    monkeypatch.setattr(model_loader, "_loader_port", lambda _d: 9999)

    async def no_sessions(ws, limit=5):
        return []

    monkeypatch.setattr(planning, "_prior_sessions", no_sessions)
    _patch_httpx(monkeypatch)
    planned = {"summary": "one", "tasks": [{
        "id": "t1", "title": "Build", "workspace": str(tmp_path),
        "profile_id": "forge", "task": "build it", "depends_on": []}]}
    _FakeClient.reply = json.dumps(planned)
    profiles = planning._profiles()
    forge = planning.choose_profile("x", "forge")
    result = asyncio.run(planning._critique_plan(
        "build it", str(tmp_path), profiles, forge, planned, "codestral"))
    assert result and result["tasks"]
    system = _FakeClient.captured[0]["messages"][0]["content"]
    assert "# Active Skill Cards" in system
    assert "Two-Axis Code Review" in system
    assert "To Spec" in system
    assert "Check that every task brief names the swarm agents" in system


def test_regression_test_prompt_includes_skill_cards(tmp_path, monkeypatch):
    _engine_dir(tmp_path, monkeypatch)
    monkeypatch.setattr(model_loader, "_loader_dir", lambda: tmp_path)
    monkeypatch.setattr(model_loader, "_loader_port", lambda _d: 9999)
    _patch_httpx(monkeypatch)
    _FakeClient.reply = json.dumps({"files": [{
        "path": "tests/test_regression_x.py",
        "content": ("import unittest\n\n\nclass T(unittest.TestCase):\n"
                    "    def test_x(self):\n        self.assertTrue(True)\n")}]})
    ws = tmp_path / "proj"
    ws.mkdir()
    (ws / "app.py").write_text("def main():\n    return 1\n", encoding="utf-8")
    out = asyncio.run(memory._generate_regression_test(
        str(ws), "crash", model="codestral"))
    assert out == "tests/test_regression_x.py"
    system = _FakeClient.captured[0]["messages"][0]["content"]
    assert "# Active Skill Cards" in system
    assert "Diagnosing Bugs" in system
    assert "Test Quality" in system

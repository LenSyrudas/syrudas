"""Tests for the top-level orchestrator (goal -> child runs -> retry)."""
import asyncio
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import orchestrator  # noqa: E402


def test_resolve_project_workspace_creates_named_and_path_projects(tmp_path, monkeypatch):
    monkeypatch.setattr(orchestrator, "DATA_DIR", tmp_path)
    named = orchestrator.resolve_project_workspace("Cube Game")
    assert Path(named) == (tmp_path / "projects" / "Cube-Game").resolve()
    assert Path(named).is_dir()
    explicit = tmp_path / "custom" / "app"
    assert orchestrator.resolve_project_workspace(str(explicit)) == str(explicit.resolve())
    assert explicit.is_dir()
    override = tmp_path / "override"
    assert orchestrator.resolve_project_workspace("ignored", str(override)) == str(override)
    assert orchestrator.resolve_project_workspace("") == ""


def test_preview_project_workspace_does_not_create_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(orchestrator, "DATA_DIR", tmp_path)
    info = orchestrator.preview_project_workspace("My App")
    expected = (tmp_path / "projects" / "My-App").resolve()
    assert info == {"workspace": str(expected), "exists": False, "is_new": True,
                    "entries": 0, "is_empty": False}
    assert not expected.exists()


def test_retry_requeues_failed_tasks(monkeypatch):
    store = {"o1": {
        "id": "o1", "goal": "g", "workspace": "W", "profile_id": "forge",
        "status": "failed", "error": "bad", "attempts": 2, "run_ids": ["r1"],
        "plan": {"tasks": [
            {"id": "t1", "title": "done", "status": "success", "attempts": 1,
             "run_id": "r1", "task": "done"},
            {"id": "t2", "title": "failed", "status": "failed", "attempts": 2,
             "run_id": "r2", "task": "followup", "original_task": "orig",
             "error": "boom"},
        ]},
    }}

    async def get(sid):
        return store.get(sid)

    async def update(sid, **fields):
        store[sid].update(fields)

    async def fake_loop(sid):
        return None

    async def fake_sleep(_):
        return None

    monkeypatch.setattr(orchestrator.db, "get_orchestrator_run", get)
    monkeypatch.setattr(orchestrator.db, "update_orchestrator_run", update)
    monkeypatch.setattr(orchestrator, "_plan_loop", fake_loop)
    monkeypatch.setattr(orchestrator.asyncio, "sleep", fake_sleep)
    asyncio.run(orchestrator.retry("o1"))
    orchestrator._TASKS.pop("o1", None)
    tasks = store["o1"]["plan"]["tasks"]
    assert tasks[0]["status"] == "success"
    assert tasks[1]["status"] == "pending"
    assert tasks[1]["task"] == "orig"
    assert tasks[1]["error"] == ""
    assert store["o1"]["status"] == "running"
    assert store["o1"]["attempts"] == 0


def test_launch_requires_project_and_starts_decomposed_plan(tmp_path, monkeypatch):
    captured = {}

    async def fake_start(goal, workspace, profile_id, agent_models,
                        coder_models, decompose, planner_model,
                        plan_override=None):
        captured.update({
            "goal": goal, "workspace": workspace, "decompose": decompose,
            "plan_override": plan_override,
        })
        return {"id": "o1", "workspace": workspace}

    monkeypatch.setattr(orchestrator, "start", fake_start)
    try:
        asyncio.run(orchestrator.launch("build the game", project=""))
    except Exception as exc:
        assert "project folder or name" in str(exc)
    else:
        raise AssertionError("launch should require a project")
    project = tmp_path / "my-game"
    got = asyncio.run(orchestrator.launch("build the game", project=str(project)))
    assert got["workspace"] == str(project.resolve())
    assert project.is_dir()
    assert captured["goal"] == "build the game"
    assert captured["decompose"] is True
    assert captured["plan_override"] is None


def test_escalation_rotates_coder_or_switches_profile():
    profiles = orchestrator._profiles()
    task = {"profile_id": "forge", "coder_models": ["a", "b"],
            "agent_models": {"coder": "a"}}
    assert "rotated" in orchestrator._escalate_config(task, profiles)
    assert task["coder_models"] == ["b", "a"]
    assert task["agent_models"]["coder"] == "b"
    task2 = {"profile_id": "forge", "coder_models": ["only"],
             "agent_models": {}}
    assert "heavy-coding" in orchestrator._escalate_config(task2, profiles)
    assert task2["profile_id"] == "heavy-coding"


def test_plan_loop_escalates_on_repeated_identical_failure(monkeypatch):
    store = {"orch1": {
        "id": "orch1", "goal": "g", "workspace": "W", "profile_id": "forge",
        "status": "running", "error": "", "attempts": 0, "run_ids": ["r1"],
        "current_run_id": "r1",
        "plan": {"started_at": 0, "tasks": [{
            "id": "t1", "title": "A", "workspace": "W",
            "profile_id": "forge", "task": "do A", "original_task": "do A",
            "depends_on": [], "status": "running", "run_id": "r1",
            "attempts": 1, "error": "", "agent_models": {"coder": "a"},
            "coder_models": ["a", "b"]}]},
    }}
    started = []
    ids = iter(["r2", "r3"])

    async def get(sid):
        return store.get(sid)

    async def update(sid, **fields):
        store[sid].update(fields)

    async def get_swarm_run(rid):
        if rid == "r3":
            return {"id": rid, "status": "success", "error_summary": ""}
        return {"id": rid, "status": "failed", "error_summary": "boom",
                "events": ""}

    async def fake_start(message, workspace, agent_models, coder_models):
        started.append(message)
        return {"id": next(ids)}, None

    async def fake_sleep(_):
        return None

    monkeypatch.setattr(orchestrator.db, "get_orchestrator_run", get)
    monkeypatch.setattr(orchestrator.db, "update_orchestrator_run", update)
    monkeypatch.setattr(orchestrator.db, "get_swarm_run", get_swarm_run)
    monkeypatch.setattr(orchestrator, "start_swarm_run", fake_start)
    monkeypatch.setattr(orchestrator, "_active_run_in_workspace", lambda ws: False)
    monkeypatch.setattr(orchestrator.asyncio, "sleep", fake_sleep)

    asyncio.run(orchestrator._plan_loop("orch1"))
    assert store["orch1"]["status"] == "success"
    assert len(started) == 2
    assert "STUCK ESCALATION" in started[1]
    assert "rotated coder model to b" in started[1]
    assert store["orch1"]["plan"]["tasks"][0]["coder_models"] == ["b", "a"]


def test_report_bug_records_memory_lessons_and_starts_fix(tmp_path, monkeypatch):
    monkeypatch.setattr(orchestrator, "DATA_DIR", tmp_path)

    async def fake_start(goal, workspace=None, **kwargs):
        return {"id": "o1", "goal": goal, "workspace": workspace,
                "status": "running", "attempts": 0, "run_ids": [],
                "current_run_id": None, "plan": {"tasks": []}}

    async def fake_gen(ws, desc, model=None):
        return "tests/test_regression_x.py"

    monkeypatch.setattr(orchestrator, "start", fake_start)
    monkeypatch.setattr(orchestrator, "_generate_regression_test", fake_gen)
    ws = tmp_path / "proj"
    ws.mkdir()
    res = asyncio.run(orchestrator.report_bug(str(ws), "crash on save"))
    assert res["regression_test"] == "tests/test_regression_x.py"
    assert "crash on save" in (ws / "PROJECT.md").read_text(encoding="utf-8")
    assert "bug-report: crash on save" in orchestrator._global_lessons_text()
    assert "crash on save" in res["session"]["goal"]


def test_adapt_plan_after_audit_adds_followups():
    plan = {"profile_id": "forge", "workspace": "W", "tasks": [
        {"id": "t1", "title": "A", "workspace": "W", "profile_id": "forge",
         "task": "a", "original_task": "a", "depends_on": [],
         "agents": ["coder", "docs"],
         "status": "running", "run_id": "r1", "attempts": 1, "error": "",
         "agent_models": {}, "coder_models": []},
        {"id": "t2", "title": "B", "workspace": "W", "profile_id": "forge",
         "task": "b", "original_task": "b", "depends_on": ["t1"],
         "status": "pending", "run_id": None, "attempts": 0, "error": "",
         "agent_models": {}, "coder_models": []},
    ]}
    summary = ("Audit failed: missing foo [high] implement foo; "
               "[critical] held-out test failed")
    ids = orchestrator._adapt_plan_after_audit(plan, plan["tasks"][0], summary)
    assert ids
    assert plan["tasks"][0]["status"] == "success"
    follow = [t for t in plan["tasks"] if t["id"] in ids]
    assert all(t["status"] == "pending" and t["depends_on"] == ["t1"]
               for t in follow)
    assert all(t["agents"] == ["coder", "docs"] for t in follow)
    assert all(fid in plan["tasks"][1]["depends_on"] for fid in ids)
    assert any("implement foo" in t["task"] for t in follow)


def test_skill_evolution_env_mirrors_source_skills(tmp_path, monkeypatch):
    from server import orchestrator_memory as memory

    monkeypatch.setattr(orchestrator, "DATA_DIR", tmp_path / "data")
    engine = tmp_path / "engine"
    (engine / "skills").mkdir(parents=True)
    source = tmp_path / "source"
    (source / "skills").mkdir(parents=True)
    monkeypatch.setenv("SYRUDAS_ENGINE_SOURCE", str(source))
    env = memory._skill_evolution_env(str(engine))
    assert env["SYRUDAS_SKILLS_MIRROR_DIR"] == str(source / "skills")
    monkeypatch.setenv("SYRUDAS_ENGINE_SOURCE", str(engine))
    env2 = memory._skill_evolution_env(str(engine))
    assert "SYRUDAS_SKILLS_MIRROR_DIR" not in env2


def test_audit_findings_never_use_audit_summary_prose():
    truncated = ("Audit failed: The run is done as all acceptance criteria "
                 "have been verified with passing evidence.")
    findings = orchestrator._audit_findings_from_error(truncated)
    assert findings == ["Audit rejected the run; resolve the auditor "
                        "findings and re-verify the acceptance criteria"]
    heldout = ("Audit failed: The run is done as all acceptance criteria... "
               "[critical] Held-out acceptance tests failed; [critical] "
               "Held-out acceptance tests failed:\nERROR: test_done "
               "(test_acceptance.TestAcceptance.test_done)\n"
               "AssertionError: '' != 'done'\n")
    findings2 = orchestrator._audit_findings_from_error(heldout)
    assert len(findings2) == 1
    assert findings2[0].startswith("Held-out acceptance tests failed")
    assert "test_done" in findings2[0]
    assert "The run is done" not in findings2[0]
    mixed = ("Audit failed: [low] rename list method; "
             "[critical] Held-out acceptance tests failed; "
             "[critical] Held-out acceptance tests failed")
    findings3 = orchestrator._audit_findings_from_error(mixed)
    assert findings3[0].startswith("Held-out acceptance tests failed")


def test_adapt_plan_after_audit_stops_after_two_followup_levels():
    plan = {"profile_id": "forge", "workspace": "W", "tasks": [{
        "id": "t1f1f1", "title": "A", "workspace": "W",
        "profile_id": "forge", "task": "a", "original_task": "a",
        "depends_on": [], "status": "running", "run_id": "r1",
        "attempts": 1, "error": "", "agent_models": {},
        "coder_models": [], "followup_depth": 2}]}
    summary = "Audit failed: [critical] Held-out acceptance tests failed"
    assert orchestrator._adapt_plan_after_audit(
        plan, plan["tasks"][0], summary) == []


def test_snapshot_diff_and_restore_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(orchestrator, "DATA_DIR", tmp_path / "data")
    ws = tmp_path / "proj"
    (ws / "sub").mkdir(parents=True)
    (ws / "a.txt").write_text("one", encoding="utf-8")
    (ws / "sub" / "b.txt").write_text("two", encoding="utf-8")
    snap = orchestrator._snapshot_workspace(str(ws), "s1", "t1", 1)
    assert snap and snap.is_dir()
    (ws / "a.txt").write_text("changed", encoding="utf-8")
    (ws / "new.txt").write_text("new", encoding="utf-8")
    (ws / "sub" / "b.txt").unlink()
    diff = orchestrator._workspace_diff(snap, str(ws), "s1", "t1", 1)
    assert "new.txt" in diff["added"]
    assert "a.txt" in diff["modified"]
    assert "sub/b.txt" in diff["deleted"]
    orchestrator._restore_workspace(snap, str(ws))
    assert (ws / "a.txt").read_text(encoding="utf-8") == "one"
    assert (ws / "sub" / "b.txt").read_text(encoding="utf-8") == "two"
    assert not (ws / "new.txt").exists()


def test_snapshot_skips_binary_assets_and_case_insensitive_build_dirs(
        tmp_path, monkeypatch):
    monkeypatch.setattr(orchestrator, "DATA_DIR", tmp_path / "data")
    ws = tmp_path / "game"
    (ws / "Dist").mkdir(parents=True)
    (ws / "unreal_project" / "Intermediate").mkdir(parents=True)
    (ws / "unreal_project" / "Content").mkdir(parents=True)
    (ws / "Dist" / "huge.zip").write_bytes(b"x" * 100)
    (ws / "unreal_project" / "Intermediate" / "obj.obj").write_bytes(b"x")
    (ws / "unreal_project" / "Content" / "map.uasset").write_bytes(b"x")
    (ws / "main.py").write_text("print(1)\n", encoding="utf-8")
    (ws / "README.md").write_text("# Game\n", encoding="utf-8")
    snap = orchestrator._snapshot_workspace(str(ws), "s1", "t1", 1)
    assert snap and (snap / "main.py").is_file()
    assert (snap / "README.md").is_file()
    assert not (snap / "Dist").exists()
    assert not (snap / "unreal_project" / "Intermediate").exists()
    assert not (snap / "unreal_project" / "Content").exists()
    # Diff is source-only too (binary assets never enter the snapshot).
    diff = orchestrator._workspace_diff(snap, str(ws), "s1", "t1", 1)
    assert diff == {"added": [], "modified": [], "deleted": []}


def test_preflight_fails_when_node_missing(tmp_path, monkeypatch):
    (tmp_path / "package.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(orchestrator.shutil, "which", lambda name: None)
    report = orchestrator.preflight_project(str(tmp_path), "build web app")
    assert not report["ok"]
    assert "node" in report["missing"] and "npm" in report["missing"]


def test_plan_loop_blocks_after_repeated_escalations(monkeypatch):
    store = {"orch1": {
        "id": "orch1", "goal": "g", "workspace": "W", "profile_id": "forge",
        "status": "running", "error": "", "attempts": 3, "run_ids": ["r1"],
        "current_run_id": "r1",
        "plan": {"started_at": 0, "tasks": [{
            "id": "t1", "title": "A", "workspace": "W",
            "profile_id": "forge", "task": "do A", "original_task": "do A",
            "depends_on": [], "status": "running", "run_id": "r1",
            "attempts": 1, "error": "", "agent_models": {"coder": "a"},
            "coder_models": ["a", "b"], "escalations": 3,
            "stuck_count": 1, "last_error_sig": "no-diff:boom",
            "error_history": ["no-diff:boom"]}]},
    }}

    async def get(sid):
        return store.get(sid)

    async def update(sid, **fields):
        store[sid].update(fields)

    async def get_swarm_run(rid):
        return {"id": rid, "status": "failed", "error_summary": "boom",
                "events": ""}

    monkeypatch.setattr(orchestrator.db, "get_orchestrator_run", get)
    monkeypatch.setattr(orchestrator.db, "update_orchestrator_run", update)
    monkeypatch.setattr(orchestrator.db, "get_swarm_run", get_swarm_run)
    monkeypatch.setattr(orchestrator, "_record_retro", lambda *a, **k: None)

    asyncio.run(orchestrator._plan_loop("orch1"))
    assert store["orch1"]["status"] == "blocked"
    assert "3 escalations" in store["orch1"]["error"]
    task = store["orch1"]["plan"]["tasks"][0]
    assert task["status"] == "failed"
    assert task["run_id"] is None
    assert "blocked" in task["error"]
    assert store["orch1"]["current_run_id"] is None


def test_record_retro_writes_global_lessons(tmp_path, monkeypatch):
    monkeypatch.setattr(orchestrator, "DATA_DIR", tmp_path)
    orchestrator._record_retro("build app", "failed", "boom", 3)
    text = orchestrator._global_lessons_text()
    assert "failed: build app" in text and "boom" in text
    assert "attempts: 3" in text


def test_resolve_planner_model_follows_profile_with_env_override(monkeypatch):
    monkeypatch.delenv("SYRUDAS_ORCHESTRATOR_MODEL", raising=False)
    by_id = {p["id"]: p for p in orchestrator._profiles()}
    assert orchestrator.resolve_planner_model(by_id["everyday"]) == "qwen/qwen3.8-27b"
    assert orchestrator.resolve_planner_model(by_id["reasoning"]) == "gpt-oss-20b"
    assert orchestrator.resolve_planner_model(by_id["heavy-coding"]) == "qwen3-coder-next"
    assert orchestrator.resolve_planner_model(by_id["forge"]) == "codestral"
    assert orchestrator.resolve_planner_model(by_id["everyday"], "custom") == "custom"
    monkeypatch.setenv("SYRUDAS_ORCHESTRATOR_MODEL", "env-model")
    assert orchestrator.resolve_planner_model(by_id["everyday"]) == "env-model"
    assert orchestrator.resolve_planner_model(by_id["everyday"], "custom") == "custom"


def test_preview_with_explicit_profile_offers_only_that_profile(monkeypatch):
    captured = {}

    async def fake_plan(goal, workspace, profiles, default_profile, model=None):
        captured["profiles"] = [p["id"] for p in profiles]
        return {"summary": "one", "tasks": [{
            "id": "t1", "title": "Build", "workspace": workspace or "W",
            "profile_id": "forge", "task": "build it", "depends_on": [],
            "status": "pending", "run_id": None, "attempts": 0, "error": "",
            "agent_models": {}, "coder_models": []}]}

    monkeypatch.setattr(orchestrator, "plan_tasks", fake_plan)
    asyncio.run(orchestrator.preview("build x", "W", "forge"))
    assert captured["profiles"] == ["forge"]


def test_explicit_model_overrides_apply_to_planned_tasks():
    planned = {"tasks": [{
        "id": "t1",
        "agent_models": {"coder": "profile-coder", "reviewer": "profile-rev"},
        "coder_models": ["profile-coder", "profile-extra"],
    }]}
    out = orchestrator._apply_model_overrides(
        planned, {"coder": "pinned"}, ["pinned"])
    task = out["tasks"][0]
    assert task["agent_models"]["coder"] == "pinned"
    assert task["agent_models"]["reviewer"] == "profile-rev"
    assert task["coder_models"] == ["pinned"]


def test_preview_honors_explicit_model_overrides(monkeypatch):
    async def fake_plan(goal, workspace, profiles, default_profile, model=None):
        return {"summary": "one", "tasks": [{
            "id": "t1", "title": "Build", "workspace": workspace or "W",
            "profile_id": "forge", "task": "build it", "depends_on": [],
            "status": "pending", "run_id": None, "attempts": 0, "error": "",
            "agent_models": {"coder": "profile-coder"},
            "coder_models": ["profile-coder", "profile-extra"]}]}

    monkeypatch.setattr(orchestrator, "plan_tasks", fake_plan)
    out = asyncio.run(orchestrator.preview(
        "build x", "W", "forge", agent_models={"coder": "pinned"},
        coder_models=["pinned"]))
    task = out["tasks"][0]
    assert task["agent_models"]["coder"] == "pinned"
    assert task["coder_models"] == ["pinned"]


def test_collapse_small_same_workspace_plan_to_one_task(tmp_path):
    from server import orchestrator_planning as planning

    forge = planning.choose_profile("x", "forge")
    planned = {"summary": "chain", "tasks": [
        {"id": "t1", "title": "Spec", "workspace": str(tmp_path),
         "profile_id": "forge", "task": "write spec", "depends_on": []},
        {"id": "t2", "title": "Implement", "workspace": str(tmp_path),
         "profile_id": "forge", "task": "implement", "depends_on": ["t1"]},
    ]}
    goal = "Build a Python CLI todo app with add, list, done, delete, JSON persistence, and tests."
    collapsed = planning._collapse_small_plan(goal, planned, forge)
    assert len(collapsed["tasks"]) == 1
    task = collapsed["tasks"][0]
    assert task["profile_id"] == "forge"
    assert f"Original goal: {goal}" in task["task"]
    assert "Acceptance criteria:" in task["task"]
    # A large goal keeps a real multi-component plan.
    big_goal = " ".join(["word"] * 40)
    assert len(planning._collapse_small_plan(
        big_goal, planned, forge)["tasks"]) == 2
    # A long single-workspace process chain (investigate -> run test ->
    # analyze -> fix -> verify) collapses: the engine already runs that loop.
    process_plan = {"summary": "chain", "tasks": [
        {"id": "t1", "title": "Investigate and fix reported failures",
         "workspace": str(tmp_path), "profile_id": "forge",
         "task": "investigate", "depends_on": []},
        {"id": "t2", "title": "Run failing test before making changes",
         "workspace": str(tmp_path), "profile_id": "forge",
         "task": "run test", "depends_on": ["t1"]},
        {"id": "t3", "title": "Analyze test failure",
         "workspace": str(tmp_path), "profile_id": "forge",
         "task": "analyze", "depends_on": ["t2"]},
        {"id": "t4", "title": "Fix root cause",
         "workspace": str(tmp_path), "profile_id": "forge",
         "task": "fix", "depends_on": ["t3"]},
        {"id": "t5", "title": "Verify rebuild",
         "workspace": str(tmp_path), "profile_id": "forge",
         "task": "verify", "depends_on": ["t4"]},
    ]}
    collapsed_chain = planning._collapse_small_plan(
        big_goal, process_plan, forge)
    assert len(collapsed_chain["tasks"]) == 1
    for title in ("Run game rebuild", "Fix real failures",
                  "Run failing test before making changes",
                  "Run the game and identify failures",
                  "Fix the root causes of reported failures",
                  "Ensure each test covers a unique scenario or edge case",
                  "Avoid magic numbers in tests",
                  "Clean up after each test",
                  "Identify and fix root causes of failures",
                  "Write failing test for the root cause"):
        assert planning._is_process_task({"title": title}), title


def test_choose_profile_keywords_and_validation():
    assert orchestrator.choose_profile("fix the NPC contract")["id"] == "forge"
    assert orchestrator.choose_profile("heavy full repo rewrite")["id"] == "heavy-coding"
    assert orchestrator.choose_profile("design the architecture")["id"] == "reasoning"
    try:
        orchestrator.choose_profile("x", "nope")
    except Exception as exc:
        assert "Unknown swarm profile" in str(exc)
    else:
        raise AssertionError("unknown profile should raise")


def test_followup_message_carries_status_and_summary():
    msg = orchestrator._followup_message("build the game", "failed", "engine tools failed")
    assert "failed" in msg
    assert "engine tools failed" in msg
    assert "build the game" in msg


def test_start_creates_session_and_first_run(monkeypatch):
    store = {}

    async def create(goal, workspace, profile_id, plan):
        row = {
            "id": "orch1", "goal": goal, "workspace": workspace,
            "profile_id": profile_id, "status": "running", "error": "",
            "plan": plan, "current_run_id": None, "run_ids": [],
            "attempts": 0, "created_at": "now", "updated_at": "now",
        }
        store["orch1"] = row
        return dict(row)

    async def update(sid, **fields):
        store[sid].update(fields)

    async def get(sid):
        row = store.get(sid)
        return dict(row) if row else None

    async def no_runs():
        return []

    async def fake_start(message, workspace, agent_models, coder_models):
        assert message == "fix the build"
        assert workspace == "W"
        assert agent_models and coder_models
        return {"id": "run1", "workspace": workspace}, None

    async def fake_supervise(sid, run_id):
        return None

    monkeypatch.setattr(orchestrator.db, "create_orchestrator_run", create)
    monkeypatch.setattr(orchestrator.db, "update_orchestrator_run", update)
    monkeypatch.setattr(orchestrator.db, "get_orchestrator_run", get)
    monkeypatch.setattr(orchestrator.db, "list_swarm_runs", no_runs)
    monkeypatch.setattr(orchestrator, "start_swarm_run", fake_start)
    monkeypatch.setattr(orchestrator, "_supervise", fake_supervise)

    async def main():
        session = await orchestrator.start("fix the build", workspace="W",
                                           profile_id="forge")
        task = orchestrator._TASKS.get("orch1")
        if task:
            await task
        return session

    session = asyncio.run(main())
    assert session["current_run_id"] == "run1"
    assert session["run_ids"] == ["run1"]
    assert session["attempts"] == 1
    assert session["plan"]["agent_models"]


def test_supervisor_retries_failed_run_until_success(monkeypatch):
    store = {"orch1": {
        "id": "orch1", "goal": "build the game", "workspace": "W",
        "profile_id": "forge", "status": "running", "error": "",
        "plan": {"agent_models": {"coder": "x"},
                 "coder_models": ["x"]},
        "current_run_id": "run1", "run_ids": ["run1"], "attempts": 1,
    }}
    started = []

    async def get(sid):
        return dict(store[sid])

    async def update(sid, **fields):
        store[sid].update(fields)

    async def get_swarm_run(rid):
        return {"id": rid, "status": "failed",
                "error_summary": "engine tools failed" if rid == "run1" else ""}

    async def fake_wait_run(sid, rid):
        return "failed" if rid == "run1" else "success"

    async def fake_wait_ws(workspace, sid):
        return True

    async def fake_start(message, workspace, agent_models, coder_models):
        started.append(message)
        return {"id": "run2", "workspace": workspace}, None

    monkeypatch.setattr(orchestrator.db, "get_orchestrator_run", get)
    monkeypatch.setattr(orchestrator.db, "update_orchestrator_run", update)
    monkeypatch.setattr(orchestrator.db, "get_swarm_run", get_swarm_run)
    monkeypatch.setattr(orchestrator, "_wait_for_run", fake_wait_run)
    monkeypatch.setattr(orchestrator, "_wait_for_workspace", fake_wait_ws)
    monkeypatch.setattr(orchestrator, "start_swarm_run", fake_start)

    asyncio.run(orchestrator._supervise("orch1", "run1"))
    assert store["orch1"]["status"] == "success"
    assert store["orch1"]["run_ids"] == ["run1", "run2"]
    assert store["orch1"]["attempts"] == 2
    assert started and "engine tools failed" in started[0]


def test_parse_plan_normalizes_and_orders_dependencies(tmp_path):
    import json as _json

    profiles = orchestrator._profiles()
    forge = orchestrator.choose_profile("x", "forge")
    content = "```json\n" + _json.dumps({
        "summary": "two steps",
        "tasks": [
            {"id": "a", "title": "A", "profile_id": "nope",
             "workspace": "/not/a/real/place", "task": "do A",
             "depends_on": ["c"]},
            {"id": "b", "title": "B", "profile_id": "forge",
             "workspace": str(tmp_path), "task": "do B",
             "depends_on": ["a"]},
        ],
    }) + "\n```"
    plan = orchestrator._parse_plan(content, str(tmp_path), profiles, forge)
    assert plan is not None
    tasks = plan["tasks"]
    assert [t["id"] for t in tasks] == ["t1", "t2"]
    assert tasks[0]["profile_id"] == "forge"
    assert tasks[0]["workspace"] == str(tmp_path)
    assert tasks[0]["depends_on"] == []          # unknown dep dropped
    assert tasks[1]["workspace"] == str(tmp_path)
    assert tasks[1]["depends_on"] == ["t1"]


def test_parse_plan_keeps_valid_agent_directives(tmp_path):
    import json as _json

    profiles = orchestrator._profiles()
    forge = orchestrator.choose_profile("x", "forge")
    content = _json.dumps({"tasks": [{
        "id": "a", "title": "Research", "task": "map the API",
        "workspace": str(tmp_path), "depends_on": [],
        "agents": ["explorer", "bogus", "docs"],
    }]})
    plan = orchestrator._parse_plan(content, str(tmp_path), profiles, forge)
    assert plan["tasks"][0]["agents"] == ["explorer", "docs"]


def test_parse_plan_prepends_original_goal_to_task_briefs(tmp_path):
    import json as _json

    profiles = orchestrator._profiles()
    forge = orchestrator.choose_profile("x", "forge")
    goal = "Build a Python CLI todo app with JSON persistence"
    content = _json.dumps({"tasks": [{
        "id": "a", "title": "A",
        "task": "Implement the app following the spec",
        "workspace": str(tmp_path), "depends_on": [],
    }]})
    plan = orchestrator._parse_plan(content, str(tmp_path), profiles, forge,
                                    goal=goal)
    assert plan["tasks"][0]["task"].startswith(f"Original goal: {goal}")
    content2 = _json.dumps({"tasks": [{
        "id": "a", "title": "A",
        "task": f"{goal}: add, list, done, delete",
        "workspace": str(tmp_path), "depends_on": [],
    }]})
    plan2 = orchestrator._parse_plan(content2, str(tmp_path), profiles, forge,
                                     goal=goal)
    assert "Original goal:" not in plan2["tasks"][0]["task"]


def test_parse_plan_links_spec_file_and_acceptance(tmp_path):
    import json as _json

    profiles = orchestrator._profiles()
    forge = orchestrator.choose_profile("x", "forge")
    content = _json.dumps({"tasks": [
        {"id": "a", "title": "Define the specification",
         "task": "Create a spec for the todo app",
         "workspace": str(tmp_path), "depends_on": []},
        {"id": "b", "title": "Implement",
         "task": "Implement the app based on the specification",
         "workspace": str(tmp_path), "depends_on": ["a"]},
    ]})
    content = _json.dumps({"tasks": [
        {"id": "a", "title": "Define the specification",
         "task": "Create a spec for the todo app",
         "workspace": str(tmp_path), "depends_on": []},
        {"id": "b", "title": "Implement",
         "task": "Implement the app based on the specification",
         "workspace": str(tmp_path), "depends_on": ["a"]},
        {"id": "c", "title": "Verify",
         "task": "Verify the app against the acceptance criteria",
         "workspace": str(tmp_path), "depends_on": ["b"]},
    ]})
    plan = orchestrator._parse_plan(content, str(tmp_path), profiles, forge,
                                    goal="Build a todo app")
    spec_task, impl_task, verify_task = plan["tasks"]
    assert "docs/spec.md" in spec_task["task"]
    assert "Write the specification" in spec_task["task"]
    assert "docs/spec.md" in impl_task["task"]
    assert "Read docs/spec.md" in impl_task["task"]
    assert "Write the specification" not in impl_task["task"]
    assert "Acceptance criteria:" in spec_task["task"]
    assert "Acceptance criteria:" in impl_task["task"]
    assert "Acceptance criteria:" in verify_task["task"]
    assert "Original goal: Build a todo app" in spec_task["task"]


def test_run_used_mock_detects_mock_fallback():
    mock_events = ('{"type":"swarm_stderr","line":"[llm] Falling back to '
                   'FakeLLMClient (offline mock mode)."}')
    assert orchestrator._run_used_mock({"events": mock_events})
    assert not orchestrator._run_used_mock(
        {"events": '{"type":"run_end","success":true}'})


def test_plan_loop_rejects_mock_fallback_success(monkeypatch):
    store = {"orch1": {
        "id": "orch1", "goal": "g", "workspace": "W1", "profile_id": "forge",
        "status": "running", "error": "",
        "plan": {"tasks": [{
            "id": "t1", "title": "A", "workspace": "W1",
            "profile_id": "forge", "task": "do A", "original_task": "do A",
            "depends_on": [], "status": "pending", "run_id": None,
            "attempts": 0, "error": "", "agent_models": {},
            "coder_models": []}]},
        "current_run_id": None, "run_ids": [], "attempts": 0,
    }}
    started = []

    async def get(sid):
        return dict(store[sid])

    async def update(sid, **fields):
        store[sid].update(fields)

    async def get_swarm_run(rid):
        return {
            "id": rid, "status": "success", "error_summary": "",
            "events": ('{"type":"swarm_stderr","line":"[llm] Falling back to '
                       'FakeLLMClient (offline mock mode)."}'),
        }

    async def fake_start(message, workspace, agent_models, coder_models,
                         **kwargs):
        started.append(message)
        return {"id": "r1", "workspace": workspace}, None

    async def fake_sleep(_seconds):
        raise asyncio.CancelledError()

    monkeypatch.setattr(orchestrator.db, "get_orchestrator_run", get)
    monkeypatch.setattr(orchestrator.db, "update_orchestrator_run", update)
    monkeypatch.setattr(orchestrator.db, "get_swarm_run", get_swarm_run)
    monkeypatch.setattr(orchestrator, "start_swarm_run", fake_start)
    monkeypatch.setattr(orchestrator, "_active_run_in_workspace", lambda ws: False)
    monkeypatch.setattr(orchestrator.asyncio, "sleep", fake_sleep)

    try:
        asyncio.run(orchestrator._plan_loop("orch1"))
    except asyncio.CancelledError:
        pass
    task = store["orch1"]["plan"]["tasks"][0]
    assert task["attempts"] == 1
    assert task["status"] == "pending"
    assert "mock" in (task["error"] or "").lower()
    assert len(started) == 1


def test_parse_plan_accepts_forward_deps_and_drops_cycles(tmp_path):
    import json as _json

    profiles = orchestrator._profiles()
    forge = orchestrator.choose_profile("x", "forge")
    content = _json.dumps({"tasks": [
        {"id": "a", "title": "A", "task": "do A", "workspace": str(tmp_path),
         "depends_on": ["b"]},
        {"id": "b", "title": "B", "task": "do B", "workspace": str(tmp_path),
         "depends_on": ["a"]},
        {"id": "c", "title": "C", "task": "do C", "workspace": str(tmp_path),
         "depends_on": ["a"]},
    ]})
    plan = orchestrator._parse_plan(content, str(tmp_path), profiles, forge)
    tasks = plan["tasks"]
    assert tasks[0]["depends_on"] == ["t2"]
    assert tasks[1]["depends_on"] == []
    assert tasks[2]["depends_on"] == ["t1"]


def test_save_memory_and_global_lessons(tmp_path, monkeypatch):
    monkeypatch.setattr(orchestrator, "DATA_DIR", tmp_path)

    async def no_sessions():
        return []

    monkeypatch.setattr(orchestrator.db, "list_orchestrator_runs", no_sessions)
    asyncio.run(orchestrator.save_memory("MyApp", None, "# Project\nNote"))
    assert "Note" in (tmp_path / "projects" / "MyApp" / "PROJECT.md").read_text(
        encoding="utf-8")
    mem = asyncio.run(orchestrator.memory("MyApp"))
    assert "Note" in mem["project_md"]
    orchestrator.save_global_lessons("Use pytest")
    assert "Use pytest" in orchestrator._global_lessons_text()
    asyncio.run(orchestrator.save_memory("MyApp", None, ""))
    assert not (tmp_path / "projects" / "MyApp" / "PROJECT.md").exists()


def test_plan_loop_fans_out_distinct_workspaces(monkeypatch):
    store = {"orch1": {
        "id": "orch1", "goal": "g", "workspace": "W1", "profile_id": "forge",
        "status": "running", "error": "",
        "plan": {"tasks": [
            {"id": "t1", "title": "A", "workspace": "W1", "profile_id": "forge",
             "task": "do A", "original_task": "do A", "depends_on": [],
             "status": "pending", "run_id": None, "attempts": 0, "error": "",
             "agent_models": {}, "coder_models": []},
            {"id": "t2", "title": "B", "workspace": "W2", "profile_id": "forge",
             "task": "do B", "original_task": "do B", "depends_on": [],
             "status": "pending", "run_id": None, "attempts": 0, "error": "",
             "agent_models": {}, "coder_models": []},
        ]},
        "current_run_id": None, "run_ids": [], "attempts": 0,
    }}
    started = []

    async def get(sid):
        return dict(store[sid])

    async def update(sid, **fields):
        store[sid].update(fields)

    async def get_swarm_run(rid):
        return {"id": rid, "status": "success", "error_summary": ""}

    async def fake_start(message, workspace, agent_models, coder_models):
        rid = f"run{len(started) + 1}"
        started.append((message, workspace, rid))
        return {"id": rid, "workspace": workspace}, None

    async def fake_sleep(_seconds):
        return None

    monkeypatch.setattr(orchestrator.db, "get_orchestrator_run", get)
    monkeypatch.setattr(orchestrator.db, "update_orchestrator_run", update)
    monkeypatch.setattr(orchestrator.db, "get_swarm_run", get_swarm_run)
    monkeypatch.setattr(orchestrator, "start_swarm_run", fake_start)
    monkeypatch.setattr(orchestrator, "_active_run_in_workspace", lambda ws: False)
    monkeypatch.setattr(orchestrator.asyncio, "sleep", fake_sleep)

    asyncio.run(orchestrator._plan_loop("orch1"))
    assert {s[0] for s in started} == {"do A", "do B"}
    assert {s[1] for s in started} == {"W1", "W2"}
    assert store["orch1"]["status"] == "success"
    assert len(store["orch1"]["run_ids"]) == 2


def test_plan_loop_passes_agent_stage_overrides(monkeypatch):
    store = {"orch1": {
        "id": "orch1", "goal": "g", "workspace": "W1", "profile_id": "forge",
        "status": "running", "error": "",
        "plan": {"tasks": [{
            "id": "t1", "title": "A", "workspace": "W1",
            "profile_id": "forge", "task": "do A", "original_task": "do A",
            "depends_on": [], "agents": ["coder", "docs"],
            "status": "pending", "run_id": None, "attempts": 0,
            "error": "", "agent_models": {}, "coder_models": []}]},
        "current_run_id": None, "run_ids": [], "attempts": 0,
    }}
    captured = {}

    async def get(sid):
        return dict(store[sid])

    async def update(sid, **fields):
        store[sid].update(fields)

    async def get_swarm_run(rid):
        return {"id": rid, "status": "success", "error_summary": ""}

    async def fake_start(message, workspace, agent_models, coder_models,
                         **kwargs):
        captured.update(kwargs)
        return {"id": "r1", "workspace": workspace}, None

    async def fake_sleep(_seconds):
        return None

    monkeypatch.setattr(orchestrator.db, "get_orchestrator_run", get)
    monkeypatch.setattr(orchestrator.db, "update_orchestrator_run", update)
    monkeypatch.setattr(orchestrator.db, "get_swarm_run", get_swarm_run)
    monkeypatch.setattr(orchestrator, "start_swarm_run", fake_start)
    monkeypatch.setattr(orchestrator, "_active_run_in_workspace", lambda ws: False)
    monkeypatch.setattr(orchestrator.asyncio, "sleep", fake_sleep)

    asyncio.run(orchestrator._plan_loop("orch1"))
    assert captured["stage_overrides"] == {
        "explore_enabled": False, "polish_enabled": False,
        "build_enabled": False, "assets_enabled": False,
        "docs_enabled": True, "release_enabled": False,
    }
    assert store["orch1"]["status"] == "success"


def test_available_profile_skips_unserved_models(monkeypatch):
    async def ids(port):
        return {"codestral", "qwen3-coder-next"}

    monkeypatch.setattr(orchestrator, "_loader_model_ids", ids)
    reasoning = orchestrator.choose_profile("x", "reasoning")
    got = asyncio.run(orchestrator._available_profile(reasoning, orchestrator._profiles()))
    assert got["id"] == "forge"


def test_start_switches_unserved_keyword_profile(monkeypatch):
    """decompose=False has no planner to filter profiles, so the goal-keyword
    pick must itself be checked against the live loader: "design ..." picks
    reasoning, whose coder (qwen3.8) is disabled, and the child would 503."""
    store = {}
    captured = {}

    async def ids(port):
        return {"codestral", "qwen3-coder-next", "gpt-oss-20b"}

    async def create(goal, workspace, profile_id, plan):
        row = {"id": "orch1", "goal": goal, "workspace": workspace,
               "profile_id": profile_id, "status": "running", "error": "",
               "plan": plan, "current_run_id": None, "run_ids": [],
               "attempts": 0}
        store["orch1"] = row
        return dict(row)

    async def update(sid, **fields):
        store[sid].update(fields)

    async def get(sid):
        return dict(store[sid]) if sid in store else None

    async def no_runs():
        return []

    async def fake_start(message, workspace, agent_models, coder_models):
        captured["models"] = set((agent_models or {}).values()) | set(coder_models or [])
        return {"id": "run1", "workspace": workspace}, None

    async def fake_supervise(sid, run_id):
        return None

    monkeypatch.setattr(orchestrator, "_loader_model_ids", ids)
    monkeypatch.setattr(orchestrator.db, "create_orchestrator_run", create)
    monkeypatch.setattr(orchestrator.db, "update_orchestrator_run", update)
    monkeypatch.setattr(orchestrator.db, "get_orchestrator_run", get)
    monkeypatch.setattr(orchestrator.db, "list_swarm_runs", no_runs)
    monkeypatch.setattr(orchestrator, "start_swarm_run", fake_start)
    monkeypatch.setattr(orchestrator, "_supervise", fake_supervise)

    async def main():
        session = await orchestrator.start("design the architecture",
                                           workspace="W")
        task = orchestrator._TASKS.pop("orch1", None)
        if task:
            task.cancel()
        return session

    session = asyncio.run(main())
    assert session["profile_id"] == "forge"
    assert captured["models"] <= {"codestral", "qwen3-coder-next", "gpt-oss-20b"}


def test_plan_fallback_profile_is_always_served(tmp_path):
    """_parse_plan hands the default profile to every task that names an unknown
    one. When the planner filtered the list down to served profiles, the
    goal-keyword default must be filtered too - otherwise a hallucinated
    profile id routes the run back to qwen3.8 and the child 503s."""
    import json as _json

    served = {"codestral", "qwen3-coder-next"}
    usable = [p for p in orchestrator._profiles()
              if orchestrator._profile_models(p) <= served]
    # "design the architecture" picks reasoning, whose coder is qwen3.8 (unserved)
    keyword = orchestrator.choose_profile("design the architecture")
    assert keyword["id"] == "reasoning"
    assert orchestrator._served_default(keyword, usable)["id"] == "forge"

    plan = orchestrator._parse_plan(
        _json.dumps({"summary": "s", "tasks": [
            {"title": "A", "task": "do A", "profile_id": "reasoning"},
            {"title": "B", "task": "do B", "profile_id": "made-up"},
        ]}), str(tmp_path), usable, keyword)
    assert plan is not None
    for task in plan["tasks"]:
        assert task["profile_id"] in {p["id"] for p in usable}
        used = set(task["agent_models"].values()) | set(task["coder_models"])
        assert used <= served


def test_preview_reports_the_profile_start_would_run(monkeypatch):
    """preview() feeds the approval step, so it must name the profile the run
    will use: an explicit pick is honored (start() does not availability-check
    it), the goal-keyword pick still falls back to a served profile."""
    async def ids(port):
        return {"codestral", "qwen3-coder-next", "gpt-oss-20b"}

    async def no_plan(*args, **kwargs):
        return None

    async def no_runs():
        return []

    monkeypatch.setattr(orchestrator, "_loader_model_ids", ids)
    monkeypatch.setattr(orchestrator, "plan_tasks", no_plan)
    monkeypatch.setattr(orchestrator.db, "list_swarm_runs", no_runs)

    explicit = asyncio.run(orchestrator.preview(
        "design the architecture", workspace="W", profile_id="everyday"))
    assert explicit["profile_id"] == "everyday"
    assert explicit["profile_name"] == "Everyday"
    assert explicit["tasks"][0]["profile_id"] == "everyday"

    auto = asyncio.run(orchestrator.preview(
        "design the architecture", workspace="W"))
    assert auto["profile_id"] == "forge"
    assert set(auto["agent_models"].values()) <= {"codestral", "qwen3-coder-next",
                                                 "gpt-oss-20b"}


def test_plan_loop_keeps_retrying_until_success(monkeypatch):
    store = {"orch1": {
        "id": "orch1", "goal": "g", "workspace": "W1", "profile_id": "forge",
        "status": "running", "error": "", "attempts": 99, "run_ids": ["r1"],
        "current_run_id": "r1",
        "plan": {"started_at": 0,
                 "tasks": [{
                     "id": "t1", "title": "A", "workspace": "W1",
                     "profile_id": "forge", "task": "do A",
                     "original_task": "do A", "depends_on": [],
                     "status": "running", "run_id": "r1", "attempts": 1,
                     "error": "", "agent_models": {}, "coder_models": []}]},
    }}
    started = []

    async def get(sid):
        return store.get(sid)

    async def update(sid, **fields):
        store[sid].update(fields)

    async def get_swarm_run(rid):
        if rid == "r2":
            return {"id": rid, "status": "success", "error_summary": ""}
        return {"id": rid, "status": "failed", "error_summary": "boom"}

    async def fake_start(message, workspace, agent_models, coder_models):
        started.append(message)
        return {"id": "r2"}, None

    async def fake_sleep(_):
        return None

    monkeypatch.setattr(orchestrator.db, "get_orchestrator_run", get)
    monkeypatch.setattr(orchestrator.db, "update_orchestrator_run", update)
    monkeypatch.setattr(orchestrator.db, "get_swarm_run", get_swarm_run)
    monkeypatch.setattr(orchestrator, "start_swarm_run", fake_start)
    monkeypatch.setattr(orchestrator, "_active_run_in_workspace", lambda ws: False)
    monkeypatch.setattr(orchestrator.asyncio, "sleep", fake_sleep)
    asyncio.run(orchestrator._plan_loop("orch1"))
    assert started and "boom" in started[0]
    assert store["orch1"]["status"] == "success"


def test_plan_loop_runs_until_done(monkeypatch):
    store = {"orch1": {
        "id": "orch1", "goal": "g", "workspace": "W", "profile_id": "forge",
        "status": "running", "error": "",
        "plan": {"started_at": 0,
                 "tasks": [
                     {"id": "t1", "title": "A", "workspace": "W",
                      "profile_id": "forge", "task": "do A",
                      "original_task": "do A", "depends_on": [],
                      "status": "pending", "run_id": None, "attempts": 0,
                      "error": "", "agent_models": {}, "coder_models": []},
                 ]},
        "current_run_id": None, "run_ids": [], "attempts": 1,
    }}

    async def get(sid):
        return store.get(sid)

    async def update(sid, **fields):
        store[sid].update(fields)

    async def get_swarm_run(rid):
        return {"id": rid, "status": "success", "error_summary": ""}

    async def fake_start(message, workspace, agent_models, coder_models):
        return {"id": "r2"}, None

    monkeypatch.setattr(orchestrator.db, "get_orchestrator_run", get)
    monkeypatch.setattr(orchestrator.db, "update_orchestrator_run", update)
    monkeypatch.setattr(orchestrator.db, "get_swarm_run", get_swarm_run)
    monkeypatch.setattr(orchestrator, "start_swarm_run", fake_start)
    monkeypatch.setattr(orchestrator, "_active_run_in_workspace", lambda ws: False)

    asyncio.run(orchestrator._plan_loop("orch1"))
    assert store["orch1"]["status"] == "success"
    assert store["orch1"]["plan"]["tasks"][0]["status"] == "success"


def test_supervisor_keeps_retrying_until_success(monkeypatch):
    store = {"orch1": {
        "id": "orch1", "goal": "g", "workspace": "W", "profile_id": "forge",
        "status": "running", "error": "",
        "plan": {"agent_models": {}, "coder_models": []},
        "current_run_id": "run1", "run_ids": ["run1"], "attempts": 1,
    }}
    started = []
    waits = iter(["failed", "success"])

    async def get(sid):
        return store.get(sid)

    async def update(sid, **fields):
        store[sid].update(fields)

    async def get_swarm_run(rid):
        return {"id": rid, "status": "failed", "error_summary": "boom"}

    async def fake_wait_run(sid, rid):
        return next(waits)

    async def fake_start(message, workspace, agent_models, coder_models):
        started.append(message)
        return {"id": "r2"}, None

    async def fake_wait_ws(workspace, sid):
        return True

    monkeypatch.setattr(orchestrator.db, "get_orchestrator_run", get)
    monkeypatch.setattr(orchestrator.db, "update_orchestrator_run", update)
    monkeypatch.setattr(orchestrator.db, "get_swarm_run", get_swarm_run)
    monkeypatch.setattr(orchestrator, "_wait_for_run", fake_wait_run)
    monkeypatch.setattr(orchestrator, "_wait_for_workspace", fake_wait_ws)
    monkeypatch.setattr(orchestrator, "start_swarm_run", fake_start)

    asyncio.run(orchestrator._supervise("orch1", "run1"))
    assert started and "boom" in started[0]
    assert store["orch1"]["status"] == "success"
    assert store["orch1"]["run_ids"] == ["run1", "r2"]

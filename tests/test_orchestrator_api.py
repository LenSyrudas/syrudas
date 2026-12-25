"""Route-level smoke tests for /api/orchestrator (no subprocesses)."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from fastapi.testclient import TestClient
    from server.main import app
    from server import orchestrator
    _OK = True
except Exception:  # pragma: no cover
    _OK = False

pytestmark = pytest.mark.skipif(not _OK, reason="fastapi not installed")


def test_start_route_returns_session(monkeypatch):
    async def fake_start(goal, workspace, profile_id, max_runs, *_args):
        return {"id": "o1", "goal": goal, "workspace": workspace,
                "profile_id": profile_id, "status": "running",
                "attempts": 1, "current_run_id": "r1",
                "run_ids": ["r1"], "plan": {"max_runs": max_runs}}

    monkeypatch.setattr(orchestrator, "start", fake_start)
    client = TestClient(app, base_url="http://localhost")
    resp = client.post("/api/orchestrator/start", json={
        "goal": "fix the build", "workspace": "W", "profile_id": "forge",
        "max_runs": 2})
    assert resp.status_code == 200
    body = resp.json()
    assert body["current_run_id"] == "r1"
    assert body["profile_id"] == "forge"


def test_launch_route_returns_session(monkeypatch):
    async def fake_launch(goal, project, workspace, profile_id, max_runs, *_args):
        return {"id": "o2", "goal": goal, "project": project, "workspace": workspace,
                "profile_id": profile_id, "status": "running",
                "attempts": 1, "current_run_id": "r2",
                "run_ids": ["r2"], "plan": {"max_runs": max_runs}}

    monkeypatch.setattr(orchestrator, "launch", fake_launch)
    client = TestClient(app, base_url="http://localhost")
    resp = client.post("/api/orchestrator/launch", json={
        "goal": "build it", "project": "my-game", "profile_id": "forge"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["current_run_id"] == "r2"
    assert body["project"] == "my-game"
    assert body["profile_id"] == "forge"


def test_preview_route_returns_plan(monkeypatch):
    async def fake_preview(goal, workspace, profile_id, max_runs,
                           agent_models=None, coder_models=None,
                           planner_model=None):
        return {"summary": "one task", "planned": True,
                "profile_id": profile_id or "forge", "workspace": workspace,
                "max_runs": max_runs,
                "tasks": [{"id": "t1", "title": "T", "workspace": workspace,
                           "profile_id": "forge", "task": goal}]}

    monkeypatch.setattr(orchestrator, "preview", fake_preview)
    client = TestClient(app, base_url="http://localhost")
    resp = client.post("/api/orchestrator/plan", json={
        "goal": "fix it", "workspace": "W", "profile_id": "forge"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["planned"] is True
    assert body["tasks"][0]["task"] == "fix it"


def test_resolve_route_previews_project_folder(monkeypatch):
    monkeypatch.setattr(orchestrator, "preview_project_workspace", lambda project, workspace=None: {
        "workspace": "D:/projects/demo", "exists": False, "is_new": True,
        "entries": 0, "is_empty": False})
    client = TestClient(app, base_url="http://localhost")
    resp = client.get("/api/orchestrator/resolve", params={"project": "demo"})
    assert resp.status_code == 200
    assert resp.json() == {
        "workspace": "D:/projects/demo", "exists": False, "is_new": True,
        "entries": 0, "is_empty": False}


def test_memory_route(monkeypatch):
    async def fake_memory(project=None, workspace=None):
        return {"workspace": "D:/projects/demo",
                "project_md": "# Project\nremembered",
                "sessions": [{"id": "o1", "goal": "g", "status": "success",
                              "attempts": 1, "tasks_done": 1, "tasks_total": 1,
                              "updated_at": "now"}]}

    monkeypatch.setattr(orchestrator, "memory", fake_memory)
    client = TestClient(app, base_url="http://localhost")
    resp = client.get("/api/orchestrator/memory", params={"project": "demo"})
    assert resp.status_code == 200
    assert resp.json()["project_md"] == "# Project\nremembered"


def test_retry_route(monkeypatch):
    async def fake_retry(sid):
        return {"id": sid, "status": "running", "attempts": 0,
                "current_run_id": "r3", "run_ids": ["r1", "r3"],
                "plan": {"max_runs": 2}}

    monkeypatch.setattr(orchestrator, "retry", fake_retry)
    client = TestClient(app, base_url="http://localhost")
    resp = client.post("/api/orchestrator/runs/o1/retry")
    assert resp.status_code == 200
    assert resp.json()["current_run_id"] == "r3"


def test_pick_folder_route(monkeypatch):
    from server.routes import swarm as swarm_routes

    monkeypatch.setattr(swarm_routes, "_choose_folder",
                        lambda initial=None: "D:/projects/demo")
    client = TestClient(app, base_url="http://localhost")
    resp = client.post("/api/swarm/pick-folder", json={"initial": "D:/projects"})
    assert resp.status_code == 200
    assert resp.json()["path"] == "D:/projects/demo"


def test_open_folder_missing_is_404(tmp_path):
    client = TestClient(app, base_url="http://localhost")
    resp = client.post("/api/swarm/open-folder",
                       json={"path": str(tmp_path / "missing")})
    assert resp.status_code == 404


def test_delete_session_route(monkeypatch):
    async def get(sid):
        return {"id": sid, "status": "success"}

    async def delete(sid):
        return True

    monkeypatch.setattr(orchestrator.db, "get_orchestrator_run", get)
    monkeypatch.setattr(orchestrator.db, "delete_orchestrator_run", delete)
    client = TestClient(app, base_url="http://localhost")
    resp = client.delete("/api/orchestrator/runs/o1")
    assert resp.status_code == 200
    assert resp.json()["ok"] is True


def test_report_route_reads_report_json(tmp_path, monkeypatch):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "report.json").write_text(
        json.dumps({"success": True, "review": {"status": "approved"}}),
        encoding="utf-8")
    events = json.dumps({"type": "result", "success": True,
                         "run_dir": str(run_dir)}) + "\n"

    async def get(run_id):
        return {"id": run_id, "events": events}

    monkeypatch.setattr(orchestrator.db, "get_swarm_run", get)
    client = TestClient(app, base_url="http://localhost")
    resp = client.get("/api/swarm/runs/r1/report")
    assert resp.status_code == 200
    assert resp.json()["report"]["review"]["status"] == "approved"


def test_save_memory_route(monkeypatch):
    async def fake_save(project, workspace, content):
        return {"workspace": "D:/projects/demo", "project_md": content,
                "global_lessons": "", "sessions": []}

    monkeypatch.setattr(orchestrator, "save_memory", fake_save)
    client = TestClient(app, base_url="http://localhost")
    resp = client.put("/api/orchestrator/memory",
                      json={"project": "demo", "content": "remembered"})
    assert resp.status_code == 200
    assert resp.json()["project_md"] == "remembered"


def test_task_action_route(monkeypatch):
    async def fake_action(session_id, task_id, action):
        return {"id": session_id, "status": "running",
                "plan": {"tasks": [{"id": task_id, "status": "pending"}]}}

    monkeypatch.setattr(orchestrator, "task_action", fake_action)
    client = TestClient(app, base_url="http://localhost")
    resp = client.post("/api/orchestrator/runs/o1/tasks/t2",
                       json={"action": "skip"})
    assert resp.status_code == 200
    assert resp.json()["plan"]["tasks"][0]["status"] == "pending"


def test_cleanup_history_route(monkeypatch):
    async def fake_prune(days):
        return {"swarm_runs": 1, "orchestrator_sessions": 2, "cutoff": "x"}

    monkeypatch.setattr(orchestrator.db, "prune_old_runs", fake_prune)
    client = TestClient(app, base_url="http://localhost")
    resp = client.post("/api/swarm/history/cleanup", json={"days": 30})
    assert resp.status_code == 200
    assert resp.json()["orchestrator_sessions"] == 2


def test_unknown_session_is_404(monkeypatch):
    async def missing(sid):
        return None

    monkeypatch.setattr(orchestrator.db, "get_orchestrator_run", missing)
    client = TestClient(app, base_url="http://localhost")
    resp = client.get("/api/orchestrator/runs/nope")
    assert resp.status_code == 404


def test_stop_route(monkeypatch):
    async def fake_stop(sid):
        return {"id": sid, "status": "stopped", "error": "stopped by user"}

    monkeypatch.setattr(orchestrator, "stop", fake_stop)
    client = TestClient(app, base_url="http://localhost")
    resp = client.post("/api/orchestrator/runs/o1/stop")
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert resp.json()["session"]["status"] == "stopped"

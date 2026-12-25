"""End-to-end orchestrator test: a fake swarm fails once, then succeeds."""
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import db as dbmod  # noqa: E402
from server import orchestrator  # noqa: E402
from server.routes import swarm as swarmmod  # noqa: E402

FAKE_MAIN = '''
import json, sys
from pathlib import Path
ws = sys.argv[sys.argv.index("--workspace") + 1]
p = Path(ws).parent / (Path(ws).name + "-count.txt")
n = int(p.read_text()) if p.exists() else 0
n += 1
p.write_text(str(n))
if n == 1:
    print(json.dumps({"type": "run_end", "success": False, "error": "first attempt boom"}), flush=True)
    sys.exit(1)
print(json.dumps({"type": "run_end", "success": True, "duration_s": 0.1}), flush=True)
'''


def test_orchestrator_retries_after_real_child_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(dbmod, "_conn", None)
    monkeypatch.setattr(dbmod, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(swarmmod, "ACTIVE_RUNS", {})
    monkeypatch.setattr(swarmmod, "STARTING_RUNS", {})
    monkeypatch.setattr(swarmmod, "_locks_dir", lambda: tmp_path / "locks")
    monkeypatch.setattr(orchestrator, "_TASKS", {})
    monkeypatch.setattr(orchestrator, "_STOPPING", set())
    with tempfile.TemporaryDirectory() as tmpdir:
        Path(tmpdir, "main.py").write_text(FAKE_MAIN)
        monkeypatch.setenv("SYRUDAS_SWARM_PATH", tmpdir)
        workspace = str(Path(tmpdir) / "work")
        Path(workspace).mkdir()

        async def main():
            session = await orchestrator.start(
                "build the thing", workspace=workspace,
                profile_id="forge")
            sid = session["id"]
            for _ in range(150):
                row = await dbmod.get_orchestrator_run(sid)
                if row and row["status"] != "running":
                    return row
                await asyncio.sleep(0.1)
            return await dbmod.get_orchestrator_run(sid)

        final = asyncio.run(main())
        mm = json.loads((Path(workspace).parent / "work-count.txt").read_text())
        assert mm == 2, f"expected two child runs, saw {mm}"
        assert final is not None
        assert final["status"] == "success", final
        assert final["attempts"] == 2
        assert len(final["run_ids"]) == 2
        asyncio.run(dbmod.close_db())


def test_decomposed_plan_runs_tasks_in_two_workspaces(tmp_path, monkeypatch):
    monkeypatch.setattr(dbmod, "_conn", None)
    monkeypatch.setattr(dbmod, "DB_PATH", tmp_path / "test2.db")
    monkeypatch.setattr(swarmmod, "ACTIVE_RUNS", {})
    monkeypatch.setattr(swarmmod, "STARTING_RUNS", {})
    monkeypatch.setattr(swarmmod, "_locks_dir", lambda: tmp_path / "locks2")
    monkeypatch.setattr(orchestrator, "_TASKS", {})
    monkeypatch.setattr(orchestrator, "_STOPPING", set())
    with tempfile.TemporaryDirectory() as tmpdir:
        Path(tmpdir, "main.py").write_text(FAKE_MAIN)
        monkeypatch.setenv("SYRUDAS_SWARM_PATH", tmpdir)
        ws1 = str(Path(tmpdir) / "one")
        ws2 = str(Path(tmpdir) / "two")
        Path(ws1).mkdir()
        Path(ws2).mkdir()

        async def fake_plan(goal, base_workspace, profiles, default_profile,
                            model=None):
            return {"summary": "two independent tasks", "tasks": [
                {"id": "t1", "title": "one", "workspace": ws1,
                 "profile_id": "forge", "task": "do one", "original_task": "do one",
                 "depends_on": [], "status": "pending", "run_id": None,
                 "attempts": 0, "error": "", "agent_models": {}, "coder_models": []},
                {"id": "t2", "title": "two", "workspace": ws2,
                 "profile_id": "forge", "task": "do two", "original_task": "do two",
                 "depends_on": [], "status": "pending", "run_id": None,
                 "attempts": 0, "error": "", "agent_models": {}, "coder_models": []},
            ]}

        monkeypatch.setattr(orchestrator, "plan_tasks", fake_plan)

        async def main():
            session = await orchestrator.start(
                "two things", workspace=ws1, profile_id="forge",
                decompose=True)
            sid = session["id"]
            for _ in range(250):
                row = await dbmod.get_orchestrator_run(sid)
                if row and row["status"] != "running":
                    return row
                await asyncio.sleep(0.1)
            return await dbmod.get_orchestrator_run(sid)

        final = asyncio.run(main())
        assert final is not None
        assert final["status"] == "success", final
        assert len(final["run_ids"]) == 4
        assert (Path(ws1).parent / "one-count.txt").read_text() == "2"
        assert (Path(ws2).parent / "two-count.txt").read_text() == "2"
        asyncio.run(dbmod.close_db())


def test_reconcile_marks_running_sessions_failed(tmp_path, monkeypatch):
    monkeypatch.setattr(dbmod, "_conn", None)
    monkeypatch.setattr(dbmod, "DB_PATH", tmp_path / "test3.db")

    async def main():
        session = await dbmod.create_orchestrator_run(
            "goal", "W", "forge", {"max_runs": 2})
        changed = await dbmod.reconcile_orchestrator_runs()
        row = await dbmod.get_orchestrator_run(session["id"])
        await dbmod.close_db()
        return changed, row

    changed, row = asyncio.run(main())
    assert changed == 1
    assert row is not None
    assert row["status"] == "failed"
    assert "restarted" in row["error"]


def test_reconcile_orphan_runs_fails_stale_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(dbmod, "_conn", None)
    monkeypatch.setattr(dbmod, "DB_PATH", tmp_path / "test4.db")
    monkeypatch.setattr(swarmmod, "_locks_dir", lambda: tmp_path / "locks4")

    async def main():
        row = await dbmod.create_swarm_run("t", "task", "W")
        swarmmod._write_lock("W", row["id"], 999999)
        result = await swarmmod.reconcile_orphan_runs()
        got = await dbmod.get_swarm_run(row["id"])
        lock = swarmmod._lock_file("W")
        await dbmod.close_db()
        return result, got, lock.exists()

    result, got, lock_exists = asyncio.run(main())
    assert result["marked"] == 1
    assert got is not None and got["status"] == "failed"
    assert "restarted" in got["error_summary"]
    assert lock_exists is False


"""Tests for the swarm chat endpoint."""
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

# Ensure the project root is importable regardless of how pytest is invoked.
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# fastapi is a project dependency, not a global one. If it is not importable
# in this environment the tests cannot run at all, so skip the whole module
# rather than failing collection.
try:
    from fastapi.testclient import TestClient  # noqa: E402
    from server.main import app  # noqa: E402
    _FASTAPI_AVAILABLE = True
except Exception:  # pragma: no cover - environment without fastapi installed
    _FASTAPI_AVAILABLE = False

pytestmark = pytest.mark.skipif(
    not _FASTAPI_AVAILABLE,
    reason="fastapi is not installed in this environment",
)


@pytest.fixture
def client():
    # TestClient defaults to Host: testserver, which LocalhostOnlyMiddleware
    # (DNS-rebinding defense) rejects with 403 — use a loopback host header.
    return TestClient(app, base_url="http://localhost")


class TestSwarmStatus:
    """Tests for GET /api/swarm/status."""

    def test_returns_available_true_when_main_py_exists(self, client):
        """When SYRUDAS_SWARM_PATH points to a directory with main.py, status should be available."""
        with tempfile.TemporaryDirectory() as tmpdir:
            main_py = Path(tmpdir) / "main.py"
            main_py.write_text("# dummy main.py")

            os.environ["SYRUDAS_SWARM_PATH"] = tmpdir
            try:
                resp = client.get("/api/swarm/status")
                assert resp.status_code == 200
                data = resp.json()
                assert data["available"] is True
                assert data["path"] == tmpdir
            finally:
                del os.environ["SYRUDAS_SWARM_PATH"]

    def test_returns_available_false_when_main_py_missing(self, client):
        """When SYRUDAS_SWARM_PATH points to a directory without main.py, status should be unavailable."""
        with tempfile.TemporaryDirectory() as tmpdir:
            os.environ["SYRUDAS_SWARM_PATH"] = tmpdir
            try:
                resp = client.get("/api/swarm/status")
                assert resp.status_code == 200
                data = resp.json()
                assert data["available"] is False
                assert data["path"] == tmpdir
            finally:
                del os.environ["SYRUDAS_SWARM_PATH"]

    def test_returns_available_false_when_path_does_not_exist(self, client):
        """When SYRUDAS_SWARM_PATH points to a non-existent directory, status should be unavailable."""
        nonexistent = "/nonexistent/path/that/does/not/exist"
        os.environ["SYRUDAS_SWARM_PATH"] = nonexistent
        try:
            resp = client.get("/api/swarm/status")
            assert resp.status_code == 200
            data = resp.json()
            assert data["available"] is False
            assert data["path"] == nonexistent
        finally:
            del os.environ["SYRUDAS_SWARM_PATH"]

    def test_returns_available_false_when_path_is_file_not_dir(self, client):
        """When SYRUDAS_SWARM_PATH points to a file (not directory), status should be unavailable."""
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(b"# dummy")
            tmpfile = f.name
        try:
            os.environ["SYRUDAS_SWARM_PATH"] = tmpfile
            try:
                resp = client.get("/api/swarm/status")
                assert resp.status_code == 200
                data = resp.json()
                assert data["available"] is False
                assert data["path"] == tmpfile
            finally:
                del os.environ["SYRUDAS_SWARM_PATH"]
        finally:
            os.unlink(tmpfile)


class TestSwarmChat:
    """Tests for POST /api/swarm/chat."""
    def test_returns_400_when_main_py_missing(self):
        """POST /api/swarm/chat should return 400 when the swarm path has no main.py."""
        with tempfile.TemporaryDirectory() as tmpdir:
            os.environ["SYRUDAS_SWARM_PATH"] = tmpdir
            try:
                resp = TestClient(app, base_url="http://localhost").post(
                    "/api/swarm/chat",
                    json={"message": "hello"},
                )
                assert resp.status_code == 400
            finally:
                del os.environ["SYRUDAS_SWARM_PATH"]


class TestSwarmModels:
    """Tests for GET /api/swarm/models."""

    def test_failed_backends_are_hidden_from_the_picker(self, monkeypatch):
        """A model the loader reports as failed can never serve; do not offer it."""
        from server.routes import swarm as smod

        payload = {"data": [
            {"id": "codestral", "state": "loaded"},
            {"id": "qwen3-coder-next", "state": "standby"},
            {"id": "gpt-oss-120b-mxfp4", "state": "failed"},
            {"id": "text-embedding-nomic-embed-text", "state": "loaded"},
        ]}

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(payload).encode()

        monkeypatch.setattr(smod.urllib.request, "urlopen",
                            lambda *a, **k: _Resp())
        ids = smod._fetch_model_ids("http://127.0.0.1:1240/v1")
        assert ids == ["codestral", "qwen3-coder-next"]

    def test_returns_agents_and_empty_models_without_base_url(self, client):
        """With a swarm dir that has no config.json, the endpoint answers
        200 with the agent list and no models (nothing to query)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "main.py").write_text("# dummy")
            os.environ["SYRUDAS_SWARM_PATH"] = tmpdir
            try:
                resp = client.get("/api/swarm/models")
                assert resp.status_code == 200
                body = resp.json()
                assert body["models"] == []
                assert set(body["agents"]) == {"planner", "coder", "reviewer", "tester", "polisher", "compiler", "explorer", "debugger", "archivist", "asset", "docs", "release", "auditor"}
            finally:
                del os.environ["SYRUDAS_SWARM_PATH"]

    def test_defaults_come_from_swarm_config(self, client):
        """The swarm config's agent_models map is surfaced as defaults."""
        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "main.py").write_text("# dummy")
            (Path(tmpdir) / "config.json").write_text(
                '{"model": "big", "agent_models": {"coder": "big", "tester": "small"}}'
            )
            os.environ["SYRUDAS_SWARM_PATH"] = tmpdir
            try:
                resp = client.get("/api/swarm/models")
                assert resp.status_code == 200
                defaults = resp.json()["defaults"]
                assert defaults["coder"] == "big"
                assert defaults["tester"] == "small"
                assert defaults["default"] == "big"
            finally:
                del os.environ["SYRUDAS_SWARM_PATH"]


FAKE_MAIN = """import json
print(json.dumps({"type": "run_start", "task": "fake"}), flush=True)
print(json.dumps({"type": "stage_start", "stage": "plan"}), flush=True)
print(json.dumps({"type": "run_end", "success": True, "duration_s": 1.5}), flush=True)
"""


FAKE_FAIL_MAIN = """import json, sys
print(json.dumps({"type": "run_start", "task": "fake"}), flush=True)
print("Traceback (most recent call last):", file=sys.stderr, flush=True)
print("RuntimeError: boom", file=sys.stderr, flush=True)
print(json.dumps({"type": "run_end", "success": False, "duration_s": 0.2}), flush=True)
"""


class TestSwarmRunGuards:
    """One-line failure summary, timeout status, and one run per workspace."""

    def test_error_summary_uses_the_last_errorish_stderr_line(self):
        from server.routes import swarm as smod

        run = smod._ActiveRun(proc=None)
        run.stderr_lines = ["booting", "RuntimeError: boom", "shutdown"]
        assert smod._error_summary(run, "failed", 1) == "RuntimeError: boom"

    def test_error_summary_maps_windows_exception_exit_code(self):
        from server.routes import swarm as smod

        summary = smod._error_summary(smod._ActiveRun(None), "failed", 4294967295)
        assert "python exception" in summary

    def test_error_summary_prefers_the_cli_reported_reason(self):
        """The CLI writes its failure reason to stdout as a run_end event and
        leaves stderr empty; the summary must show that, not the exit code."""
        from server.routes import swarm as smod

        run = smod._ActiveRun(None)
        run.last_error = "CoderAgent failed: response hit token limit"
        assert smod._error_summary(run, "failed", 1) == \
            "CoderAgent failed: response hit token limit"

    def test_error_summary_empty_for_success_and_stopped(self):
        from server.routes import swarm as smod

        run = smod._ActiveRun(None)
        assert smod._error_summary(run, "success", 0) == ""
        assert smod._error_summary(run, "stopped", 1) == ""

    def test_timeout_summary(self):
        from server.routes import swarm as smod

        run = smod._ActiveRun(None)
        run.timed_out = True
        assert "wall-clock budget" in smod._error_summary(run, "timeout", None)

    def test_workspace_lock_matches_normalised_path(self):
        from server.routes import swarm as smod

        rid = "test-lock-run"
        smod.ACTIVE_RUNS[rid] = smod._ActiveRun(None, "C:/proj/alpha")
        try:
            assert smod._active_run_in_workspace("c:\\proj\\alpha") == rid
            assert smod._active_run_in_workspace("C:/proj/beta") is None
        finally:
            smod.ACTIVE_RUNS.pop(rid, None)

    def test_chat_in_busy_workspace_returns_409(self, client):
        from server.routes import swarm as smod

        with tempfile.TemporaryDirectory() as tmpdir:
            Path(tmpdir, "main.py").write_text(FAKE_MAIN)
            os.environ["SYRUDAS_SWARM_PATH"] = tmpdir
            smod.ACTIVE_RUNS["busy"] = smod._ActiveRun(None, tmpdir)
            try:
                resp = client.post("/api/swarm/chat",
                                   json={"message": "second", "workspace": tmpdir})
                assert resp.status_code == 409
                assert "already active" in resp.json()["detail"]
            finally:
                smod.ACTIVE_RUNS.pop("busy", None)
                del os.environ["SYRUDAS_SWARM_PATH"]

    def test_workspace_is_reserved_before_the_run_row_exists(self):
        """The claim must be visible to the check while the INSERT is in flight."""
        from server.routes import swarm as smod

        key = smod._norm_workspace("D:/ws/reserve")
        smod.STARTING_RUNS[key] = "a run that is still starting"
        try:
            assert smod._active_run_in_workspace("d:\\ws\\reserve")
        finally:
            smod.STARTING_RUNS.pop(key, None)
        assert smod._active_run_in_workspace("D:/ws/reserve") is None

    def test_concurrent_chat_requests_start_only_one_run(self, monkeypatch):
        """Two POSTs arriving in the same tick must not both start a run: the
        check and the registration straddle two awaits, so the workspace has to
        be claimed before the first of them."""
        import server.db as sdb
        from server.routes import swarm as smod

        async def fake_create(title, task, workspace):
            await asyncio.sleep(0.02)      # the INSERT is an await point
            return {"id": "concurrent-1"}

        async def fake_event(run_id, line):
            return None

        async def fake_finish(run_id, status, duration_s, error_summary=""):
            return None

        monkeypatch.setattr(sdb, "create_swarm_run", fake_create)
        monkeypatch.setattr(sdb, "append_swarm_event", fake_event)
        monkeypatch.setattr(sdb, "finish_swarm_run", fake_finish)
        monkeypatch.setattr(smod, "ACTIVE_RUNS", {})

        with tempfile.TemporaryDirectory() as tmpdir:
            Path(tmpdir, "main.py").write_text(FAKE_MAIN)
            monkeypatch.setenv("SYRUDAS_SWARM_PATH", tmpdir)
            monkeypatch.setattr(smod, "_locks_dir", lambda: Path(tmpdir) / "locks")

            async def both():
                req_a = smod.SwarmChatRequest(message="a", workspace=tmpdir)
                req_b = smod.SwarmChatRequest(message="b", workspace=tmpdir)
                results = await asyncio.gather(smod.swarm_chat(req_a),
                                               smod.swarm_chat(req_b),
                                               return_exceptions=True)
                for run in smod.ACTIVE_RUNS.values():
                    if run.proc and run.proc.returncode is None:
                        run.proc.kill()
                await asyncio.sleep(0.1)
                return results

            results = asyncio.run(both())

        codes = sorted(getattr(r, "status_code", 200) for r in results)
        assert codes == [200, 409]


class TestSwarmRuns:
    """Swarm runs persist: sidebar list, detail with event log, delete."""

    @pytest.fixture
    def temp_db(self, tmp_path, monkeypatch):
        """Point the db module at a throwaway file so test runs never land
        in the real database (the sidebar would show them)."""
        import server.db as dbmod

        monkeypatch.setattr(dbmod, "_conn", None)
        monkeypatch.setattr(dbmod, "DB_PATH", tmp_path / "test.db")
        yield
        asyncio.run(dbmod.close_db())

    def _post_fake_run(self, client, tmpdir):
        with client.stream(
            "POST", "/api/swarm/chat",
            json={"message": "do a thing", "workspace": tmpdir},
        ) as resp:
            assert resp.status_code == 200
            return [l for l in resp.iter_lines() if l]

    def test_run_is_persisted_and_listed(self, client, temp_db):
        with tempfile.TemporaryDirectory() as tmpdir:
            Path(tmpdir, "main.py").write_text(FAKE_MAIN)
            os.environ["SYRUDAS_SWARM_PATH"] = tmpdir
            try:
                lines = self._post_fake_run(client, tmpdir)
                # the stream's first line identifies the persisted run row
                meta = json.loads(lines[0])
                assert meta["type"] == "run_meta"
                run_id = meta["run_id"]
                events = [json.loads(l) for l in lines[1:]]
                assert any(e.get("type") == "run_end" for e in events)

                runs = client.get("/api/swarm/runs").json()
                match = [r for r in runs if r["id"] == run_id]
                assert match and match[0]["status"] == "success"
                assert match[0]["duration_s"] == 1.5
                assert "events" not in match[0]  # summaries stay light

                detail = client.get(f"/api/swarm/runs/{run_id}").json()
                assert detail["task"] == "do a thing"
                assert "run_end" in detail["events"]
                assert detail["status"] == "success"
            finally:
                del os.environ["SYRUDAS_SWARM_PATH"]

    def test_delete_run(self, client, temp_db):
        with tempfile.TemporaryDirectory() as tmpdir:
            Path(tmpdir, "main.py").write_text(FAKE_MAIN)
            os.environ["SYRUDAS_SWARM_PATH"] = tmpdir
            try:
                lines = self._post_fake_run(client, tmpdir)
                run_id = json.loads(lines[0])["run_id"]
                resp = client.delete(f"/api/swarm/runs/{run_id}")
                assert resp.status_code == 200
                assert client.get(f"/api/swarm/runs/{run_id}").status_code == 404
                assert client.get("/api/swarm/runs").json() == []
            finally:
                del os.environ["SYRUDAS_SWARM_PATH"]

    def test_stop_unknown_run_is_404(self, client, temp_db):
        assert client.post("/api/swarm/runs/nope/stop").status_code == 404

    def test_failed_run_records_error_summary_in_list(self, client, temp_db):
        with tempfile.TemporaryDirectory() as tmpdir:
            Path(tmpdir, "main.py").write_text(FAKE_FAIL_MAIN)
            os.environ["SYRUDAS_SWARM_PATH"] = tmpdir
            try:
                lines = self._post_fake_run(client, tmpdir)
                run_id = json.loads(lines[0])["run_id"]
                runs = client.get("/api/swarm/runs").json()
                row = [r for r in runs if r["id"] == run_id][0]
                assert row["status"] == "failed"
                assert "boom" in row["error_summary"]
            finally:
                del os.environ["SYRUDAS_SWARM_PATH"]


class TestCoderEnsemble:
    """Coder team plumbing: coder_models reach the run config and surface
    in the /models response."""

    def test_models_endpoint_surfaces_coder_models(self, client):
        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "main.py").write_text("# dummy")
            (Path(tmpdir) / "config.json").write_text(
                '{"model": "big", "coder_models": ["big", "small"]}'
            )
            os.environ["SYRUDAS_SWARM_PATH"] = tmpdir
            try:
                resp = client.get("/api/swarm/models")
                assert resp.status_code == 200
                assert resp.json()["coder_models"] == ["big", "small"]
            finally:
                del os.environ["SYRUDAS_SWARM_PATH"]

    def test_models_endpoint_defaults_coder_models_empty(self, client):
        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "main.py").write_text("# dummy")
            os.environ["SYRUDAS_SWARM_PATH"] = tmpdir
            try:
                resp = client.get("/api/swarm/models")
                assert resp.json()["coder_models"] == []
            finally:
                del os.environ["SYRUDAS_SWARM_PATH"]

    def test_write_run_config_passes_coder_models(self):
        from server.routes.swarm import _write_run_config

        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "config.json").write_text(
                '{"model": "big", "agent_models": {"tester": "small"}}'
            )
            tmp = _write_run_config(
                tmpdir, {"coder": "big"}, ["big", "small"]
            )
            try:
                merged = json.loads(Path(tmp).read_text())
                assert merged["coder_models"] == ["big", "small"]
                assert merged["agent_models"]["coder"] == "big"
                assert merged["agent_models"]["tester"] == "small"
            finally:
                os.unlink(tmp)

    def test_write_run_config_without_coder_models_leaves_engine_default(self):
        from server.routes.swarm import _write_run_config

        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "config.json").write_text(
                '{"model": "big", "coder_models": ["big"]}'
            )
            tmp = _write_run_config(tmpdir, {"reviewer": "small"})
            try:
                merged = json.loads(Path(tmp).read_text())
                # no override: the engine's own coder_models survive untouched
                assert merged["coder_models"] == ["big"]
            finally:
                os.unlink(tmp)


class TestSwarmEnv:
    """The swarm subprocess gets a hermetic pytest environment."""

    def test_pytest_plugin_autoload_disabled_by_default(self, monkeypatch):
        from server.routes.swarm import _swarm_env
        monkeypatch.delenv("SYRUDAS_SWARM_PYTEST_PLUGINS", raising=False)
        env = _swarm_env()
        assert env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"

    def test_opt_out_restores_default(self, monkeypatch):
        from server.routes.swarm import _swarm_env
        monkeypatch.setenv("SYRUDAS_SWARM_PYTEST_PLUGINS", "keep")
        monkeypatch.delenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", raising=False)
        env = _swarm_env()
        assert "PYTEST_DISABLE_PLUGIN_AUTOLOAD" not in env

    def test_env_does_not_mutate_os_environ(self, monkeypatch):
        from server.routes.swarm import _swarm_env
        monkeypatch.delenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", raising=False)
        monkeypatch.delenv("SYRUDAS_SWARM_PYTEST_PLUGINS", raising=False)
        _swarm_env()
        assert "PYTEST_DISABLE_PLUGIN_AUTOLOAD" not in os.environ



class TestSwarmProfiles:
    """Reusable model presets and primary/backup model discovery."""

    def test_models_endpoint_exposes_all_profiles(self, client):
        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "main.py").write_text("# dummy")
            os.environ["SYRUDAS_SWARM_PATH"] = tmpdir
            try:
                resp = client.get("/api/swarm/models")
                assert resp.status_code == 200
                profiles = resp.json()["profiles"]
                assert [p["id"] for p in profiles] == [
                    "forge", "everyday", "heavy-coding", "reasoning"
                ]
            finally:
                del os.environ["SYRUDAS_SWARM_PATH"]

    def test_profiles_cover_every_agent(self):
        from server.routes.swarm import SWARM_AGENTS, SWARM_PROFILES

        for profile in SWARM_PROFILES:
            assert set(profile["agent_models"]) == set(SWARM_AGENTS)
            assert profile["coder_models"]
            assert profile["name"] and profile["description"]

    def test_heavy_profile_avoids_multi_model_memory_pressure(self):
        from server.routes.swarm import QWEN_HEAVY, SWARM_PROFILES

        heavy = next(p for p in SWARM_PROFILES if p["id"] == "heavy-coding")
        assert heavy["coder_models"] == [QWEN_HEAVY]
        assert set(heavy["agent_models"].values()) == {QWEN_HEAVY}

    def test_models_come_only_from_the_swarm_endpoint(
            self, client, monkeypatch):
        """Backup-only ids are not offered: the swarm cannot route to them."""
        from server.routes import swarm as swarm_routes

        called = []

        def fake_models(base_url):
            called.append(base_url)
            return ["qwen-main", "qwen-heavy"]

        monkeypatch.setattr(swarm_routes, "_fetch_model_ids", fake_models)
        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "main.py").write_text("# dummy")
            (Path(tmpdir) / "config.json").write_text(json.dumps({
                "base_url": "http://primary/v1",
                "base_url_lmstudio_backup": "http://backup/v1",
            }))
            os.environ["SYRUDAS_SWARM_PATH"] = tmpdir
            try:
                resp = client.get("/api/swarm/models")
                assert resp.status_code == 200
                assert resp.json()["models"] == ["qwen-main", "qwen-heavy"]
                assert called == ["http://primary/v1"]
            finally:
                del os.environ["SYRUDAS_SWARM_PATH"]


class TestWorkspaceLock:
    """The workspace lock survives an app crash: a lock file, not just memory."""

    def _setup(self, tmp_path, monkeypatch):
        from server.routes import swarm as swarm_routes
        monkeypatch.setattr(swarm_routes, "_locks_dir", lambda: tmp_path)
        monkeypatch.setattr(swarm_routes, "ACTIVE_RUNS", {})
        return swarm_routes

    def test_write_then_clear_removes_the_lock(self, tmp_path, monkeypatch):
        sw = self._setup(tmp_path, monkeypatch)
        sw._write_lock("D:/ws/a", "run-1", os.getpid())
        assert sw._lock_file("D:/ws/a").exists()
        sw._clear_lock("D:/ws/a", "run-1")
        assert not sw._lock_file("D:/ws/a").exists()

    def test_clear_with_another_run_id_leaves_the_lock(self, tmp_path, monkeypatch):
        sw = self._setup(tmp_path, monkeypatch)
        sw._write_lock("D:/ws/a", "run-1", os.getpid())
        sw._clear_lock("D:/ws/a", "run-other")
        assert sw._lock_file("D:/ws/a").exists()

    def test_live_lock_blocks_only_its_own_workspace(self, tmp_path, monkeypatch):
        sw = self._setup(tmp_path, monkeypatch)
        sw._write_lock("D:/ws/a", "run-1", os.getpid())
        assert sw._active_run_in_workspace("D:/ws/a") == "run-1"
        assert sw._active_run_in_workspace("D:/ws/b") is None

    def test_stale_lock_is_ignored_and_deleted(self, tmp_path, monkeypatch):
        import subprocess
        import sys as _sys
        sw = self._setup(tmp_path, monkeypatch)
        dead = subprocess.Popen([_sys.executable, "-c", "pass"])
        dead.wait()
        sw._write_lock("D:/ws/a", "run-dead", dead.pid)
        assert sw._active_run_in_workspace("D:/ws/a") is None
        assert not sw._lock_file("D:/ws/a").exists()

    def test_orphan_pid_is_found_from_the_lockfile(self, tmp_path, monkeypatch):
        sw = self._setup(tmp_path, monkeypatch)
        sw._write_lock("D:/ws/a", "run-9", os.getpid())
        assert sw._orphan_pid("run-9") == os.getpid()
        assert sw._orphan_pid("run-nope") is None

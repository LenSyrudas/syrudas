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
                assert set(body["agents"]) == {"planner", "coder", "reviewer", "tester", "polisher", "compiler", "explorer", "debugger", "archivist", "asset", "docs", "release"}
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
                    "everyday", "heavy-coding", "reasoning"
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

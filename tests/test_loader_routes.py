"""Tests for the model-loader proxy routes (/api/loader/*).

The routes are a thin dispatch over the active loader driver, so these patch
the driver's internals (its proxy, health check, config path) and the
llama_cpp module's autostart hook - the same seams the pre-driver tests
patched on the route module.
"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from fastapi.testclient import TestClient  # noqa: E402
    from server.main import app  # noqa: E402
    from server.loaders import get_driver  # noqa: E402
    from server.loaders import llama_cpp  # noqa: E402
    _FASTAPI_AVAILABLE = True
except Exception:  # pragma: no cover
    _FASTAPI_AVAILABLE = False

pytestmark = pytest.mark.skipif(
    not _FASTAPI_AVAILABLE,
    reason="fastapi is not installed in this environment",
)


@pytest.fixture
def driver():
    return get_driver()


@pytest.fixture
def client():
    return TestClient(app, base_url="http://localhost")


@pytest.fixture
def cfg_file(tmp_path, monkeypatch, driver):
    """Point the driver at a temp models.json."""
    path = tmp_path / "models.json"
    path.write_text(json.dumps({"backends": [
        {"id": "a/model", "port": 1251, "gpu": 0, "enabled": True},
    ]}), encoding="utf-8")
    monkeypatch.setattr(driver, "_config_path", lambda: path)
    return path


class TestStatus:
    def test_starts_loader_when_down(self, client, monkeypatch, driver):
        monkeypatch.setattr(driver, "_loader_up", lambda: False)
        monkeypatch.setattr(llama_cpp, "ensure_model_loader", lambda: True)
        resp = client.get("/api/loader/status")
        assert resp.status_code == 200
        assert resp.json() == {"state": "starting", "backends": []}

    def test_unavailable_when_loader_cannot_start(self, client, monkeypatch,
                                                  driver):
        monkeypatch.setattr(driver, "_loader_up", lambda: False)
        monkeypatch.setattr(llama_cpp, "ensure_model_loader", lambda: False)
        resp = client.get("/api/loader/status")
        assert resp.status_code == 200
        assert resp.json()["state"] == "unavailable"

    def test_ok_with_backends_when_up(self, client, monkeypatch, driver):
        monkeypatch.setattr(driver, "_loader_up", lambda: True)
        backends = [{"id": "a/model", "running": True}]

        def fake_proxy(method, path, body=None, timeout=15.0):
            if path == "/health":
                return 200, {"status": "ok"}
            if path == "/admin/status":
                return 200, {"backends": backends}
            raise AssertionError(f"unexpected path {path}")

        monkeypatch.setattr(driver, "_proxy", fake_proxy)
        resp = client.get("/api/loader/status")
        assert resp.status_code == 200
        data = resp.json()
        assert data["state"] == "ok"
        assert data["backends"] == backends

    def test_agent_managed_stop_is_standby_not_degraded(
            self, client, monkeypatch, driver):
        monkeypatch.setattr(driver, "_loader_up", lambda: True)
        backends = [
            {"id": "a/model", "running": False, "manual_stop": True},
            {"id": "b/model", "running": True, "manual_stop": False},
        ]

        def fake_proxy(method, path, body=None, timeout=15.0):
            if path == "/health":
                return 200, {"status": "degraded"}
            if path == "/admin/status":
                return 200, {"backends": backends}
            raise AssertionError(f"unexpected path {path}")

        monkeypatch.setattr(driver, "_proxy", fake_proxy)
        data = client.get("/api/loader/status").json()
        assert data["state"] == "ok"
        assert data["managed_standby"] == ["a/model"]

    def test_lazy_backend_that_failed_to_boot_is_degraded(
            self, client, monkeypatch, driver):
        monkeypatch.setattr(driver, "_loader_up", lambda: True)
        backends = [
            {"id": "a/model", "running": False, "manual_stop": False,
             "lazy": True, "last_error": "exited during load (code 1)"},
            {"id": "b/model", "running": True, "manual_stop": False,
             "lazy": False, "last_error": ""},
        ]

        def fake_proxy(method, path, body=None, timeout=15.0):
            if path == "/admin/status":
                return 200, {"backends": backends}
            raise AssertionError(f"unexpected path {path}")

        monkeypatch.setattr(driver, "_proxy", fake_proxy)
        data = client.get("/api/loader/status").json()
        assert data["state"] == "degraded"
        assert data["failed"] == ["a/model"]


class TestConfig:
    def test_get_reads_models_json_from_disk(self, client, cfg_file,
                                             monkeypatch, driver):
        monkeypatch.setattr(driver, "_loader_up", lambda: False)
        resp = client.get("/api/loader/config")
        assert resp.status_code == 200
        data = resp.json()
        assert data["backends"][0]["id"] == "a/model"

    def test_get_follows_the_running_loader_config(self, client, monkeypatch,
                                                   driver):
        """A loader started with an explicit --config is the one to show."""
        monkeypatch.setattr(driver, "_loader_up", lambda: True)
        seen = {}

        def fake_proxy(method, path, body=None, timeout=15.0):
            seen.update(method=method, path=path)
            return 200, {"backends": [{"id": "live/model", "port": 1251}]}

        monkeypatch.setattr(driver, "_proxy", fake_proxy)
        resp = client.get("/api/loader/config")
        assert resp.status_code == 200
        assert resp.json()["backends"][0]["id"] == "live/model"
        assert seen == {"method": "GET", "path": "/admin/config"}

    def test_get_falls_back_to_disk_when_loader_config_fails(
            self, client, cfg_file, monkeypatch, driver):
        monkeypatch.setattr(driver, "_loader_up", lambda: True)

        def failing_proxy(method, path, body=None, timeout=15.0):
            raise RuntimeError("connection reset")

        monkeypatch.setattr(driver, "_proxy", failing_proxy)
        resp = client.get("/api/loader/config")
        assert resp.status_code == 200
        assert resp.json()["backends"][0]["id"] == "a/model"

    def test_get_missing_file_is_404(self, client, tmp_path, monkeypatch,
                                     driver):
        monkeypatch.setattr(driver, "_loader_up", lambda: False)
        monkeypatch.setattr(driver, "_config_path",
                            lambda: tmp_path / "nope.json")
        resp = client.get("/api/loader/config")
        assert resp.status_code == 404

    def test_put_rejects_non_list_backends(self, client):
        resp = client.put("/api/loader/config", json={"backends": {}})
        assert resp.status_code == 400

    def test_put_writes_file_when_loader_down(self, client, cfg_file,
                                              monkeypatch, driver):
        monkeypatch.setattr(driver, "_loader_up", lambda: False)
        body = {"backends": [
            {"id": "a/model", "port": 1251, "gpu": 0, "enabled": True},
            {"id": "b/model", "port": 1252, "gpu": 1, "enabled": False},
        ]}
        resp = client.put("/api/loader/config", json=body)
        assert resp.status_code == 200
        assert resp.json()["status"] == "saved"
        saved = json.loads(cfg_file.read_text(encoding="utf-8"))
        assert [b["id"] for b in saved["backends"]] == ["a/model", "b/model"]

    def test_put_rejects_duplicate_ids_when_loader_down(
            self, client, cfg_file, monkeypatch, driver):
        monkeypatch.setattr(driver, "_loader_up", lambda: False)
        body = {"backends": [
            {"id": "a/model", "port": 1251},
            {"id": "a/model", "port": 1252},
        ]}
        resp = client.put("/api/loader/config", json=body)
        assert resp.status_code == 422
        assert "duplicate" in resp.json()["detail"]

    def test_put_rejects_empty_id_when_loader_down(
            self, client, cfg_file, monkeypatch, driver):
        monkeypatch.setattr(driver, "_loader_up", lambda: False)
        resp = client.put("/api/loader/config",
                          json={"backends": [{"id": "  ", "port": 1}]})
        assert resp.status_code == 422

    def test_put_proxies_to_loader_when_up(self, client, monkeypatch, driver):
        monkeypatch.setattr(driver, "_loader_up", lambda: True)
        seen = {}

        def fake_proxy(method, path, body=None, timeout=15.0):
            seen["method"], seen["path"], seen["body"] = method, path, body
            return 200, {"status": "saved"}

        monkeypatch.setattr(driver, "_proxy", fake_proxy)
        body = {"backends": [{"id": "a/model", "port": 1251}]}
        resp = client.put("/api/loader/config", json=body)
        assert resp.status_code == 200
        assert resp.json() == {"status": "saved"}
        assert seen == {"method": "PUT", "path": "/admin/config",
                        "body": body}


class TestGpus:
    def test_passthrough_when_loader_up(self, client, monkeypatch, driver):
        monkeypatch.setattr(driver, "_loader_up", lambda: True)
        gpus = {"gpus": [{"index": 0, "name": "RTX 4080",
                          "total_mib": 16375, "free_mib": 15000}]}
        monkeypatch.setattr(driver, "_proxy",
                            lambda m, p, body=None, timeout=15.0:
                            (200, gpus))
        resp = client.get("/api/loader/gpus")
        assert resp.status_code == 200
        assert resp.json() == gpus

    def test_empty_when_loader_down_and_no_binary(
            self, client, tmp_path, monkeypatch, driver):
        monkeypatch.setattr(driver, "_loader_up", lambda: False)
        monkeypatch.setattr(llama_cpp, "_loader_dir", lambda: tmp_path)
        resp = client.get("/api/loader/gpus")
        assert resp.status_code == 200
        assert resp.json() == {"gpus": []}


class TestReload:
    def test_proxies_reload_when_up(self, client, monkeypatch, driver):
        monkeypatch.setattr(driver, "_loader_up", lambda: True)
        monkeypatch.setattr(driver, "_proxy",
                            lambda m, p, body=None, timeout=15.0:
                            (200, {"status": "reloading"}))
        resp = client.post("/api/loader/reload")
        assert resp.status_code == 200
        assert resp.json() == {"status": "reloading"}

    def test_starts_loader_when_down(self, client, monkeypatch, driver):
        monkeypatch.setattr(driver, "_loader_up", lambda: False)
        monkeypatch.setattr(llama_cpp, "ensure_model_loader", lambda: True)
        resp = client.post("/api/loader/reload")
        assert resp.status_code == 200
        assert resp.json() == {"status": "starting"}


class TestBrowseGgufs:
    def test_lists_ggufs_recursively(self, client, tmp_path):
        (tmp_path / "org" / "model-a").mkdir(parents=True)
        (tmp_path / "org" / "model-a" / "a.gguf").write_bytes(b"x" * 100)
        (tmp_path / "b.gguf").write_bytes(b"y" * 200)
        (tmp_path / "notes.txt").write_text("not a model")
        resp = client.get(f"/api/loader/browse-ggufs?root={tmp_path}")
        assert resp.status_code == 200
        data = resp.json()
        names = [f["name"] for f in data["files"]]
        assert sorted(names) == ["a.gguf", "b.gguf"]
        assert all(f["path"].find("\\") == -1 for f in data["files"])

    def test_missing_root_returns_empty(self, client, tmp_path):
        resp = client.get(
            f"/api/loader/browse-ggufs?root={tmp_path / 'nope'}")
        assert resp.status_code == 200
        assert resp.json()["files"] == []

    def test_skips_non_first_shards(self, client, tmp_path):
        (tmp_path / "big-00001-of-00002.gguf").write_bytes(b"x")
        (tmp_path / "big-00002-of-00002.gguf").write_bytes(b"x")
        resp = client.get(f"/api/loader/browse-ggufs?root={tmp_path}")
        names = [f["name"] for f in resp.json()["files"]]
        assert names == ["big-00001-of-00002.gguf"]


class TestBackendActions:
    def test_start_proxies_with_slashed_id(self, client, monkeypatch, driver):
        monkeypatch.setattr(driver, "_loader_up", lambda: True)
        seen = {}

        def fake_proxy(method, path, body=None, timeout=15.0):
            seen["method"], seen["path"] = method, path
            return 200, {"id": "qwen/qwen3.8-27b", "running": True}

        monkeypatch.setattr(driver, "_proxy", fake_proxy)
        resp = client.post(
            "/api/loader/backends/qwen/qwen3.8-27b/start")
        assert resp.status_code == 200
        assert resp.json()["running"] is True
        assert seen == {"method": "POST",
                        "path": "/admin/backends/qwen/qwen3.8-27b/start"}

    def test_stop_proxies(self, client, monkeypatch, driver):
        monkeypatch.setattr(driver, "_loader_up", lambda: True)
        monkeypatch.setattr(driver, "_proxy",
                            lambda m, p, body=None, timeout=15.0:
                            (200, {"id": "a/model", "running": False}))
        resp = client.post("/api/loader/backends/a/model/stop")
        assert resp.status_code == 200
        assert resp.json()["running"] is False

    def test_start_when_loader_down_starts_it(self, client, monkeypatch,
                                              driver):
        monkeypatch.setattr(driver, "_loader_up", lambda: False)
        monkeypatch.setattr(llama_cpp, "ensure_model_loader", lambda: True)
        resp = client.post("/api/loader/backends/a/model/start")
        assert resp.status_code == 200
        assert resp.json() == {"status": "starting"}


class TestCapabilities:
    def test_reports_active_driver(self, client):
        resp = client.get("/api/loader/capabilities")
        assert resp.status_code == 200
        data = resp.json()
        assert data["active"] == "llama_cpp"
        assert data["capabilities"]["formats"] == ["gguf"]
        assert any(d["type_id"] == "llama_cpp" for d in data["drivers"])

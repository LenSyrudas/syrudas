"""Tests for the Ollama loader driver - fakes at the HTTP boundary only."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import loaders  # noqa: E402
from server.loaders import ollama as ollama_mod  # noqa: E402


@pytest.fixture
def driver():
    return loaders.get_driver("ollama")


@pytest.fixture
def api(driver, monkeypatch):
    """Replace the HTTP layer; calls records (method, path, body)."""
    calls = []

    def fake(method, path, body=None, timeout=10.0):
        calls.append((method, path, body))
        if path == "/api/version":
            return 200, {"version": "0.0.0"}
        if path == "/api/tags":
            return 200, {"models": [
                {"name": "llama3.1:8b", "size": 4_900_000_000},
                {"name": "qwen3:32b", "size": 20_000_000_000},
            ]}
        if path == "/api/ps":
            return 200, {"models": [{"name": "llama3.1:8b"}]}
        if path == "/api/generate":
            return 200, {}
        raise AssertionError(f"unexpected path {path}")

    monkeypatch.setattr(driver, "_api", fake)
    return calls


def test_status_merges_tags_and_ps(driver, api):
    status, payload = driver.status()
    assert status == 200
    assert payload["state"] == "ok"
    by_id = {b["id"]: b for b in payload["backends"]}
    assert by_id["llama3.1:8b"]["running"] is True
    assert by_id["qwen3:32b"]["running"] is False
    assert by_id["llama3.1:8b"]["size_gb"] == 4.9


def test_status_starts_server_when_down(driver, monkeypatch):
    monkeypatch.setattr(driver, "_ollama_up", lambda: False)
    monkeypatch.setattr(driver, "ensure_running", lambda: True)
    status, payload = driver.status()
    assert status == 200
    assert payload == {"state": "starting", "backends": []}


def test_capabilities_are_ollama_shaped(driver):
    caps = driver.capabilities()
    assert caps["gpu_pin"] is False
    assert caps["per_model_port"] is False
    assert caps["lazy_load"] is True


def test_start_loads_detached(driver, api, monkeypatch):
    spawned = []

    class FakeThread:
        def __init__(self, target, args, daemon):
            spawned.append((target, args, daemon))

        def start(self):
            pass

    monkeypatch.setattr(ollama_mod.threading, "Thread", FakeThread)
    status, payload = driver.backend_action("qwen3:32b", "start")
    assert status == 200
    assert payload["status"] == "loading"
    assert spawned == [(driver._load_model, ("qwen3:32b",), True)]


def test_stop_unloads_with_zero_keep_alive(driver, api):
    status, payload = driver.backend_action("llama3.1:8b", "stop")
    assert status == 200
    assert payload == {"id": "llama3.1:8b", "running": False}
    assert ("POST", "/api/generate",
            {"model": "llama3.1:8b", "keep_alive": 0}) in api


def test_save_config_is_refused(driver):
    status, payload = driver.save_config({"backends": []})
    assert status == 422
    assert "model store" in payload["detail"]


def test_get_config_derives_from_store(driver, api):
    status, payload = driver.get_config()
    assert status == 200
    assert [b["id"] for b in payload["backends"]] == [
        "llama3.1:8b", "qwen3:32b"]
    assert "read-only" in payload["note"]


def test_get_config_503_when_down(driver, monkeypatch):
    monkeypatch.setattr(driver, "_ollama_up", lambda: False)
    status, payload = driver.get_config()
    assert status == 503


def test_discover_returns_empty_with_note(driver):
    status, payload = driver.discover_models(None)
    assert status == 200
    assert payload["files"] == []
    assert payload["note"]


def test_reload_is_an_explained_noop(driver):
    status, payload = driver.reload()
    assert status == 200
    assert payload["status"] == "ok"
    assert "keep_alive" in payload["note"]


def test_gpus_maps_hardware_shape(driver, monkeypatch):
    monkeypatch.setattr(ollama_mod.hardware, "detect_hardware", lambda: {
        "gpus": [{"name": "RTX 4080", "vram_total_mb": 16375,
                  "vram_free_mb": 15000}],
    })
    status, payload = driver.gpus()
    assert status == 200
    assert payload["gpus"] == [{"index": 0, "name": "RTX 4080",
                                "total_mib": 16375, "free_mib": 15000}]


def test_ensure_running_spawns_serve(driver, monkeypatch):
    monkeypatch.delenv("SYRUDAS_OLLAMA_DISABLE", raising=False)
    monkeypatch.setattr(driver, "_ollama_up", lambda: False)
    monkeypatch.setattr(ollama_mod.shutil, "which", lambda name: "/usr/bin/ollama")
    calls = []

    class FakeProc:
        pid = 7

    monkeypatch.setattr(ollama_mod.subprocess, "Popen",
                        lambda cmd, **kw: calls.append(cmd) or FakeProc())
    assert driver.ensure_running() is True
    assert calls == [["/usr/bin/ollama", "serve"]]


def test_ensure_running_absent_binary_is_none(driver, monkeypatch):
    monkeypatch.delenv("SYRUDAS_OLLAMA_DISABLE", raising=False)
    monkeypatch.setattr(driver, "_ollama_up", lambda: False)
    monkeypatch.setattr(ollama_mod.shutil, "which", lambda name: None)
    assert driver.ensure_running() is None


def test_registry_lists_both_drivers():
    ids = {d.type_id for d in loaders.list_drivers()}
    assert {"llama_cpp", "ollama"} <= ids

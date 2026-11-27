"""Tests for server.model_loader (autostart of the local model server)."""
import json
import os
from pathlib import Path

import pytest

from server import model_loader


@pytest.fixture
def loader_dir(tmp_path, monkeypatch):
    d = tmp_path / "model-loader"
    d.mkdir()
    (d / "loader.py").write_text("# dummy")
    (d / "models.json").write_text(json.dumps({"router_port": 1299}))
    monkeypatch.setenv("SYRUDAS_MODEL_LOADER", str(d))
    monkeypatch.delenv("SYRUDAS_MODEL_LOADER_DISABLE", raising=False)
    return d


class FakeProc:
    pid = 4321


def test_spawns_when_not_running(loader_dir, monkeypatch):
    monkeypatch.setattr(model_loader, "_health_ok", lambda port: False)
    calls = []

    def fake_spawn(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return FakeProc()

    assert model_loader.ensure_model_loader(spawn=fake_spawn) is True
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert cmd[-1] == "loader.py"
    assert kwargs["cwd"] == str(loader_dir)


def test_no_spawn_when_already_serving(loader_dir, monkeypatch):
    monkeypatch.setattr(model_loader, "_health_ok", lambda port: True)
    calls = []
    assert model_loader.ensure_model_loader(
        spawn=lambda *a, **k: calls.append(a) or FakeProc()) is False
    assert calls == []


def test_missing_loader_dir_is_skipped(tmp_path, monkeypatch):
    monkeypatch.setenv("SYRUDAS_MODEL_LOADER", str(tmp_path / "nope"))
    assert model_loader.ensure_model_loader() is None


def test_disable_env_skips(loader_dir, monkeypatch):
    monkeypatch.setenv("SYRUDAS_MODEL_LOADER_DISABLE", "1")
    assert model_loader.ensure_model_loader() is None


def test_spawn_failure_never_raises(loader_dir, monkeypatch):
    monkeypatch.setattr(model_loader, "_health_ok", lambda port: False)

    def bad_spawn(*a, **k):
        raise OSError("no python")

    assert model_loader.ensure_model_loader(spawn=bad_spawn) is None


def test_port_comes_from_models_json(loader_dir):
    assert model_loader._loader_port(loader_dir) == 1299

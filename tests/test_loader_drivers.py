"""Tests for the loader driver registry (server.loaders)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import loaders  # noqa: E402
from server.loaders.base import LoaderDriver  # noqa: E402


def test_default_driver_is_llama_cpp(monkeypatch):
    monkeypatch.delenv("SYRUDAS_LOADER_DRIVER", raising=False)
    assert loaders.get_driver().type_id == "llama_cpp"


def test_unknown_driver_env_falls_back(monkeypatch):
    monkeypatch.setenv("SYRUDAS_LOADER_DRIVER", "nonsense")
    assert loaders.get_driver().type_id == "llama_cpp"


def test_driver_contract_shape():
    driver = loaders.get_driver()
    assert isinstance(driver, LoaderDriver)
    caps = driver.capabilities()
    for key in ("formats", "gpu_pin", "per_model_port", "lazy_load",
                "autostart", "editable_config"):
        assert key in caps


def test_register_adds_driver():
    class DummyDriver(LoaderDriver):
        type_id = "dummy_test"
        display_name = "Dummy"

        def up(self): return False
        def ensure_running(self): return None
        def status(self): return 200, {"state": "unavailable", "backends": []}
        def gpus(self): return 200, {"gpus": []}
        def get_config(self): return 404, {"detail": "none"}
        def save_config(self, body): return 400, {"detail": "none"}
        def reload(self): return 200, {"status": "unavailable"}
        def backend_action(self, bid, action):
            return 200, {"status": "unavailable"}
        def discover_models(self, root): return 200, {"root": "", "files": []}

    loaders.register(DummyDriver())
    try:
        assert loaders.get_driver("dummy_test").display_name == "Dummy"
        assert any(d.type_id == "dummy_test" for d in loaders.list_drivers())
    finally:
        loaders._DRIVERS.pop("dummy_test")

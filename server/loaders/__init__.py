"""Loader driver registry.

The model is a plugin; the thing that *serves* the model is one too. Drivers
register here and the routes dispatch through get_driver() without knowing
which runtime is active. Two builtin drivers ship (llama_cpp, ollama);
SYRUDAS_LOADER_DRIVER selects one by type_id, and an unknown value falls back
to llama_cpp with a warning rather than failing startup.

Unlike providers there is no drop-in plugins/ scan yet - drivers are imported
statically because a PyInstaller onefile bundle is invisible to pkgutil's
directory scanning (the same reason builtin provider adapters are static).
"""
import logging
import os

from .base import LoaderDriver
from .llama_cpp import LlamaCppDriver
from .ollama import OllamaDriver

log = logging.getLogger(__name__)

_DRIVERS: dict[str, LoaderDriver] = {}


def register(driver: LoaderDriver) -> None:
    _DRIVERS[driver.type_id] = driver


def get_driver(type_id: str | None = None) -> LoaderDriver:
    tid = type_id or os.environ.get("SYRUDAS_LOADER_DRIVER", "llama_cpp")
    driver = _DRIVERS.get(tid)
    if driver is None:
        log.warning("unknown loader driver %r - falling back to llama_cpp",
                    tid)
        driver = _DRIVERS["llama_cpp"]
    return driver


def list_drivers() -> list[LoaderDriver]:
    return list(_DRIVERS.values())


register(LlamaCppDriver())
register(OllamaDriver())

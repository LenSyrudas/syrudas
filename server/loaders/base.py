"""The loader contract: how Syrudas talks to a local model-serving runtime.

This mirrors server/providers/base.py in miniature. A provider plugin teaches
the app how to *talk to* a model; a loader driver teaches it how to *run* one
- start/stop processes, pin GPUs, discover weight files on disk, edit the
runtime's configuration. Everything above this contract (routes, dashboard)
speaks one vocabulary and never learns which runtime is underneath.

All methods are synchronous and return (http_status, payload) pairs so a
driver can pass an upstream error through unchanged; the route layer just
serializes. Drivers must never raise for operational failures - an absent or
broken runtime is a normal state, reported through the payload.
"""
from abc import ABC, abstractmethod
from typing import Any, Optional


class LoaderDriver(ABC):
    """One local model-serving runtime (llama.cpp, Ollama, vLLM, ...)."""

    type_id: str = ""
    display_name: str = ""

    def capabilities(self) -> dict:
        """What this runtime can do, so the dashboard renders the controls
        that exist rather than assuming every runtime works like llama.cpp.

        formats:          weight formats discover() can find (["gguf"], ...)
        gpu_pin:          models can be pinned to a specific GPU
        per_model_port:   each model is served on its own port
        lazy_load:        models boot on first use and idle-evict
        autostart:        ensure_running() can spawn the runtime
        editable_config:  the runtime's model list is edited through Syrudas
        """
        return {
            "formats": [],
            "gpu_pin": False,
            "per_model_port": False,
            "lazy_load": False,
            "autostart": False,
            "editable_config": False,
        }

    # --- lifecycle -------------------------------------------------------

    @abstractmethod
    def up(self) -> bool:
        """True when the runtime is answering its health endpoint."""

    @abstractmethod
    def ensure_running(self) -> Optional[bool]:
        """Start the runtime if absent. True = spawned, False = already up,
        None = disabled/missing. Never raises."""

    # --- queries and mutations --------------------------------------------

    @abstractmethod
    def status(self) -> tuple[int, dict]:
        """(200, {"state", "backends"}) - starting the runtime when down."""

    @abstractmethod
    def gpus(self) -> tuple[int, dict]:
        """(200, {"gpus": [...]}); works even while the runtime is down."""

    @abstractmethod
    def get_config(self) -> tuple[int, dict]:
        """The runtime's configuration, readable even while it is down."""

    @abstractmethod
    def save_config(self, body: dict) -> tuple[int, dict]:
        """Validate and persist configuration."""

    @abstractmethod
    def reload(self) -> tuple[int, dict]:
        """Restart models from the saved configuration."""

    @abstractmethod
    def backend_action(self, backend_id: str, action: str) -> tuple[int, dict]:
        """Start or stop one model. action is "start" or "stop"."""

    @abstractmethod
    def discover_models(self, root: Optional[str]) -> tuple[int, dict]:
        """List addable weight files under root (driver's default when None).

        Returns (200, {"root": str, "files": [{"path", "name", "size_gb"}]}).
        What counts as a model file is the driver's business - a GGUF shard
        for llama.cpp, a safetensors directory for vLLM - so the picker never
        learns the answer.
        """

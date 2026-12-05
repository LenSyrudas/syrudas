"""Ollama driver: the contract's second runtime, and the proof it generalizes.

Ollama inverts most of what the llama.cpp loader assumes, which is exactly why
it is a useful test of the contract:
  - one server on one port, not one process per model (per_model_port=False)
  - it places models on GPUs itself (gpu_pin=False)
  - models load on first request and evict after keep_alive (lazy_load=True)
  - the model store is opaque blobs - there is no models.json to edit and no
    weight files to browse, so config is read-only and discover returns empty
Start is asynchronous: the generate call that loads a model blocks until the
weights are in memory, which can take minutes, so it runs on a daemon thread
and the route answers immediately.
"""
import json
import logging
import os
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from typing import Any, Optional

from .. import hardware
from .base import LoaderDriver

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "http://127.0.0.1:11434"


class OllamaDriver(LoaderDriver):
    type_id = "ollama"
    display_name = "Ollama"

    def capabilities(self) -> dict:
        caps = super().capabilities()
        caps.update({
            "formats": [],          # models are pulled by name, not picked as files
            "gpu_pin": False,       # Ollama places models itself
            "per_model_port": False,
            "lazy_load": True,      # loads on demand, evicts after keep_alive
            "autostart": True,
            "editable_config": False,  # the model store is Ollama's own
        })
        return caps

    # --- internals ---------------------------------------------------------

    def _base_url(self) -> str:
        return os.environ.get("OLLAMA_HOST", DEFAULT_BASE_URL).rstrip("/")

    def _api(self, method: str, path: str, body: Optional[dict] = None,
             timeout: float = 10.0) -> Any:
        """Call the Ollama API. Returns (status_code, parsed_json)."""
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            self._base_url() + path, method=method, data=data,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}

    def _ollama_up(self) -> bool:
        try:
            self._api("GET", "/api/version", timeout=2)
            return True
        except Exception:
            return False

    def _load_model(self, model: str) -> None:
        """Detached model load: an empty generate with keep_alive pulls the
        weights into memory and holds them there. Runs on a daemon thread
        because this call blocks until the load finishes."""
        try:
            self._api("POST", "/api/generate",
                      body={"model": model, "keep_alive": "10m"},
                      timeout=600)
        except Exception:
            log.warning("Ollama load of %s failed", model, exc_info=True)

    # --- contract ------------------------------------------------------------

    def up(self) -> bool:
        return self._ollama_up()

    def ensure_running(self) -> Optional[bool]:
        """Start `ollama serve` when the API is not answering.

        Same rules as the llama.cpp loader autostart: never block, never
        start a second copy, never raise - a missing Ollama install is a
        normal state. SYRUDAS_OLLAMA_DISABLE=1 opts out.
        """
        if os.environ.get("SYRUDAS_OLLAMA_DISABLE") == "1":
            return None
        if self._ollama_up():
            return False
        exe = shutil.which("ollama")
        if not exe:
            log.info("ollama not on PATH - skipping autostart")
            return None
        kwargs: dict = {}
        if os.name == "nt":
            kwargs["creationflags"] = (
                subprocess.CREATE_NO_WINDOW
                | subprocess.CREATE_NEW_PROCESS_GROUP)
        try:
            proc = subprocess.Popen([exe, "serve"], **kwargs)
            log.info("ollama serve spawned (pid %d)", proc.pid)
            return True
        except OSError as exc:
            log.warning("could not start ollama: %s", exc)
            return None

    def status(self) -> tuple[int, dict]:
        if not self._ollama_up():
            spawned = self.ensure_running()
            return 200, {"state": "starting" if spawned else "unavailable",
                         "backends": []}
        try:
            _, tags = self._api("GET", "/api/tags")
            _, ps = self._api("GET", "/api/ps")
            running = {m.get("name") for m in ps.get("models", [])}
            backends = [{
                "id": m.get("name"),
                "running": m.get("name") in running,
                "size_gb": round((m.get("size") or 0) / 1e9, 1),
            } for m in tags.get("models", []) if m.get("name")]
            return 200, {"state": "ok", "backends": backends}
        except Exception as exc:
            return 502, {"state": "error", "error": str(exc)}

    def gpus(self) -> tuple[int, dict]:
        """GPU inventory via the shared hardware probe. Ollama places models
        itself, so this is informational - there is nothing to pin."""
        try:
            gpus = hardware.detect_hardware()["gpus"]
        except Exception as exc:  # detect_hardware never raises; belt+braces
            return 502, {"detail": str(exc)}
        return 200, {"gpus": [
            {"index": i, "name": g.get("name"),
             "total_mib": g.get("vram_total_mb"),
             "free_mib": g.get("vram_free_mb")}
            for i, g in enumerate(gpus)]}

    def get_config(self) -> tuple[int, dict]:
        """Ollama's 'config' is its model store; derived, read-only."""
        if not self._ollama_up():
            return 503, {"detail": "Ollama is not running"}
        try:
            _, tags = self._api("GET", "/api/tags")
            backends = [{"id": m.get("name"),
                         "size_gb": round((m.get("size") or 0) / 1e9, 1),
                         "enabled": True}
                        for m in tags.get("models", []) if m.get("name")]
            return 200, {"backends": backends,
                         "note": "derived from Ollama's model store; "
                                 "read-only"}
        except Exception as exc:
            return 502, {"detail": str(exc)}

    def save_config(self, body: dict) -> tuple[int, dict]:
        return 422, {"detail": "Ollama manages its own model store - add "
                               "models with the cookbook or `ollama pull`, "
                               "not by editing config"}

    def reload(self) -> tuple[int, dict]:
        # there is no config file to reload; loaded models follow keep_alive
        return 200, {"status": "ok",
                     "note": "Ollama has no config to reload; models load "
                             "on demand and evict after keep_alive"}

    def backend_action(self, backend_id: str, action: str) -> tuple[int, dict]:
        if not self._ollama_up():
            spawned = self.ensure_running()
            return 200, {"status": "starting" if spawned else "unavailable"}
        if action == "start":
            threading.Thread(target=self._load_model, args=(backend_id,),
                             daemon=True).start()
            return 200, {"id": backend_id, "status": "loading",
                         "running": False}
        try:
            # keep_alive: 0 unloads the model from memory
            self._api("POST", "/api/generate",
                      body={"model": backend_id, "keep_alive": 0},
                      timeout=30)
            return 200, {"id": backend_id, "running": False}
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read().decode("utf-8"))
            except Exception:
                detail = {"detail": str(e)}
            if "error" in detail and "detail" not in detail:
                detail = {"detail": detail["error"]}
            return e.code, detail
        except Exception as exc:
            return 502, {"detail": str(exc)}

    def discover_models(self, root: Optional[str]) -> tuple[int, dict]:
        return 200, {"root": "", "files": [],
                     "note": "Ollama pulls models by name into its own "
                             "store; there are no local weight files to pick"}

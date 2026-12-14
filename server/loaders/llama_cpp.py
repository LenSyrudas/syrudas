"""llama.cpp driver: the model-loader service plus its GGUF specifics.

The runtime is the external model-loader (one llama-server process per model
in models.json). All knowledge of that service - its admin API, its on-disk
config, the llama-server --list-devices output, the GGUF shard naming - lives
in this file and nowhere else.

Autostart itself stays in server.model_loader; this driver is its only
caller-facing wrapper.
"""
import json
import logging
import os
import re
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

from ..model_loader import (
    _loader_config_path, _loader_dir, _loader_port, ensure_model_loader,
)
from .base import LoaderDriver

log = logging.getLogger(__name__)


def _gguf_root() -> Path:
    return Path(os.environ.get("SYRUDAS_GGUF_ROOT", r"D:\LLMs"))


# multi-part GGUFs (foo-00001-of-00002.gguf) load via their first shard -
# llama.cpp finds the rest itself, so only shard 1 is a picker entry
_SHARD = re.compile(r"-(\d{5})-of-\d{5}\.gguf$", re.IGNORECASE)


class LlamaCppDriver(LoaderDriver):
    type_id = "llama_cpp"
    display_name = "llama.cpp (model-loader)"

    def capabilities(self) -> dict:
        caps = super().capabilities()
        caps.update({
            "formats": ["gguf"],
            "gpu_pin": True,
            "per_model_port": True,
            "lazy_load": True,
            "autostart": True,
            "editable_config": True,
        })
        return caps

    # --- internals --------------------------------------------------------

    def _config_path(self) -> Path:
        return _loader_config_path(_loader_dir())

    def _proxy(self, method: str, path: str, body: Optional[dict] = None,
               timeout: float = 15.0) -> Any:
        """Call the loader admin API. Returns (status_code, parsed_json)."""
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            f"http://127.0.0.1:{_loader_port(_loader_dir())}{path}",
            method=method, data=data,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def _loader_up(self) -> bool:
        try:
            self._proxy("GET", "/health", timeout=2)
            return True
        except Exception:
            return False

    def _starting_or_unavailable(self) -> tuple[int, dict]:
        spawned = ensure_model_loader()
        return 200, {"status": "starting" if spawned else "unavailable"}

    @staticmethod
    def _http_error(exc: urllib.error.HTTPError) -> tuple[int, dict]:
        # normalize the loader's {"error": ...} to FastAPI's {"detail": ...}
        try:
            detail = json.loads(exc.read().decode("utf-8"))
            if "error" in detail and "detail" not in detail:
                detail = {"detail": detail["error"]}
        except Exception:
            detail = {"detail": str(exc)}
        return exc.code, detail

    # --- contract -----------------------------------------------------------

    def up(self) -> bool:
        return self._loader_up()

    def ensure_running(self) -> Optional[bool]:
        return ensure_model_loader()

    def status(self) -> tuple[int, dict]:
        if not self._loader_up():
            spawned = ensure_model_loader()
            return 200, {"state": "starting" if spawned else "unavailable",
                         "backends": []}
        try:
            _, status = self._proxy("GET", "/admin/status")
            backends = status.get("backends", [])
            standby = [b.get("id") for b in backends
                       if b.get("manual_stop") and not b.get("running")]
            # Lazy backends are standby by design, but one that actually
            # failed to boot (last_error set) is not healthy. Hot backends
            # that are down are failures unless the user stopped them.
            failed = [b.get("id") for b in backends
                      if not b.get("running") and not b.get("manual_stop")
                      and (not b.get("lazy") or b.get("last_error"))]
            state = "degraded" if failed else "ok"
            return 200, {"state": state, "backends": backends,
                         "managed_standby": standby, "failed": failed}
        except Exception as exc:
            return 502, {"state": "error", "error": str(exc)}

    def gpus(self) -> tuple[int, dict]:
        """GPU inventory (via the loader when up, direct probe otherwise)."""
        if self._loader_up():
            try:
                return self._proxy("GET", "/admin/gpus", timeout=30)
            except Exception as exc:
                log.warning("loader /admin/gpus failed: %s", exc)
        exe = _loader_dir() / "bin" / "llama-server.exe"
        if not exe.is_file():
            return 200, {"gpus": []}
        try:
            out = subprocess.run([str(exe), "--list-devices"],
                                 capture_output=True, text=True, timeout=30,
                                 cwd=str(exe.parent))
            gpus = []
            for line in (out.stdout + out.stderr).splitlines():
                line = line.strip()
                if not line.startswith("CUDA"):
                    continue
                try:
                    idx = int(line.split(":", 1)[0].removeprefix("CUDA"))
                    rest = line.split(":", 1)[1].strip()
                    name = rest.split("(", 1)[0].strip()
                    nums = [int(s) for s in
                            rest.split("(", 1)[1].replace("MiB", "")
                            .replace(")", "").replace("free", "")
                            .replace(",", "").split()]
                    gpus.append({"index": idx, "name": name,
                                 "total_mib": nums[0],
                                 "free_mib": nums[1] if len(nums) > 1 else None})
                except (ValueError, IndexError):
                    continue
            return 200, {"gpus": gpus}
        except Exception as exc:
            return 502, {"detail": str(exc)}

    def get_config(self) -> tuple[int, dict]:
        """The models.json the loader is actually running.

        Saving already follows the loader through /admin/config, so reading
        the default file here would show a config the running loader never
        loaded — and the dashboard would then save those stale contents back
        over the live one. Disk stays the source when the loader is down,
        which keeps the file editable offline.
        """
        if self._loader_up():
            try:
                _, data = self._proxy("GET", "/admin/config", timeout=15)
                return 200, data
            except Exception as exc:  # noqa: BLE001 - fall back to disk
                log.warning("loader /admin/config failed: %s", exc)
        try:
            return 200, json.loads(
                self._config_path().read_text(encoding="utf-8"))
        except OSError:
            return 404, {"detail": "models.json not found"}
        except ValueError:
            return 500, {"detail": "models.json is not valid JSON"}

    def save_config(self, body: dict) -> tuple[int, dict]:
        """Validate + save models.json (through the loader when it's up)."""
        backends = body.get("backends")
        if not isinstance(backends, list):
            return 400, {"detail": "'backends' must be a list"}
        if self._loader_up():
            try:
                return self._proxy("PUT", "/admin/config", body=body,
                                   timeout=15)
            except urllib.error.HTTPError as e:
                return self._http_error(e)
            except Exception as exc:
                return 502, {"detail": str(exc)}
        # Loader down: minimal structural check, then write the file directly.
        ids = set()
        for b in backends:
            if not isinstance(b.get("id"), str) or not b["id"].strip():
                return 422, {"detail": "every backend needs a non-empty 'id'"}
            if b["id"] in ids:
                return 422, {"detail": f"duplicate backend id '{b['id']}'"}
            ids.add(b["id"])
        self._config_path().write_text(json.dumps(body, indent=2),
                                       encoding="utf-8")
        return 200, {"status": "saved", "backends": len(backends),
                     "note": "loader was down; changes apply on next start"}

    def reload(self) -> tuple[int, dict]:
        """Restart all backends from the saved config (long: models reload)."""
        if not self._loader_up():
            return self._starting_or_unavailable()
        try:
            _, data = self._proxy("POST", "/admin/reload", timeout=600)
            return 200, data
        except Exception as exc:
            return 502, {"detail": str(exc)}

    def backend_action(self, backend_id: str, action: str) -> tuple[int, dict]:
        """Shared start/stop. The routes use a path converter, so slashes in
        ids like 'qwen/qwen3.8-27b' pass through as-is."""
        if not self._loader_up():
            return self._starting_or_unavailable()
        try:
            _, data = self._proxy(
                "POST", f"/admin/backends/{backend_id}/{action}", timeout=30)
            return 200, data
        except urllib.error.HTTPError as e:
            return self._http_error(e)
        except Exception as exc:
            return 502, {"detail": str(exc)}

    def discover_models(self, root: Optional[str]) -> tuple[int, dict]:
        """List .gguf files under the models root for the add-model picker.
        root overrides the default (env SYRUDAS_GGUF_ROOT or D:\\LLMs) but
        must be an existing directory."""
        base = Path(root) if root else _gguf_root()
        if not base.is_dir():
            return 200, {"root": str(base), "files": []}
        files = []
        try:
            for p in sorted(base.rglob("*.gguf")):
                m = _SHARD.search(p.name)
                if m and m.group(1) != "00001":
                    continue
                try:
                    size = p.stat().st_size
                except OSError:
                    continue
                files.append({
                    "path": str(p).replace("\\", "/"),
                    "name": p.name,
                    "size_gb": round(size / 1e9, 1),
                })
                if len(files) >= 500:
                    break
        except OSError as exc:
            return 502, {"detail": str(exc)}
        return 200, {"root": str(base).replace("\\", "/"), "files": files}

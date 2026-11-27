"""Proxy for the local model-loader's admin API.

The dashboard talks same-origin to these routes; they forward to the
model-loader (and start it when needed). Config reads come straight from
models.json on disk so the dashboard works even while the loader is down.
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

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from ..model_loader import _loader_dir, _loader_port, ensure_model_loader

log = logging.getLogger(__name__)

router = APIRouter(prefix="/loader", tags=["loader"])


def _port() -> int:
    return _loader_port(_loader_dir())


def _proxy(method: str, path: str, body: Optional[dict] = None,
           timeout: float = 15.0) -> Any:
    """Call the loader admin API. Returns (status_code, parsed_json)."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{_port()}{path}", method=method, data=data,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _loader_up() -> bool:
    try:
        _proxy("GET", "/health", timeout=2)
        return True
    except Exception:
        return False


def _config_path():
    return _loader_dir() / "models.json"


@router.get("/status")
async def loader_status():
    """Router + per-backend status; starts the loader when it's down."""
    if not _loader_up():
        spawned = ensure_model_loader()
        return {"state": "starting" if spawned else "unavailable",
                "backends": []}
    try:
        _, health = _proxy("GET", "/health")
        _, status = _proxy("GET", "/admin/status")
        return {"state": health.get("status", "ok"),
                "backends": status.get("backends", [])}
    except Exception as exc:
        return JSONResponse({"state": "error", "error": str(exc)},
                            status_code=502)


@router.get("/gpus")
async def loader_gpus():
    """GPU inventory (via the loader when up, direct probe otherwise)."""
    if _loader_up():
        try:
            _, data = _proxy("GET", "/admin/gpus", timeout=30)
            return data
        except Exception as exc:
            log.warning("loader /admin/gpus failed: %s", exc)
    exe = _loader_dir() / "bin" / "llama-server.exe"
    if not exe.is_file():
        return {"gpus": []}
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
        return {"gpus": gpus}
    except Exception as exc:
        return JSONResponse({"detail": str(exc)}, status_code=502)


@router.get("/config")
async def loader_config():
    """models.json straight from disk — editable even with the loader down."""
    try:
        return json.loads(_config_path().read_text(encoding="utf-8"))
    except OSError:
        return JSONResponse({"detail": "models.json not found"},
                            status_code=404)
    except ValueError:
        return JSONResponse({"detail": "models.json is not valid JSON"},
                            status_code=500)


@router.put("/config")
async def loader_save_config(body: dict):
    """Validate + save models.json (through the loader when it's up)."""
    backends = body.get("backends")
    if not isinstance(backends, list):
        return JSONResponse({"detail": "'backends' must be a list"},
                            status_code=400)
    if _loader_up():
        try:
            status, data = _proxy("PUT", "/admin/config", body=body,
                                  timeout=15)
            return JSONResponse(data, status_code=status)
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read().decode("utf-8"))
                # normalize the loader's {"error": ...} to FastAPI's detail
                if "error" in detail and "detail" not in detail:
                    detail = {"detail": detail["error"]}
            except Exception:
                detail = {"detail": str(e)}
            return JSONResponse(detail, status_code=e.code)
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=502)
    # Loader down: minimal structural check, then write the file directly.
    ids = set()
    for b in backends:
        if not isinstance(b.get("id"), str) or not b["id"].strip():
            return JSONResponse(
                {"detail": "every backend needs a non-empty 'id'"},
                status_code=422)
        if b["id"] in ids:
            return JSONResponse(
                {"detail": f"duplicate backend id '{b['id']}'"},
                status_code=422)
        ids.add(b["id"])
    _config_path().write_text(json.dumps(body, indent=2), encoding="utf-8")
    return {"status": "saved", "backends": len(backends),
            "note": "loader was down; changes apply on next start"}


@router.post("/reload")
async def loader_reload():
    """Restart all backends from the saved config (long: models reload)."""
    if not _loader_up():
        spawned = ensure_model_loader()
        return {"status": "starting" if spawned else "unavailable"}
    try:
        _, data = _proxy("POST", "/admin/reload", timeout=600)
        return data
    except Exception as exc:
        return JSONResponse({"detail": str(exc)}, status_code=502)


def _gguf_root() -> Path:
    return Path(os.environ.get("SYRUDAS_GGUF_ROOT", r"D:\LLMs"))


@router.get("/browse-ggufs")
async def loader_browse_ggufs(root: Optional[str] = None):
    """List .gguf files under the models root for the dashboard's
    add-model picker. `root` overrides the default (env SYRUDAS_GGUF_ROOT
    or D:\\LLMs) but must be an existing directory."""
    base = Path(root) if root else _gguf_root()
    if not base.is_dir():
        return {"root": str(base), "files": []}
    files = []
    # multi-part GGUFs (foo-00001-of-00002.gguf) load via their first shard
    # — llama.cpp finds the rest itself, so only shard 1 is a picker entry
    shard = re.compile(r"-(\d{5})-of-\d{5}\.gguf$", re.IGNORECASE)
    try:
        for p in sorted(base.rglob("*.gguf")):
            m = shard.search(p.name)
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
        return JSONResponse({"detail": str(exc)}, status_code=502)
    return {"root": str(base).replace("\\", "/"), "files": files}


def _proxy_backend_action(bid: str, action: str):
    """Shared start/stop proxy. The loader routes use a path converter,
    so slashes in ids like 'qwen/qwen3.8-27b' pass through as-is."""
    if not _loader_up():
        spawned = ensure_model_loader()
        return {"status": "starting" if spawned else "unavailable"}
    try:
        _, data = _proxy("POST", f"/admin/backends/{bid}/{action}",
                         timeout=30)
        return data
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode("utf-8"))
            if "error" in detail and "detail" not in detail:
                detail = {"detail": detail["error"]}
        except Exception:
            detail = {"detail": str(e)}
        return JSONResponse(detail, status_code=e.code)
    except Exception as exc:
        return JSONResponse({"detail": str(exc)}, status_code=502)


@router.post("/backends/{bid:path}/start")
async def loader_start_backend(bid: str):
    """Start one backend (health polling happens in the background)."""
    return _proxy_backend_action(bid, "start")


@router.post("/backends/{bid:path}/stop")
async def loader_stop_backend(bid: str):
    """Stop one backend; the loader's watchdog leaves it down."""
    return _proxy_backend_action(bid, "stop")

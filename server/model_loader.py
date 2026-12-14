"""Auto-start the local model loader alongside Syrudas.

The model loader (D:\\Local Projects\\model-loader) serves the swarm's
models with per-GPU pinning. Syrudas brings it up on startup when it is
not already answering, so the swarm is usable the moment the app opens.

Design rules:
- Never blocks app startup: one quick health probe, then a detached spawn.
- Never starts a second copy: an answering /health means leave it alone.
- Never kills it on shutdown: the loader is a shared service, other
  clients (and the next Syrudas launch) keep using it.

Environment:
- SYRUDAS_MODEL_LOADER: loader directory (default D:/Local Projects/model-loader)
- SYRUDAS_MODEL_LOADER_CONFIG: explicit models.json override
- SYRUDAS_MODEL_LOADER_DISABLE=1: opt out entirely
"""
import json
import logging
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

DEFAULT_LOADER_PATH = r"D:/Local Projects/model-loader"
DEFAULT_PORT = 1240


def _loader_dir() -> Path:
    return Path(os.environ.get("SYRUDAS_MODEL_LOADER", DEFAULT_LOADER_PATH))


def _workspace_config_path() -> Path:
    """The lifecycle config that ships with this repo's diagnostics."""
    return (Path(__file__).resolve().parent.parent
            / "diagnostics" / "gpu-routing" / "models.json")


def _loader_config_path(loader_dir: Path) -> Path:
    """Pick the config file an auto-started loader should serve.

    The loader's own models.json is canonical: it is the file the Models
    dashboard edits and the one this machine's GPU layout was tuned against.
    The workspace copy under diagnostics/ is a scratch experiment, so it is
    only a fallback for the standard loader directory when that directory has
    no config yet. An explicit override always wins.
    """
    override = os.environ.get("SYRUDAS_MODEL_LOADER_CONFIG")
    if override:
        return Path(override)
    own = loader_dir / "models.json"
    if own.is_file():
        return own
    if loader_dir == Path(DEFAULT_LOADER_PATH):
        workspace = _workspace_config_path()
        if workspace.is_file():
            return workspace
    return own


def _loader_port(loader_dir: Path) -> int:
    try:
        data = json.loads(_loader_config_path(loader_dir).read_text(
            encoding="utf-8"))
        return int(data.get("router_port", DEFAULT_PORT))
    except (OSError, ValueError):
        return DEFAULT_PORT


def _health_ok(port: int) -> bool:
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/health", timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False


def _python_cmd() -> list:
    """Interpreter to run the loader with.

    Same constraint as the swarm spawn: inside the frozen exe sys.executable
    is SyrudasAI.exe itself, so fall back to a real Python. The loader needs
    fastapi/uvicorn/httpx installed in whichever interpreter is found.
    """
    if not getattr(sys, "frozen", False):
        return [sys.executable]
    override = os.environ.get("SYRUDAS_LOADER_PYTHON")
    if override:
        return [override]
    py = shutil.which("py")
    if py:
        return [py, "-3"]
    for name in ("python", "python3"):
        exe = shutil.which(name)
        if exe:
            return [exe]
    return [sys.executable]


def ensure_model_loader(spawn=subprocess.Popen) -> Optional[bool]:
    """Start the model loader if it is not already serving.

    Returns True when a new loader was spawned, False when one was already
    running, and None when autostart is disabled or the loader directory
    is missing. Never raises: a loader problem must not stop the app.
    """
    if os.environ.get("SYRUDAS_MODEL_LOADER_DISABLE") == "1":
        log.info("model loader autostart disabled")
        return None
    loader_dir = _loader_dir()
    if not (loader_dir / "loader.py").is_file():
        log.info("model loader not found at %s — skipping autostart",
                 loader_dir)
        return None
    port = _loader_port(loader_dir)
    if _health_ok(port):
        log.info("model loader already serving on :%d", port)
        return False
    try:
        (loader_dir / "logs").mkdir(exist_ok=True)
        log_fh = open(loader_dir / "logs" / "router.log", "ab")
        kwargs = {}
        if os.name == "nt":
            # detach from our console/process group so closing Syrudas (or
            # its console) never takes the loader down with it
            kwargs["creationflags"] = (
                subprocess.CREATE_NO_WINDOW
                | subprocess.CREATE_NEW_PROCESS_GROUP)
        config_path = _loader_config_path(loader_dir)
        cmd = [*_python_cmd(), "loader.py"]
        if config_path != loader_dir / "models.json":
            cmd += ["--config", str(config_path)]
        proc = spawn(cmd, cwd=str(loader_dir),
                     stdout=log_fh, stderr=subprocess.STDOUT,
                     **kwargs)
        log.info("model loader spawned (pid %d, port %d) — backends follow "
                 "their configured startup policy", proc.pid, port)
        return True
    except Exception as exc:  # noqa: BLE001 - autostart must never crash us
        log.warning("could not start the model loader: %s", exc)
        return None

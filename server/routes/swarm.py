"""Talk to the external codex-agent swarm directly.

The swarm is a separate CLI (``main.py``) that emits one JSON event per
stdout line. We spawn it as a subprocess and forward those lines verbatim
as NDJSON - the server adds no framing of its own, so the frontend can
parse each line as a standalone event.

The subprocess is driven with ``asyncio.create_subprocess_exec`` so the
stdout reads never block the FastAPI event loop, and the process is
terminated if the client disconnects mid-stream.
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
import urllib.request
from typing import AsyncIterator, Dict, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

router = APIRouter(prefix="/swarm", tags=["swarm"])

# Where the codex-agent swarm repo lives. Overridable via the environment
# so a dev can point at a local checkout without editing code.
DEFAULT_SWARM_PATH = "D:/Local Projects/codex-agent"

# Agents the swarm routes models for. Anything not overridden falls back
# to the swarm config's own mapping (or its default model).
SWARM_AGENTS = ("planner", "coder", "reviewer", "tester")


class SwarmChatRequest(BaseModel):
    message: str
    workspace: Optional[str] = None
    agent_models: Optional[Dict[str, str]] = None


def _swarm_path() -> str:
    return os.environ.get("SYRUDAS_SWARM_PATH", DEFAULT_SWARM_PATH)


def _swarm_available(path: str) -> bool:
    return os.path.isdir(path) and os.path.isfile(os.path.join(path, "main.py"))


def _python_cmd() -> list:
    """Interpreter to run the swarm CLI with.

    In the frozen exe sys.executable is SyrudasAI.exe itself - spawning it
    with script args would just open another app window instead of running
    the swarm, so fall back to a real Python. The swarm is stdlib-only, so
    any 3.x interpreter works; SYRUDAS_SWARM_PYTHON overrides the search.
    """
    if not getattr(sys, "frozen", False):
        return [sys.executable]
    override = os.environ.get("SYRUDAS_SWARM_PYTHON")
    if override:
        return [override]
    py = shutil.which("py")
    if py:
        return [py, "-3"]
    for name in ("python", "python3"):
        exe = shutil.which(name)
        if exe:
            return [exe]
    return [sys.executable]  # last resort


def _swarm_config(path: str) -> dict:
    """The swarm's own config.json, or {} when absent/unreadable."""
    try:
        with open(os.path.join(path, "config.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write_run_config(path: str, agent_models: Dict[str, str]) -> str:
    """Layer the per-agent model picks over the swarm's config.json and
    write a temp config for this run. The caller deletes it when the
    subprocess exits."""
    cfg = _swarm_config(path)
    merged = dict(cfg.get("agent_models") or {})
    for agent, model in agent_models.items():
        if agent in SWARM_AGENTS and model:
            merged[agent] = model
    cfg["agent_models"] = merged
    fd, tmp = tempfile.mkstemp(prefix="syrudas-swarm-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(cfg, f)
    return tmp


@router.get("/status")
async def swarm_status():
    path = _swarm_path()
    return {"available": _swarm_available(path), "path": path}


@router.get("/models")
async def swarm_models():
    """Models the swarm's LLM endpoint currently serves, plus the swarm
    config's own routing so the UI can preselect the effective defaults."""
    path = _swarm_path()
    if not _swarm_available(path):
        raise HTTPException(400, "Swarm CLI not found")
    cfg = _swarm_config(path)
    base_url = (cfg.get("base_url") or "").rstrip("/")
    models: list = []
    if base_url:
        try:
            req = urllib.request.Request(base_url + "/models")
            with urllib.request.urlopen(req, timeout=4) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            models = [m.get("id") for m in payload.get("data", [])
                      if m.get("id")]
        except Exception:
            models = []
    defaults = dict(cfg.get("agent_models") or {})
    if cfg.get("model"):
        defaults.setdefault("default", cfg["model"])
    return {"models": models, "agents": list(SWARM_AGENTS),
            "defaults": defaults}


@router.post("/chat")
async def swarm_chat(req: SwarmChatRequest):
    path = _swarm_path()
    if not _swarm_available(path):
        raise HTTPException(
            400,
            f"Swarm CLI not found at {path!r} (set SYRUDAS_SWARM_PATH to a "
            "directory containing main.py)")

    workspace = req.workspace or os.path.expanduser("~")
    cmd = [*_python_cmd(), "main.py", req.message, "--workspace", workspace, "--json-events"]
    # Per-agent model picks travel via a temp --config file layered over the
    # swarm's own config.json; deleted once the subprocess exits.
    run_config: Optional[str] = None
    if req.agent_models:
        run_config = _write_run_config(path, req.agent_models)
        cmd += ["--config", run_config]

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except Exception as exc:
        if run_config:
            try:
                os.unlink(run_config)
            except OSError:
                pass
        raise HTTPException(500, f"Failed to spawn swarm CLI: {exc}")

    async def stream() -> AsyncIterator[bytes]:
        assert proc.stdout is not None
        # Fan stdout and stderr into one queue: stdout lines are already
        # JSON events and go through verbatim; stderr lines are wrapped as
        # events too, so a CLI that dies early (bad interpreter, missing
        # model) shows up in the UI instead of failing silently.
        queue: asyncio.Queue = asyncio.Queue()

        async def pump(reader: asyncio.StreamReader, is_err: bool) -> None:
            while True:
                line = await reader.readline()
                if not line:
                    break
                if is_err:
                    text = line.decode("utf-8", "replace").rstrip()
                    if not text:
                        continue
                    line = (json.dumps({"type": "swarm_stderr", "line": text}) + "\n").encode()
                queue.put_nowait(line)
            queue.put_nowait(None)  # this pump is drained

        pumps = [asyncio.create_task(pump(proc.stdout, False))]
        if proc.stderr is not None:
            pumps.append(asyncio.create_task(pump(proc.stderr, True)))
        drained = 0
        try:
            while drained < len(pumps):
                line = await queue.get()
                if line is None:
                    drained += 1
                    continue
                yield line
        finally:
            for t in pumps:
                t.cancel()
            # client disconnected or stream finished: make sure the
            # subprocess does not linger as an orphan
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=5)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
            if run_config:
                try:
                    os.unlink(run_config)
                except OSError:
                    pass

    return StreamingResponse(stream(), media_type="application/x-ndjson")

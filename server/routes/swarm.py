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
from typing import AsyncIterator, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

router = APIRouter(prefix="/swarm", tags=["swarm"])

# Where the codex-agent swarm repo lives. Overridable via the environment
# so a dev can point at a local checkout without editing code.
DEFAULT_SWARM_PATH = "D:/Local Projects/codex-agent"

# Agents the swarm routes models for. Anything not overridden falls back
# to the swarm config's own mapping (or its default model).
SWARM_AGENTS = ("planner", "coder", "reviewer", "tester", "polisher",
                "compiler", "explorer", "debugger", "archivist",
                "asset", "docs", "release")


class SwarmChatRequest(BaseModel):
    message: str
    workspace: Optional[str] = None
    agent_models: Optional[Dict[str, str]] = None
    coder_models: Optional[List[str]] = None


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


def _write_run_config(path: str, agent_models: Dict[str, str],
                      coder_models: Optional[List[str]] = None) -> str:
    """Layer the per-agent model picks over the swarm's config.json and
    write a temp config for this run. The caller deletes it when the
    subprocess exits."""
    cfg = _swarm_config(path)
    merged = dict(cfg.get("agent_models") or {})
    for agent, model in agent_models.items():
        if agent in SWARM_AGENTS and model:
            merged[agent] = model
    cfg["agent_models"] = merged
    # Coder ensemble: multiple models take turns implementing subtasks,
    # with escalation when one dies. An empty list keeps the swarm's own
    # config; ["__single__"] is not needed - omitting the field entirely
    # preserves the engine default.
    if coder_models:
        cfg["coder_models"] = [m for m in coder_models if m]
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
            "defaults": defaults,
            "coder_models": cfg.get("coder_models") or []}


class _ActiveRun:
    """Bookkeeping for a run whose CLI is still alive.

    The consumer task owns the subprocess and the DB writes; HTTP streams
    just subscribe. A disconnecting client therefore no longer kills the
    run - events keep landing in the database and the run can be
    re-attached or stopped via the /runs endpoints."""

    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self.proc = proc
        self.subscribers: list[asyncio.Queue] = []
        self.stopping = False
        self.success: Optional[bool] = None
        self.duration_s: Optional[float] = None


ACTIVE_RUNS: Dict[str, _ActiveRun] = {}


async def _consume_run(run_id: str, proc: asyncio.subprocess.Process,
                       run_config: Optional[str], run: _ActiveRun) -> None:
    from .. import db

    def broadcast(line: Optional[bytes]) -> None:
        for q in list(run.subscribers):
            q.put_nowait(line)

    async def handle(line: bytes, is_err: bool) -> None:
        if is_err:
            text = line.decode("utf-8", "replace").rstrip()
            if not text:
                return
            # stderr is not JSON from the CLI; wrap it so the stream stays
            # parseable and early failures show up in the UI
            line = (json.dumps({"type": "swarm_stderr", "line": text}) + "\n").encode()
        text = line.decode("utf-8", "replace")
        try:
            ev = json.loads(text)
        except ValueError:
            ev = None
        if isinstance(ev, dict) and ev.get("type") == "run_end":
            ok = ev.get("success", ev.get("ok", ev.get("status")))
            run.success = ok is True or ok in ("success", "ok")
            d = ev.get("duration_s", ev.get("duration", ev.get("elapsed")))
            run.duration_s = float(d) if isinstance(d, (int, float)) else None
        await db.append_swarm_event(run_id, text if text.endswith("\n") else text + "\n")
        broadcast(line)

    async def pump(reader: asyncio.StreamReader, is_err: bool) -> None:
        while True:
            line = await reader.readline()
            if not line:
                break
            await handle(line, is_err)

    try:
        pumps = [pump(proc.stdout, False)]  # type: ignore[arg-type]
        if proc.stderr is not None:
            pumps.append(pump(proc.stderr, True))
        await asyncio.gather(*pumps)
        await proc.wait()
    finally:
        status = "stopped" if run.stopping else ("success" if run.success else "failed")
        await db.finish_swarm_run(run_id, status, run.duration_s)
        if run_config:
            try:
                os.unlink(run_config)
            except OSError:
                pass
        broadcast(None)  # close every subscriber's stream
        ACTIVE_RUNS.pop(run_id, None)


@router.post("/chat")
async def swarm_chat(req: SwarmChatRequest):
    from .. import db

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
    if req.agent_models or req.coder_models:
        run_config = _write_run_config(path, req.agent_models or {},
                                       req.coder_models)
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

    # The run is a first-class, persisted object from this moment on - it
    # appears in the sidebar while still running and survives navigation.
    title = " ".join(req.message.split())[:60] or "Swarm run"
    row = await db.create_swarm_run(title, req.message, workspace)
    run = _ActiveRun(proc)
    ACTIVE_RUNS[row["id"]] = run
    asyncio.create_task(_consume_run(row["id"], proc, run_config, run))

    async def stream() -> AsyncIterator[bytes]:
        queue: asyncio.Queue = asyncio.Queue()
        run.subscribers.append(queue)
        try:
            # first line tells the client which run row this stream is
            yield (json.dumps({"type": "run_meta", "run_id": row["id"]}) + "\n").encode()
            while True:
                line = await queue.get()
                if line is None:
                    break
                yield line
        finally:
            if queue in run.subscribers:
                run.subscribers.remove(queue)
            # deliberately NOT terminating the subprocess here: leaving the
            # page detaches the stream but the run finishes and persists.
            # Use POST /runs/{id}/stop to actually stop it.

    return StreamingResponse(stream(), media_type="application/x-ndjson")


@router.get("/runs")
async def list_runs():
    from .. import db
    return await db.list_swarm_runs()


@router.get("/runs/{run_id}")
async def get_run(run_id: str):
    from .. import db
    run = await db.get_swarm_run(run_id)
    if not run:
        raise HTTPException(404, "Unknown swarm run")
    return run


@router.post("/runs/{run_id}/stop")
async def stop_run(run_id: str):
    run = ACTIVE_RUNS.get(run_id)
    if not run:
        raise HTTPException(404, "Run is not active")
    run.stopping = True
    run.proc.terminate()
    return {"ok": True}


@router.delete("/runs/{run_id}")
async def delete_run(run_id: str):
    from .. import db
    run = ACTIVE_RUNS.get(run_id)
    if run:
        run.stopping = True
        run.proc.terminate()
    if not await db.delete_swarm_run(run_id):
        raise HTTPException(404, "Unknown swarm run")
    return {"ok": True}

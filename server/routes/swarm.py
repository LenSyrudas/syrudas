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
import os
import sys
from typing import AsyncIterator, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

router = APIRouter(prefix="/swarm", tags=["swarm"])

# Where the codex-agent swarm repo lives. Overridable via the environment
# so a dev can point at a local checkout without editing code.
DEFAULT_SWARM_PATH = "D:/Local Projects/codex-agent"


class SwarmChatRequest(BaseModel):
    message: str
    workspace: Optional[str] = None


def _swarm_path() -> str:
    return os.environ.get("SYRUDAS_SWARM_PATH", DEFAULT_SWARM_PATH)


def _swarm_available(path: str) -> bool:
    return os.path.isdir(path) and os.path.isfile(os.path.join(path, "main.py"))


@router.get("/status")
async def swarm_status():
    path = _swarm_path()
    return {"available": _swarm_available(path), "path": path}


@router.post("/chat")
async def swarm_chat(req: SwarmChatRequest):
    path = _swarm_path()
    if not _swarm_available(path):
        raise HTTPException(
            400,
            f"Swarm CLI not found at {path!r} (set SYRUDAS_SWARM_PATH to a "
            "directory containing main.py)")

    workspace = req.workspace or os.path.expanduser("~")
    cmd = [sys.executable, "main.py", req.message, "--workspace", workspace, "--json-events"]

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except Exception as exc:
        raise HTTPException(500, f"Failed to spawn swarm CLI: {exc}")

    async def stream() -> AsyncIterator[bytes]:
        assert proc.stdout is not None
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                # each line is already one JSON event; forward verbatim
                yield line
        finally:
            # client disconnected or stream finished: make sure the
            # subprocess does not linger as an orphan
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=5)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()

    return StreamingResponse(stream(), media_type="application/x-ndjson")

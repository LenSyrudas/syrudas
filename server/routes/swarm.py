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
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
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
                "asset", "docs", "release", "auditor")

QWEN_MAIN = "qwen/qwen3.8-27b"
DEVSTRAL = "mistralai/devstral-small-2-2512"
QWEN_HEAVY = "qwen3-coder-next"
GPT_REASONING = "gpt-oss-20b"
CODESTRAL = "codestral"

# Named starting points for the per-role controls below. They live in Syrudas
# rather than the external swarm so its config.json remains the fallback for
# CLI runs and custom individual picks can still override any preset.
SWARM_PROFILES = [
    {
        "id": "forge",
        "name": "Forge (Codestral + Coder-Next)",
        "description": "Codestral writes every role; Qwen3-Coder-Next steps in as debugger and as the coder escalation when a fix stalls. The fixer is 61 GB and loads on demand, so stop other large models if memory is tight.",
        "agent_models": {**{agent: CODESTRAL for agent in SWARM_AGENTS},
                         "debugger": QWEN_HEAVY},
        "coder_models": [CODESTRAL, QWEN_HEAVY],
    },
    {
        "id": "everyday",
        "name": "Everyday",
        "description": "Reliable single-model swarm: Qwen 3.8 27B runs every role at full GPU speed.",
        "agent_models": {agent: QWEN_MAIN for agent in SWARM_AGENTS},
        "coder_models": [QWEN_MAIN],
    },
    {
        "id": "heavy-coding",
        "name": "Heavy Coding",
        "description": "Quality-first Qwen3-Coder-Next swarm. Loads on demand; stop other large models if memory is tight.",
        "agent_models": {agent: QWEN_HEAVY for agent in SWARM_AGENTS},
        "coder_models": [QWEN_HEAVY],
    },
    {
        "id": "reasoning",
        "name": "Reasoning",
        "description": "Qwen codes and debugs; GPT-OSS 20B plans, reviews, tests, explores, and documents.",
        "agent_models": {
            "planner": GPT_REASONING,
            "coder": QWEN_MAIN,
            "reviewer": GPT_REASONING,
            "tester": GPT_REASONING,
            "polisher": QWEN_MAIN,
            "compiler": GPT_REASONING,
            "explorer": GPT_REASONING,
            "debugger": QWEN_MAIN,
            "archivist": GPT_REASONING,
            "asset": QWEN_MAIN,
            "docs": GPT_REASONING,
            "release": GPT_REASONING,
            "auditor": GPT_REASONING,
        },
        "coder_models": [QWEN_MAIN],
    },
]


class SwarmChatRequest(BaseModel):
    message: str
    workspace: Optional[str] = None
    agent_models: Optional[Dict[str, str]] = None
    coder_models: Optional[List[str]] = None


class PickFolderRequest(BaseModel):
    initial: Optional[str] = None


class OpenFolderRequest(BaseModel):
    path: str


class OpenPathRequest(BaseModel):
    path: str


class CleanupRequest(BaseModel):
    days: int = 30


def _choose_folder(initial: Optional[str] = None) -> Optional[str]:
    """Open a native folder picker (pywebview in the app, tkinter in dev)."""
    start = (initial or "").strip()
    if start and not os.path.isdir(start):
        start = os.path.dirname(start) if os.path.dirname(start) else ""
    try:
        import webview
        windows = getattr(webview, "windows", None) or []
        if windows:
            dialog_type = getattr(
                getattr(webview, "FileDialog", None), "FOLDER",
                getattr(webview, "FOLDER_DIALOG", 20))
            kwargs: dict = {"allow_multiple": False}
            if start:
                kwargs["directory"] = start
            result = windows[0].create_file_dialog(dialog_type, **kwargs)
            if result:
                return result[0] if isinstance(result, (list, tuple)) else str(result)
            return None
    except Exception:
        pass
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        try:
            path = filedialog.askdirectory(initialdir=start or None)
        finally:
            root.destroy()
        return path or None
    except Exception:
        return None


@router.post("/pick-folder")
def pick_folder(req: PickFolderRequest):
    """Open the OS folder picker and return the chosen path (or null if cancelled)."""
    return {"path": _choose_folder(req.initial)}


def _open_target(target: Path) -> None:
    if os.name == "nt":
        os.startfile(str(target))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        import subprocess
        subprocess.Popen(["open", str(target)])
    else:
        import subprocess
        subprocess.Popen(["xdg-open", str(target)])


@router.post("/open-folder")
def open_folder(req: OpenFolderRequest):
    """Open an existing project folder in the OS file manager."""
    target = Path(req.path).expanduser()
    if not target.is_dir():
        raise HTTPException(404, "Folder does not exist")
    try:
        _open_target(target)
    except Exception as exc:
        raise HTTPException(500, f"Could not open folder: {exc}")
    return {"ok": True}


@router.post("/open-path")
def open_path(req: OpenPathRequest):
    """Open a file or folder with the OS default application."""
    target = Path(req.path).expanduser()
    if not target.exists():
        raise HTTPException(404, "Path does not exist")
    try:
        _open_target(target)
    except Exception as exc:
        raise HTTPException(500, f"Could not open path: {exc}")
    return {"ok": True}


@router.post("/history/cleanup")
async def cleanup_history(req: CleanupRequest):
    """Delete terminal runs/sessions and workspace snapshots older than req.days."""
    from .. import db
    from ..orchestrator_utils import prune_workspace_artifacts
    days = max(0, int(req.days))
    result = await db.prune_old_runs(days)
    result.update(prune_workspace_artifacts(days))
    return result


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


def _swarm_env() -> dict:
    """Environment for the swarm subprocess.

    The swarm's tester stage runs pytest with whatever interpreter the CLI
    was launched under; globally installed pytest plugins (e.g. langsmith's)
    can crash pytest startup on newer interpreters, so plugin autoload is
    disabled for the whole process tree. Everything else is inherited
    unchanged, and an explicit SYRUDAS_SWARM_PYTEST_PLUGINS=keep opt-out
    restores the default behavior.
    """
    env = dict(os.environ)
    if os.environ.get("SYRUDAS_SWARM_PYTEST_PLUGINS") != "keep":
        env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    return env


# Optional stage flags the orchestrator may toggle per task. Self-review and
# memory gates (review_code, run_tests, audit_enabled, heldout_tests,
# debug_triage, archive_enabled) are deliberately not overridable here.
_ALLOWED_RUN_FLAGS = frozenset({
    "explore_enabled", "polish_enabled", "build_enabled",
    "assets_enabled", "docs_enabled", "release_enabled",
})


def _write_run_config(path: str, agent_models: Dict[str, str],
                      coder_models: Optional[List[str]] = None,
                      overrides: Optional[Dict[str, bool]] = None) -> str:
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
    for key, value in (overrides or {}).items():
        if key in _ALLOWED_RUN_FLAGS and isinstance(value, bool):
            cfg[key] = value
    fd, tmp = tempfile.mkstemp(prefix="syrudas-swarm-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(cfg, f)
    return tmp


@router.get("/status")
async def swarm_status():
    path = _swarm_path()
    return {"available": _swarm_available(path), "path": path}


def _fetch_model_ids(base_url: str) -> List[str]:
    """Return chat-model IDs from one OpenAI-compatible endpoint.

    The backup LM Studio inventory also contains embedding models; those are
    useful for Knowledge but cannot drive a swarm agent, so exclude them here.
    """
    req = urllib.request.Request(base_url.rstrip("/") + "/models")
    with urllib.request.urlopen(req, timeout=4) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    models = []
    for item in payload.get("data", []):
        model_id = item.get("id")
        # The local loader reports per-model state; a backend that failed to boot
        # (e.g. a 120B model that OOMs every time) can never serve a request, so
        # offering it is a trap. Plain OpenAI endpoints omit "state" entirely.
        if item.get("state") == "failed":
            continue
        if (model_id and not model_id.startswith("text-embedding-")
                and "nomic-embed" not in model_id):
            models.append(model_id)
    return models


@router.get("/models")
def swarm_models():
    """Models the swarm can actually run, plus reusable routing presets.

    The swarm CLI talks to a single OpenAI-compatible base_url, so only that
    endpoint's inventory is offered. Merging the LM Studio backup's models
    would list picks that every agent call 404s on: the loader answers unknown
    model ids with 404, it does not proxy to another server.

    Sync on purpose: urllib blocks, and FastAPI runs sync handlers in the
    threadpool instead of stalling the event loop for up to two timeouts.
    """
    path = _swarm_path()
    if not _swarm_available(path):
        raise HTTPException(400, "Swarm CLI not found")
    cfg = _swarm_config(path)
    base_url = (cfg.get("base_url") or "").rstrip("/")
    models: list = []
    if base_url:
        try:
            models = _fetch_model_ids(base_url)
        except Exception:
            models = []
    defaults = dict(cfg.get("agent_models") or {})
    if cfg.get("model"):
        defaults.setdefault("default", cfg["model"])
    return {"models": models, "agents": list(SWARM_AGENTS),
            "defaults": defaults,
            "coder_models": cfg.get("coder_models") or [],
            "profiles": SWARM_PROFILES}


class _ActiveRun:
    """Bookkeeping for a run whose CLI is still alive.

    The consumer task owns the subprocess and the DB writes; HTTP streams
    just subscribe. A disconnecting client therefore no longer kills the
    run - events keep landing in the database and the run can be
    re-attached or stopped via the /runs endpoints."""

    def __init__(self, proc: Optional[asyncio.subprocess.Process],
                 workspace: str = "") -> None:
        self.proc = proc
        self.workspace = workspace
        self.subscribers: list[asyncio.Queue] = []
        self.stopping = False
        self.timed_out = False
        self.success: Optional[bool] = None
        self.duration_s: Optional[float] = None
        self.stderr_lines: List[str] = []
        # The CLI reports its own failure reason as a JSON run_end event on
        # stdout; stderr is often empty, so keep that reason for the summary.
        self.last_error: str = ""


ACTIVE_RUNS: Dict[str, _ActiveRun] = {}

# Workspaces claimed by a /chat request that passed the check but has not
# registered its run yet. The check and the registration straddle two awaits
# (create_subprocess_exec and the INSERT), so without this reserve two
# simultaneous POSTs both pass and two runs fight over one build lock.
STARTING_RUNS: Dict[str, str] = {}

# Wall-clock budget for one run. The CLI has no deadline of its own; runs have
# been observed at 2785 s and 3228 s. Override with SYRUDAS_SWARM_MAX_SECONDS.
DEFAULT_MAX_SECONDS = 3600.0


def _max_seconds() -> float:
    try:
        return float(os.environ.get("SYRUDAS_SWARM_MAX_SECONDS",
                                    DEFAULT_MAX_SECONDS))
    except (TypeError, ValueError):
        return DEFAULT_MAX_SECONDS


def _norm_workspace(path: str) -> str:
    return os.path.normcase(os.path.abspath(path)) if path else ""


def _pid_alive(pid) -> bool:
    """True when a process with this PID exists (Windows needs the API call)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _locks_dir() -> Path:
    from ..config import DATA_DIR
    return Path(DATA_DIR) / "swarm_locks"


async def _process_is_swarm_cli(pid: int, workspace: Optional[str] = None) -> bool:
    """Best-effort identity check before killing a lockfile PID."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if os.name == "nt":
        try:
            proc = await asyncio.create_subprocess_exec(
                "powershell.exe", "-NoProfile", "-Command",
                f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            out, _ = await asyncio.wait_for(proc.communicate(), 12)
            cmd = (out or b"").decode("utf-8", "replace")
        except Exception:
            return False
    else:
        try:
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace")
        except OSError:
            return False
    if "main.py" not in cmd or "--json-events" not in cmd:
        return False
    if workspace:
        a = workspace.replace("\\", "/").lower()
        b = cmd.replace("\\", "/").lower()
        if a not in b:
            return False
    return True


async def _kill_pid_tree(pid: int) -> bool:
    try:
        if os.name == "nt":
            killer = await asyncio.create_subprocess_exec(
                "taskkill", "/PID", str(pid), "/T", "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL)
            await asyncio.wait_for(killer.wait(), 15)
        else:
            os.kill(pid, 15)
        return True
    except Exception:
        return False


async def reconcile_orphan_runs() -> dict:
    """At startup, stop codex-agent children left by a dead app process and
    fail any swarm_runs row that can no longer have a consumer."""
    from .. import db

    killed = 0
    kept = 0
    try:
        locks = list(_locks_dir().glob("*.json"))
    except OSError:
        locks = []
    for path in locks:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            try:
                path.unlink()
            except OSError:
                pass
            continue
        pid = data.get("pid")
        if _pid_alive(pid) and await _process_is_swarm_cli(pid, data.get("workspace")):
            if await _kill_pid_tree(pid):
                await asyncio.sleep(0.5)
            if _pid_alive(pid):
                # It is still alive; keep the lock so the workspace cannot be
                # double-booked, and let the user stop it from the sidebar.
                kept += 1
                continue
            killed += 1
        try:
            path.unlink()
        except OSError:
            pass
    suffix = " (orphan process stopped)" if killed else ""
    if kept:
        suffix += f" ({kept} orphan process(es) still alive; lock kept)"
    marked = await db.reconcile_running_swarm_runs(
        "app restarted while run was active" + suffix)
    return {"killed": killed, "locks_kept": kept, "marked": marked}


def _lock_file(workspace: str) -> Path:
    key = hashlib.sha1(_norm_workspace(workspace).encode("utf-8")).hexdigest()[:16]
    return _locks_dir() / (key + ".json")


def _write_lock(workspace: str, run_id: str, pid: int) -> None:
    """Record who owns this workspace so an app crash cannot lose the lock."""
    try:
        _locks_dir().mkdir(parents=True, exist_ok=True)
        target = _lock_file(workspace)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps({"run_id": run_id, "pid": int(pid),
                                   "workspace": workspace,
                                   "started": time.time()}), encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        pass


def _clear_lock(workspace: str, run_id: str) -> None:
    try:
        p = _lock_file(workspace)
        data = json.loads(p.read_text(encoding="utf-8"))
        if data.get("run_id") == run_id:
            p.unlink()
    except (OSError, ValueError):
        pass


def _lock_conflict(workspace: str) -> Optional[str]:
    """A live lock left behind by a previous app process (crash/restart), if any."""
    p = _lock_file(workspace)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if _pid_alive(data.get("pid")):
        return data.get("run_id") or "unknown"
    try:
        p.unlink()          # stale: the process that owned it is gone
    except OSError:
        pass
    return None


def _orphan_pid(run_id: str) -> Optional[int]:
    try:
        for p in _locks_dir().glob("*.json"):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if data.get("run_id") == run_id and _pid_alive(data.get("pid")):
                return int(data["pid"])
    except OSError:
        pass
    return None


def _active_run_in_workspace(workspace: str) -> Optional[str]:
    target = _norm_workspace(workspace)
    if target in STARTING_RUNS:
        return STARTING_RUNS[target]
    for run_id, run in ACTIVE_RUNS.items():
        if run.workspace and _norm_workspace(run.workspace) == target:
            return run_id
    # After a crash/restart the in-memory map is empty while the CLI child may
    # still be alive; its lock file is the source of truth then.
    return _lock_conflict(workspace)


async def _terminate_tree(proc: Optional[asyncio.subprocess.Process],
                          grace: float = 5.0) -> None:
    """Stop the CLI and everything it spawned.

    proc.terminate() on Windows is TerminateProcess on the direct child only:
    the Unreal editor or Blender process it launched keeps running and holds
    the build lock, so the next run wedges. Terminate, wait, then kill the tree.
    """
    if proc is None or proc.returncode is not None:
        return
    try:
        proc.terminate()
    except (ProcessLookupError, OSError):
        return
    try:
        await asyncio.wait_for(proc.wait(), grace)
        return
    except asyncio.TimeoutError:
        pass
    if os.name == "nt":
        try:
            killer = await asyncio.create_subprocess_exec(
                "taskkill", "/PID", str(proc.pid), "/T", "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL)
            await killer.wait()
        except OSError:
            pass
    else:
        try:
            proc.kill()
        except (ProcessLookupError, OSError):
            pass
    try:
        await asyncio.wait_for(proc.wait(), 5.0)
    except asyncio.TimeoutError:
        pass


def _error_summary(run: _ActiveRun, status: str, exit_code: Optional[int]) -> str:
    """One line that says why the run failed - what the sidebar can show."""
    if status in ("success", "stopped"):
        return ""
    if run.timed_out:
        return "run exceeded the %.0f s wall-clock budget and was stopped" % _max_seconds()
    if run.last_error:
        # The CLI's own verdict beats a guess from a bare exit code: it wrote
        # the reason to stdout and left stderr empty ("exited 1 with no stderr
        # output" is true but useless in the sidebar).
        return run.last_error[:300]
    needles = ("error", "traceback", "failed", "exception", "denied")
    for line in reversed(run.stderr_lines):
        low = line.lower()
        if any(n in low for n in needles):
            return line[:300]
    if run.stderr_lines:
        return run.stderr_lines[-1][:300]
    if exit_code not in (None, 0):
        # Windows reports an uncaught Python exception as -1 / 4294967295.
        if exit_code in (-1, 4294967295):
            return "python exception (exit -1) - see the run log for the traceback"
        return "swarm CLI exited %s with no stderr output" % exit_code
    return ""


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
            run.stderr_lines.append(text)
            if len(run.stderr_lines) > 200:
                del run.stderr_lines[:100]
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
            err = ev.get("error")
            if isinstance(err, str) and err.strip():
                run.last_error = err.strip()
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
        try:
            await asyncio.wait_for(asyncio.gather(*pumps), timeout=_max_seconds())
        except asyncio.TimeoutError:
            run.timed_out = True
            await _terminate_tree(proc)
        await proc.wait()
    finally:
        if run.timed_out:
            status = "timeout"
        elif run.stopping:
            status = "stopped"
        else:
            status = "success" if run.success else "failed"
        summary = _error_summary(run, status, proc.returncode)
        await db.finish_swarm_run(run_id, status, run.duration_s, summary)
        if run_config:
            try:
                os.unlink(run_config)
            except OSError:
                pass
        broadcast(None)  # close every subscriber's stream
        ACTIVE_RUNS.pop(run_id, None)
        _clear_lock(run.workspace, run_id)


async def start_swarm_run(message: str, workspace: Optional[str] = None,
                          agent_models: Optional[Dict[str, str]] = None,
                          coder_models: Optional[List[str]] = None,
                          stage_overrides: Optional[Dict[str, bool]] = None):
    """Spawn one codex-agent run and return (row, active_run).

    Shared by the streaming /chat endpoint and the top-level orchestrator.
    Raises HTTPException for an unavailable CLI or a busy workspace.
    """
    from .. import db

    path = _swarm_path()
    if not _swarm_available(path):
        raise HTTPException(
            400,
            f"Swarm CLI not found at {path!r} (set SYRUDAS_SWARM_PATH to a "
            "directory containing main.py)")

    workspace = workspace or os.path.expanduser("~")
    # One run per workspace: two runs fight over the same Unreal build lock and
    # the second one wedges silently until someone kills it by hand.
    conflict = _active_run_in_workspace(workspace)
    if conflict:
        raise HTTPException(
            409,
            f"A swarm run is already active in this workspace ({conflict}). "
            "Stop it or wait for it to finish before starting another.")
    # Reserve the workspace before the first await. The check above and the
    # registration below straddle create_subprocess_exec and the INSERT, so two
    # simultaneous POSTs would both pass without this claim.
    key = _norm_workspace(workspace)
    STARTING_RUNS[key] = "a run that is still starting"
    try:
        cmd = [*_python_cmd(), "main.py", message, "--workspace", workspace, "--json-events"]
        # Per-agent model picks travel via a temp --config file layered over the
        # swarm's own config.json; deleted once the subprocess exits.
        run_config: Optional[str] = None
        if agent_models or coder_models or stage_overrides:
            run_config = _write_run_config(path, agent_models or {},
                                           coder_models, stage_overrides)
            cmd += ["--config", run_config]

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=path,
                env=_swarm_env(),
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
        title = " ".join(message.split())[:60] or "Swarm run"
        row = await db.create_swarm_run(title, message, workspace)
    except BaseException:
        # Nothing registered the run, so release the workspace for the next try.
        STARTING_RUNS.pop(key, None)
        raise
    run = _ActiveRun(proc, workspace)
    ACTIVE_RUNS[row["id"]] = run
    _write_lock(workspace, row["id"], proc.pid)
    # Register first, then drop the reservation: _active_run_in_workspace falls
    # through to ACTIVE_RUNS once the key is gone, so there is no unguarded gap.
    STARTING_RUNS.pop(key, None)
    asyncio.create_task(_consume_run(row["id"], proc, run_config, run))
    return row, run


@router.post("/chat")
async def swarm_chat(req: SwarmChatRequest):
    row, run = await start_swarm_run(req.message, req.workspace,
                                     req.agent_models, req.coder_models)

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


@router.get("/runs/{run_id}/report")
async def get_report(run_id: str):
    """Return the engine's report.json when available, else the final event."""
    from .. import db
    row = await db.get_swarm_run(run_id)
    if not row:
        raise HTTPException(404, "Unknown swarm run")
    result = {}
    for line in (row.get("events") or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("type") in ("result", "run_end"):
            result = ev
    report = None
    run_dir = result.get("run_dir") if isinstance(result, dict) else None
    if run_dir:
        p = Path(run_dir) / "report.json"
        try:
            if p.is_file():
                report = json.loads(p.read_text(encoding="utf-8",
                                               errors="replace"))
        except (OSError, ValueError):
            report = None
    if not isinstance(report, dict):
        report = result if isinstance(result, dict) else {}
    return {"run_id": run_id, "report": report}


@router.post("/runs/{run_id}/stop")
async def stop_run(run_id: str):
    from .. import db
    run = ACTIVE_RUNS.get(run_id)
    if not run:
        # Orphan from before an app restart: only the lock file knows it.
        pid = _orphan_pid(run_id)
        if not pid:
            raise HTTPException(404, "Run is not active")
        if os.name == "nt":
            try:
                k = await asyncio.create_subprocess_exec(
                    "taskkill", "/PID", str(pid), "/T", "/F",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL)
                await k.wait()
            except OSError:
                pass
        else:
            try:
                os.kill(pid, 15)
            except OSError:
                pass
        try:
            for p in _locks_dir().glob("*.json"):
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if data.get("run_id") == run_id:
                    p.unlink()
        except OSError:
            pass
        await db.finish_swarm_run(run_id, "stopped", None,
                                  "stopped after app restart")
        return {"ok": True, "orphan": True}
    run.stopping = True
    await _terminate_tree(run.proc)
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

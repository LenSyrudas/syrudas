"""Cross-run memory, retro lessons, bug regression tests and skill evolution
triggers for the top-level orchestrator."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Optional

import httpx
from fastapi import HTTPException

from . import db
from .config import DEFAULT_WORKSPACE
from .routes.swarm import DEFAULT_SWARM_PATH, _python_cmd, _swarm_path
from .orchestrator_skills import apply_skills
from .orchestrator_utils import _data_dir, _extract_json

log = logging.getLogger(__name__)
_PLANNER_MODEL = "codestral"
_EVOLUTION_TASKS: set[asyncio.Task] = set()

def _skill_evolution_env(engine_path: str) -> dict:
    """Environment for the evolution subprocess, including the source mirror.

    The runtime engine evolves; when the engine source checkout exists and has
    its own skills dir, adopted/rolled-back cards are mirrored back there so a
    later source -> runtime deploy cannot overwrite an evolved card.
    """
    env = dict(os.environ)
    env["SYRUDAS_LESSONS_PATH"] = str(Path(_data_dir()) / "lessons.md")
    source_root = Path(os.environ.get("SYRUDAS_ENGINE_SOURCE",
                                      DEFAULT_SWARM_PATH))
    source_skills = source_root / "skills"
    runtime_skills = Path(engine_path) / "skills"
    try:
        if (source_skills.is_dir()
                and source_skills.resolve() != runtime_skills.resolve()):
            env["SYRUDAS_SKILLS_MIRROR_DIR"] = str(source_skills)
    except OSError:
        pass
    return env


def _schedule_skill_evolution() -> None:
    """Background benchmark-gated skill evolution after a session retro."""
    if os.environ.get("SYRUDAS_SKILL_EVOLUTION", "1") == "0":
        return
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    path = _swarm_path()
    if not os.path.isfile(os.path.join(path, "core", "skill_evolution.py")):
        return

    async def run() -> None:
        try:
            env = _skill_evolution_env(path)
            proc = await asyncio.create_subprocess_exec(
                *_python_cmd(), "-m", "core.skill_evolution",
                "--config", os.path.join(path, "config.json"),
                cwd=path, env=env,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL)
            try:
                await asyncio.wait_for(proc.wait(), timeout=900)
            except asyncio.TimeoutError:
                proc.kill()
        except Exception:
            log.debug("skill evolution background task failed", exc_info=True)

    task = loop.create_task(run())
    _EVOLUTION_TASKS.add(task)
    task.add_done_callback(_EVOLUTION_TASKS.discard)

def _maybe_schedule_skill_evolution(status: str) -> None:
    """Throttle evolution: run every N sessions or after a failure streak."""
    if os.environ.get("SYRUDAS_SKILL_EVOLUTION", "1") == "0":
        return
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    state_path = Path(_data_dir()) / "skill_evolution_state.json"
    try:
        state = (json.loads(state_path.read_text(encoding="utf-8"))
                 if state_path.exists() else {})
    except (OSError, ValueError):
        state = {}
    sessions = int(state.get("sessions_since") or 0) + 1
    failures = int(state.get("failure_streak") or 0)
    if status in ("failed", "blocked"):
        failures += 1
    elif status == "success":
        failures = 0
    try:
        every = int(os.environ.get("SYRUDAS_SKILL_EVOLUTION_EVERY", "5") or 5)
    except ValueError:
        every = 5
    if sessions < every and failures < 2:
        try:
            state_path.write_text(json.dumps({
                "sessions_since": sessions,
                "failure_streak": failures}), encoding="utf-8")
        except OSError:
            pass
        return
    try:
        state_path.write_text(json.dumps({
            "sessions_since": 0, "failure_streak": 0}), encoding="utf-8")
    except OSError:
        pass
    _schedule_skill_evolution()


def _record_retro(goal: str, status: str, error: str = "",
                  attempts: int = 0) -> None:
    """Append a concise session retrospective to the global lessons file."""
    line = f"- [{time.strftime('%Y-%m-%d')}] {status}: {goal[:140]}"
    if error:
        line += f" — {error[:240]}"
    line += f" (attempts: {attempts})"
    path = _global_lessons_path()
    try:
        existing = (path.read_text(encoding="utf-8").splitlines()
                    if path.exists() else [])
        if line in existing:
            return
        lines = [l for l in existing if l.strip()] + [line]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines[-60:]) + "\n", encoding="utf-8")
        _maybe_schedule_skill_evolution(status)
    except OSError:
        pass

def _append_global_lesson(line: str) -> None:
    path = _global_lessons_path()
    try:
        existing = (path.read_text(encoding="utf-8").splitlines()
                    if path.exists() else [])
        if line in existing:
            return
        lines = [l for l in existing if l.strip()] + [line]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines[-60:]) + "\n", encoding="utf-8")
    except OSError:
        pass

async def _generate_regression_test(workspace: str, description: str,
                                    model: Optional[str] = None
                                    ) -> Optional[str]:
    """Ask the planner model for a stdlib-unittest regression test."""
    model = (model or os.environ.get("SYRUDAS_ORCHESTRATOR_MODEL")
             or _PLANNER_MODEL)
    try:
        from .model_loader import _loader_dir, _loader_port
        port = _loader_port(_loader_dir())
    except Exception:
        return None
    root = Path(workspace)
    files: list[str] = []
    for p in sorted(root.rglob("*.py")):
        rel = str(p.relative_to(root)).replace("\\", "/")
        low = rel.lower()
        if any(part in low for part in (
                "runs/", "tests/", "test_", "_test.py", "__pycache__",
                ".venv/", "node_modules/", "site-packages/")):
            continue
        files.append(rel)
        if len(files) >= 30:
            break
    snippets: list[str] = []
    for rel in files[:6]:
        try:
            text = (root / rel).read_text(encoding="utf-8", errors="replace")[:2500]
        except OSError:
            continue
        snippets.append(f"--- {rel} ---\n{text}")
    system = (
        "You write ONE Python stdlib `unittest` regression test that reproduces "
        "a reported bug in this project.\n"
        "Return ONLY JSON: {\"files\": [{\"path\": \"tests/test_regression_"
        "<slug>.py\", \"content\": \"...\"}], \"notes\": \"...\"}\n"
        "Rules: use unittest only, no third-party imports; start the file with "
        "`import os, sys; sys.path.insert(0, os.getcwd())`; test the "
        "user-visible bug described; import ONLY real APIs shown in the source "
        "excerpts; keep it fast, headless and hermetic; no prose outside JSON."
    )
    system = apply_skills(system, "bug")
    user = json.dumps({
        "bug_report": description,
        "workspace_files": files,
        "source_excerpts": "\n\n".join(snippets),
    }, ensure_ascii=False)
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": 0.2, "max_tokens": 1600, "stream": False,
    }
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=8.0)) as client:
            resp = await client.post(
                f"http://127.0.0.1:{port}/v1/chat/completions", json=payload)
            resp.raise_for_status()
            data = resp.json()
        raw = (data.get("choices") or [{}])[0].get("message", {}).get("content", "")
        parsed = _extract_json(raw)
        if not isinstance(parsed, dict):
            return None
        written = []
        for f in parsed.get("files") or []:
            if not isinstance(f, dict) or not f.get("content"):
                continue
            rel = str(f.get("path") or "").replace("\\", "/").lstrip("/")
            if not rel.startswith("tests/") or not rel.endswith(".py"):
                continue
            if ".." in rel.split("/"):
                continue
            content = str(f.get("content") or "")
            try:
                compile(content, rel, "exec")
            except SyntaxError:
                continue
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            written.append(rel)
        return written[0] if written else None
    except Exception:
        return None

async def resolve_workspace(workspace: Optional[str]) -> str:
    if workspace and workspace.strip():
        return workspace.strip()
    runs = await db.list_swarm_runs()
    if runs and runs[0].get("workspace"):
        return runs[0]["workspace"]
    return str(DEFAULT_WORKSPACE)

def _project_slug(name: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip()).strip(".-")
    return slug or "project"

def _project_target(project: Optional[str],
                    workspace: Optional[str] = None) -> Optional[Path]:
    """Compute the target project folder without creating it."""
    if workspace and workspace.strip():
        return Path(workspace.strip()).expanduser().resolve()
    raw = (project or "").strip()
    if not raw:
        return None
    expanded = os.path.expanduser(raw)
    looks_like_path = (
        os.path.isabs(expanded)
        or any(sep in raw for sep in ("/", "\\"))
        or raw.startswith(".")
    )
    if looks_like_path:
        return Path(expanded).resolve()
    return (Path(_data_dir()) / "projects" / _project_slug(raw)).resolve()

def preview_project_workspace(project: Optional[str],
                              workspace: Optional[str] = None) -> dict:
    """Return the resolved project folder and whether it already exists."""
    target = _project_target(project, workspace)
    if target is None:
        return {"workspace": "", "exists": False, "is_new": False,
                "entries": 0, "is_empty": False}
    exists = target.is_dir()
    entries = 0
    if exists:
        try:
            with os.scandir(target) as it:
                entries = sum(1 for _ in it)
        except OSError:
            entries = 0
    return {"workspace": str(target), "exists": exists, "is_new": not exists,
            "entries": entries, "is_empty": exists and entries == 0}

def _same_workspace(a: str, b: str) -> bool:
    try:
        return (os.path.normcase(os.path.abspath(a))
                == os.path.normcase(os.path.abspath(b)))
    except Exception:
        return a == b

def _project_memory_text(workspace: str, max_chars: int = 5000) -> str:
    """Read the workspace's PROJECT.md — the swarm's cross-run memory."""
    try:
        text = (Path(workspace) / "PROJECT.md").read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text.strip()[:max_chars]

async def _prior_sessions(workspace: str, limit: int = 5) -> list[dict]:
    out: list[dict] = []
    try:
        sessions = await db.list_orchestrator_runs()
    except Exception:
        return out
    for s in sessions:
        if not _same_workspace(str(s.get("workspace") or ""), workspace):
            continue
        plan = s.get("plan") or {}
        tasks = plan.get("tasks") or []
        done = sum(1 for t in tasks if t.get("status") == "success")
        out.append({
            "id": s.get("id"), "goal": s.get("goal", ""),
            "status": s.get("status", ""), "attempts": s.get("attempts", 0),
            "tasks_done": done, "tasks_total": len(tasks),
            "updated_at": s.get("updated_at", ""),
        })
        if len(out) >= limit:
            break
    return out

def _global_lessons_path() -> Path:
    return Path(_data_dir()) / "lessons.md"

def _global_lessons_text(max_chars: int = 3000) -> str:
    try:
        return _global_lessons_path().read_text(
            encoding="utf-8", errors="replace").strip()[:max_chars]
    except OSError:
        return ""

def save_global_lessons(content: str) -> dict:
    path = _global_lessons_path()
    text = (content or "").strip()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if text:
            path.write_text(text + "\n", encoding="utf-8")
        elif path.exists():
            path.unlink()
    except OSError as exc:
        raise HTTPException(400, f"Could not save lessons: {exc}")
    return {"content": text}

async def memory(project: Optional[str] = None,
                 workspace: Optional[str] = None) -> dict:
    """Return the project's remembered notes, prior sessions and global lessons."""
    info = preview_project_workspace(project, workspace)
    ws = info["workspace"]
    return {"workspace": ws,
            "project_md": _project_memory_text(ws) if ws else "",
            "sessions": await _prior_sessions(ws) if ws else [],
            "global_lessons": _global_lessons_text()}

async def save_memory(project: Optional[str], workspace: Optional[str],
                      content: str) -> dict:
    """Write (or clear, when empty) the project's PROJECT.md."""
    ws = resolve_project_workspace(project, workspace)
    if not ws:
        raise HTTPException(400, "A project folder or name is required")
    path = Path(ws) / "PROJECT.md"
    text = (content or "").strip()
    try:
        if text:
            path.write_text(text + "\n", encoding="utf-8")
        elif path.exists():
            path.unlink()
    except OSError as exc:
        raise HTTPException(400, f"Could not save project memory: {exc}")
    return await memory(project, workspace)

def resolve_project_workspace(project: Optional[str],
                              workspace: Optional[str] = None) -> str:
    """Resolve a project folder path or name to an existing workspace directory.

    An explicit workspace wins. A path-like project is expanded and created
    where the user pointed it; a bare name becomes DATA_DIR/projects/<slug>.
    Returns "" when neither a project nor a workspace was supplied.
    """
    target = _project_target(project, workspace)
    if target is None:
        return ""
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HTTPException(400, f"Could not create project folder {target}: {exc}")
    return str(target)

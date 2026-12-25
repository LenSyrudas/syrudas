"""Top-level run orchestrator for Syrudas.

codex-agent already plans and reviews *inside* one run. This layer sits above
it: it owns a goal, can ask the local planner model to split that goal into
tasks, starts normal swarm runs (parallel across distinct workspaces, serialized
when a task needs an exclusive model), watches them, and asks again. It retries
failed runs with the failure summary until the goal succeeds or the attempt
budget is spent. Every child is an ordinary swarm_runs row, so it shows up in
the sidebar and keeps its own event log.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Optional

import httpx
from fastapi import HTTPException

from . import db
from .config import DATA_DIR, DEFAULT_WORKSPACE
from .routes.swarm import (
    SWARM_PROFILES,
    _active_run_in_workspace,
    _python_cmd,
    _swarm_path,
    start_swarm_run,
    stop_run,
)

log = logging.getLogger(__name__)

MAX_PLAN_TASKS = 6
_PLANNER_MODEL = "codestral"
# Profiles that load a model spanning both GPUs (qwen3-coder-next) must not
# overlap another planned run, even in a different workspace.
_EXCLUSIVE_MODELS = {"qwen3-coder-next"}
_TASKS: dict[str, asyncio.Task] = {}
_STOPPING: set[str] = set()
_EVOLUTION_TASKS: set[asyncio.Task] = set()


def _error_signature(text: str) -> str:
    norm = re.sub(r"\d+", "#", " ".join(str(text or "").lower().split()))
    return norm[:220]


def _run_made_changes(row: Optional[dict]) -> bool:
    """True when the child run wrote any file (evidence of forward progress)."""
    if not row:
        return True
    for line in str(row.get("events") or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        if ev.get("type") == "file_written":
            return True
        if ev.get("type") in ("result", "run_end"):
            fw = ev.get("files_written")
            if isinstance(fw, list) and fw:
                return True
    return False


def _escalate_config(holder: dict, profiles: list[dict]) -> str:
    """Rotate coder models or switch to the heavy-coding profile."""
    coders = [c for c in (holder.get("coder_models") or []) if c]
    if len(coders) > 1:
        rotated = coders[1:] + coders[:1]
        holder["coder_models"] = rotated
        if isinstance(holder.get("agent_models"), dict):
            holder["agent_models"] = {**holder["agent_models"],
                                      "coder": rotated[0]}
        return f"rotated coder model to {rotated[0]}"
    current = holder.get("profile_id")
    heavy = next((p for p in profiles if p["id"] == "heavy-coding"), None)
    if heavy and current != "heavy-coding":
        holder["profile_id"] = "heavy-coding"
        holder["agent_models"] = dict(heavy.get("agent_models") or {})
        holder["coder_models"] = list(heavy.get("coder_models") or [])
        return "switched profile to heavy-coding"
    return ""


_SNAPSHOT_IGNORE_DIRS = {
    ".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache",
    ".ruff_cache", "runs", "release", "dist", "build", "site-packages",
}


def _ignore_snapshot(dirpath: str, names: list[str]) -> set[str]:
    return {n for n in names
            if n in _SNAPSHOT_IGNORE_DIRS or n.startswith("runs-")}


def _iter_workspace_files(root: Path) -> list[Path]:
    out: list[Path] = []
    if not root.is_dir():
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d not in _SNAPSHOT_IGNORE_DIRS
                       and not d.startswith("runs-")]
        for fn in filenames:
            p = Path(dirpath) / fn
            try:
                if p.stat().st_size > 5_000_000:
                    continue
            except OSError:
                continue
            out.append(p.relative_to(root))
            if len(out) >= 4000:
                return out
    return out


def _snapshot_workspace(workspace: str, session_id: str, task_id: str,
                        attempt: int) -> Optional[Path]:
    root = Path(workspace)
    if not root.is_dir():
        return None
    dest = (Path(DATA_DIR) / "workspace_snapshots" / session_id
            / f"{task_id}-attempt{attempt}")
    try:
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(root, dest, ignore=_ignore_snapshot, dirs_exist_ok=True)
        return dest
    except OSError:
        return None


def _workspace_diff(snapshot: Path, workspace: str, session_id: str,
                    task_id: str, attempt: int) -> dict:
    root = Path(workspace)

    def hashes(base: Path) -> dict[str, str]:
        out: dict[str, str] = {}
        for rel in _iter_workspace_files(base):
            try:
                out[str(rel).replace("\\", "/")] = hashlib.sha256(
                    (base / rel).read_bytes()).hexdigest()
            except OSError:
                continue
        return out

    before = hashes(snapshot)
    after = hashes(root)
    diff = {
        "added": sorted(k for k in after if k not in before),
        "modified": sorted(k for k in after
                           if k in before and after[k] != before[k]),
        "deleted": sorted(k for k in before if k not in after),
    }
    try:
        ddir = Path(DATA_DIR) / "workspace_diffs" / session_id
        ddir.mkdir(parents=True, exist_ok=True)
        (ddir / f"{task_id}-attempt{attempt}.json").write_text(
            json.dumps(diff, indent=2), encoding="utf-8")
    except OSError:
        pass
    return diff


def _restore_workspace(snapshot: Path, workspace: str) -> None:
    root = Path(workspace)
    snap_files = set(_iter_workspace_files(snapshot))
    for rel in _iter_workspace_files(root):
        if rel not in snap_files:
            try:
                (root / rel).unlink()
            except OSError:
                pass
    for rel in snap_files:
        try:
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(snapshot / rel, target)
        except OSError:
            pass


def _run_tool(cmd: list[str], timeout: float = 30.0) -> bool:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=timeout)
        return res.returncode == 0
    except Exception:
        return False


def preflight_project(workspace: str, goal: str = "") -> dict:
    """Check/install essential project tools; fail fast with a clear report."""
    root = Path(workspace)
    checks: list[dict] = []
    installed: list[str] = []
    missing: list[str] = []
    if not root.is_dir():
        return {"ok": True, "checks": checks, "installed": installed,
                "missing": missing, "report": ""}
    py_files = 0
    for p in root.rglob("*.py"):
        rel = str(p.relative_to(root)).replace("\\", "/").lower()
        if any(x in rel for x in ("node_modules/", ".venv/", "runs/",
                                  "__pycache__/")):
            continue
        py_files += 1
        if py_files >= 1:
            break
    if py_files:
        py = _python_cmd()
        ok = _run_tool([*py, "-m", "pytest", "--version"], 20)
        if not ok:
            if _run_tool([*py, "-m", "pip", "install", "pytest"], 180):
                installed.append("pytest")
                ok = _run_tool([*py, "-m", "pytest", "--version"], 20)
        if ok:
            checks.append({"name": "pytest", "ok": True, "detail": "available"})
        else:
            missing.append("pytest (Python test runner)")
            checks.append({"name": "pytest", "ok": False,
                           "detail": "missing and could not be installed"})
        has_pyinstaller = _run_tool([*py, "-m", "PyInstaller", "--version"], 20)
        checks.append({"name": "pyinstaller", "ok": has_pyinstaller,
                       "detail": "available" if has_pyinstaller
                       else "not installed (build stage will install it)"})
    if (root / "package.json").is_file():
        for tool in ("node", "npm"):
            found = shutil.which(tool)
            if found:
                checks.append({"name": tool, "ok": True, "detail": found})
            else:
                missing.append(tool)
                checks.append({"name": tool, "ok": False,
                               "detail": "not found on PATH"})
    report = "; ".join(f"{c['name']}: {c['detail']}" for c in checks)
    return {"ok": not missing, "checks": checks, "installed": installed,
            "missing": missing, "report": report}


def _audit_findings_from_error(summary: str) -> list[str]:
    text = str(summary or "")
    if "Audit failed" not in text and "Held-out acceptance tests failed" not in text:
        return []
    parts = re.findall(r"\[(?:low|medium|high|critical)\]\s*([^;\n]+)", text)
    if not parts:
        tail = text.split("Audit failed:", 1)[-1].strip()
        return [tail[:400]] if tail else []
    return [p.strip()[:400] for p in parts if p.strip()][:2]


def _adapt_plan_after_audit(plan: dict, task: dict,
                            summary: str) -> list[str]:
    """Turn audit findings into follow-up tasks in the plan graph."""
    findings = _audit_findings_from_error(summary)
    if not findings:
        return []
    tasks = plan.get("tasks") or []
    if len(tasks) >= 12 or int(task.get("followups_created") or 0) >= 2:
        return []
    existing_ids = {str(t.get("id")) for t in tasks}
    new_tasks: list[dict] = []
    for finding in findings[:2]:
        n = 1
        while f"{task['id']}f{n}" in existing_ids:
            n += 1
        fid = f"{task['id']}f{n}"
        existing_ids.add(fid)
        new_tasks.append({
            "id": fid,
            "title": f"Fix audit finding: {finding[:60]}",
            "workspace": task.get("workspace") or plan.get("workspace"),
            "profile_id": task.get("profile_id") or plan.get("profile_id") or "forge",
            "task": (
                f"Fix this audit finding from the previous attempt in this project: {finding}\n"
                f"Original task: {task.get('original_task') or task.get('task') or ''}\n"
                "Make the required behaviour work, keep all tests passing, and "
                "add a regression test for the missing behaviour."),
            "original_task": finding,
            "depends_on": [task["id"]],
            "status": "pending", "run_id": None, "attempts": 0, "error": "",
            "agent_models": dict(task.get("agent_models") or {}),
            "coder_models": list(task.get("coder_models") or []),
        })
    if not new_tasks:
        return []
    new_ids = [t["id"] for t in new_tasks]
    tasks.extend(new_tasks)
    new_id_set = set(new_ids)
    for other in tasks:
        if other.get("id") in new_id_set:
            continue
        deps = other.get("depends_on") or []
        if task["id"] in deps:
            for fid in new_ids:
                if fid not in deps:
                    deps.append(fid)
            other["depends_on"] = deps
    task["status"] = "success"
    task["run_id"] = None
    task["error"] = f"followed up by {', '.join(new_ids)}: {summary[:300]}"
    task["followups_created"] = int(task.get("followups_created") or 0) + len(new_tasks)
    return new_ids


def _uses_exclusive(task: dict) -> bool:
    used = set((task.get("agent_models") or {}).values())
    used.update(task.get("coder_models") or [])
    return bool(used & _EXCLUSIVE_MODELS)


def _profiles() -> list[dict]:
    return list(SWARM_PROFILES)


def choose_profile(goal: str, profile_id: Optional[str] = None) -> dict:
    """Pick an existing profile; a simple keyword fallback when none is given."""
    profiles = _profiles()
    if profile_id:
        for profile in profiles:
            if profile["id"] == profile_id:
                return profile
        raise HTTPException(404, f"Unknown swarm profile: {profile_id}")
    text = (goal or "").lower()
    preferred = "forge"
    if any(word in text for word in ("heavy", "large", "full repo", "whole repo")):
        preferred = "heavy-coding"
    elif any(word in text for word in ("reason", "architecture", "design", "plan")):
        preferred = "reasoning"
    for profile in profiles:
        if profile["id"] == preferred:
            return profile
    return profiles[0]


def _extract_json(text: str):
    """Pull the first JSON object out of an LLM reply (code fences allowed)."""
    if not text:
        return None
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(text[start:end + 1])
    except (TypeError, ValueError):
        return None


def _parse_plan(content: str, base_workspace: str, profiles: list[dict],
                default_profile: dict) -> Optional[dict]:
    """Validate a planner reply into task dicts.

    Unknown profiles and non-existent workspaces fall back to the defaults;
    dependencies may only point at earlier tasks so the plan is acyclic.
    """
    data = _extract_json(content)
    if not isinstance(data, dict):
        return None
    raw_tasks = data.get("tasks")
    if not isinstance(raw_tasks, list):
        return None
    by_profile = {p["id"]: p for p in profiles}
    if profiles:
        # Every task that names an unknown profile gets this one, so it has to
        # come from the offered list - the goal-keyword pick may be a profile
        # the caller filtered out because the loader cannot serve it.
        default_profile = _served_default(default_profile, profiles)
    tasks: list[dict] = []
    id_map: dict[str, str] = {}
    raw_deps: list[list] = []
    for raw in raw_tasks[:MAX_PLAN_TASKS]:
        if not isinstance(raw, dict):
            continue
        task_text = str(raw.get("task") or raw.get("prompt")
                        or raw.get("description") or "").strip()
        if not task_text:
            continue
        workspace = str(raw.get("workspace") or base_workspace).strip()
        if not os.path.isabs(workspace) or not os.path.isdir(workspace):
            workspace = base_workspace
        pid = str(raw.get("profile_id") or raw.get("profile") or "").strip()
        profile = by_profile.get(pid, default_profile)
        tid = f"t{len(tasks) + 1}"
        tasks.append({
            "id": tid,
            "title": str(raw.get("title") or f"Task {len(tasks) + 1}")[:100],
            "workspace": workspace,
            "profile_id": profile["id"],
            "task": task_text,
            "original_task": task_text,
            "depends_on": [],
            "status": "pending",
            "run_id": None,
            "attempts": 0,
            "error": "",
            "agent_models": profile.get("agent_models") or {},
            "coder_models": profile.get("coder_models") or [],
        })
        raw_id = raw.get("id")
        if raw_id is not None:
            id_map[str(raw_id)] = tid
        id_map[tid] = tid
        title = str(raw.get("title") or "").strip()
        if title:
            id_map[title] = tid
        deps = raw.get("depends_on") or raw.get("deps") or []
        if isinstance(deps, (str, int)):
            deps = [deps]
        raw_deps.append(deps if isinstance(deps, list) else [])
    if not tasks:
        return None
    # Resolve dependencies after all ids exist: accepts forward references
    # (plan editing can reorder tasks) and drops self/cyclic edges.
    graph: dict[str, set[str]] = {t["id"]: set() for t in tasks}
    for task, deps in zip(tasks, raw_deps):
        tid = task["id"]
        for dep in deps:
            target = id_map.get(str(dep))
            if not target and isinstance(dep, int) and 0 <= dep < len(tasks):
                target = tasks[dep]["id"]
            if not target or target == tid or target in graph[tid]:
                continue
            stack = [target]
            seen: set[str] = set()
            cycle = False
            while stack:
                node = stack.pop()
                if node == tid:
                    cycle = True
                    break
                if node in seen:
                    continue
                seen.add(node)
                stack.extend(graph.get(node, ()))
            if cycle:
                continue
            graph[tid].add(target)
            task["depends_on"].append(target)
    return {"summary": str(data.get("summary") or "").strip()[:400],
            "tasks": tasks}


async def _loader_model_ids(port: int) -> set[str]:
    """Model ids the loader can serve; empty on failure (caller keeps all)."""
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=4.0)) as client:
            resp = await client.get(f"http://127.0.0.1:{port}/v1/models")
            resp.raise_for_status()
            data = resp.json()
        return {str(m.get("id")) for m in data.get("data") or [] if m.get("id")}
    except Exception:
        return set()


def _profile_models(profile: dict) -> set[str]:
    used = set((profile.get("agent_models") or {}).values())
    used.update(profile.get("coder_models") or [])
    return used


async def _available_profile(profile: dict, profiles: list[dict]) -> dict:
    """Never fall back to a profile whose model the live loader cannot serve."""
    try:
        from .model_loader import _loader_dir, _loader_port
        model_ids = await _loader_model_ids(_loader_port(_loader_dir()))
    except Exception:
        return profile
    if not model_ids:
        return profile
    if _profile_models(profile) <= model_ids:
        return profile
    for candidate in profiles:
        if candidate["id"] == "forge" and _profile_models(candidate) <= model_ids:
            return candidate
    for candidate in profiles:
        if _profile_models(candidate) and _profile_models(candidate) <= model_ids:
            return candidate
    return profile


def _served_default(default_profile: dict, profiles: list[dict]) -> dict:
    """The profile a task may fall back to. _parse_plan gives it to every task
    that names an unknown profile, so it must come from the served list; the
    goal-keyword pick can be a profile the loader was just proven not to serve."""
    ids = {p["id"] for p in profiles}
    if default_profile["id"] in ids:
        return default_profile
    return next((p for p in profiles if p["id"] == "forge"), profiles[0])


async def plan_tasks(goal: str, base_workspace: str, profiles: list[dict],
                     default_profile: dict, model: Optional[str] = None
                     ) -> Optional[dict]:
    """Ask the local loader model for a small task plan. None = fall back."""
    model = (model or os.environ.get("SYRUDAS_ORCHESTRATOR_MODEL")
             or _PLANNER_MODEL)
    try:
        from .model_loader import _loader_dir, _loader_port
        port = _loader_port(_loader_dir())
    except Exception:
        return None
    # Never route a planned task to a profile whose model the loader cannot
    # serve (e.g. qwen3.8 is disabled in the live config, so Everyday would 503).
    model_ids = await _loader_model_ids(port)
    if model_ids:
        usable = []
        for profile in profiles:
            used = set((profile.get("agent_models") or {}).values())
            used.update(profile.get("coder_models") or [])
            if used and used <= model_ids:
                usable.append(profile)
        if usable:
            profiles = usable
    profile_lines = "\n".join(
        f"- {p['id']}: {p['name']} — {p.get('description', '')}"
        for p in profiles)
    memory_text = _project_memory_text(base_workspace)
    prior_sessions = await _prior_sessions(base_workspace)
    global_lessons = _global_lessons_text()
    system = (
        "You are the planning layer of a local coding orchestrator. "
        "Decompose the user's goal into independent codex-agent tasks when "
        "that is genuinely useful; otherwise return one task.\n"
        "Return ONLY JSON with this shape:\n"
        '{"summary": "one line", "tasks": [{"id": "t1", "title": "short", '
        '"workspace": "absolute existing directory", "profile_id": "forge", '
        '"task": "complete self-contained brief", "depends_on": []}]}\n'
        "Rules: 1-4 tasks; each task is a standalone run, not a note; use the "
        "given workspace unless the goal explicitly names another existing "
        "directory; independent tasks in different workspaces may run in "
        "parallel; tasks in the same workspace run sequentially; depends_on "
        "may only name earlier task ids; prefer one task if unsure. "
        "If project_memory, prior_sessions or global_lessons are provided, "
        "build on them: do not redo work already completed, respect recorded "
        "decisions and gotchas, and avoid repeating approaches that failed "
        "before.\n"
        f"Available profiles:\n{profile_lines}"
    )
    user = json.dumps({
        "goal": goal,
        "workspace": base_workspace,
        "profile_ids": [p["id"] for p in profiles],
        "project_memory": memory_text,
        "prior_sessions": prior_sessions,
        "global_lessons": global_lessons,
    }, ensure_ascii=False)
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": 0.2,
        "max_tokens": 600,
        "stream": False,
    }
    content = ""
    for attempt in range(2):
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=8.0)) as client:
                resp = await client.post(
                    f"http://127.0.0.1:{port}/v1/chat/completions", json=payload)
                resp.raise_for_status()
                data = resp.json()
            content = (data.get("choices") or [{}])[0].get("message", {}).get("content", "")
            break
        except Exception as exc:
            log.info("[orchestrator] planner call failed (%s); attempt %d",
                     exc, attempt + 1)
            if attempt == 0:
                await asyncio.sleep(2)
                continue
            return None
    planned = _parse_plan(content, base_workspace, profiles, default_profile)
    if planned is not None:
        try:
            revised = await _critique_plan(
                goal, base_workspace, profiles, default_profile, planned, model)
            if revised is not None:
                planned = revised
        except Exception:
            pass
    return planned


async def _critique_plan(goal: str, base_workspace: str, profiles: list[dict],
                         default_profile: dict, planned: dict,
                         model: str) -> Optional[dict]:
    """Independent plan critic: revise the plan before any code is written."""
    if not planned or not planned.get("tasks"):
        return None
    try:
        from .model_loader import _loader_dir, _loader_port
        port = _loader_port(_loader_dir())
    except Exception:
        return None
    profile_lines = "\n".join(
        f"- {p['id']}: {p['name']} — {p.get('description', '')}"
        for p in profiles)
    system = (
        "You are the independent PLAN CRITIC of a coding orchestrator. Review "
        "the proposed task plan against the user's goal before implementation "
        "starts.\n"
        "Check for: missing requirements or acceptance criteria, tasks too "
        "vague to verify, missing edge cases/error handling, missing "
        "verification, risky assumptions, wrong dependencies, or unnecessary "
        "work.\n"
        "Return ONLY JSON with this shape:\n"
        '{"summary": "one line", "tasks": [{"id": "t1", "title": "short", '
        '"workspace": "absolute existing directory", "profile_id": "forge", '
        '"task": "complete self-contained brief", "depends_on": []}]}\n'
        "Fix gaps, add missing tasks (max 6), remove duplicates, correct "
        "dependencies. If the plan already fully covers the goal, return it "
        "unchanged. Use the existing absolute workspace unless the goal names "
        "another existing directory; only use valid profile ids. If "
        "project_memory, prior_sessions or global_lessons are provided, respect "
        "them and avoid repeating failed approaches.\n"
        f"Available profiles:\n{profile_lines}"
    )
    user = json.dumps({
        "goal": goal,
        "workspace": base_workspace,
        "plan": planned,
        "profile_ids": [p["id"] for p in profiles],
        "project_memory": _project_memory_text(base_workspace)[:3000],
        "prior_sessions": await _prior_sessions(base_workspace),
        "global_lessons": _global_lessons_text(),
    }, ensure_ascii=False)
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": 0.2,
        "max_tokens": 1200,
        "stream": False,
    }
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=8.0)) as client:
            resp = await client.post(
                f"http://127.0.0.1:{port}/v1/chat/completions", json=payload)
            resp.raise_for_status()
            data = resp.json()
        content = (data.get("choices") or [{}])[0].get("message", {}).get("content", "")
    except Exception:
        return None
    return _parse_plan(content, base_workspace, profiles, default_profile)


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
            env = dict(os.environ)
            env["SYRUDAS_LESSONS_PATH"] = str(Path(DATA_DIR) / "lessons.md")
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
        _schedule_skill_evolution()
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


async def report_bug(workspace: Optional[str], description: str,
                     project: Optional[str] = None,
                     profile_id: Optional[str] = None) -> dict:
    """Record a user bug report, add a regression test, reopen a fix task."""
    desc = " ".join((description or "").split())
    if not desc:
        raise HTTPException(400, "A bug description is required")
    ws = resolve_project_workspace(project, workspace)
    if not ws:
        raise HTTPException(400, "A project folder or name is required")
    date = time.strftime("%Y-%m-%d")
    _append_global_lesson(f"- [{date}] bug-report: {desc[:220]}")
    pmd = Path(ws) / "PROJECT.md"
    try:
        existing = (pmd.read_text(encoding="utf-8", errors="replace")
                    if pmd.exists() else "# Project\n")
        pmd.write_text(existing.rstrip()
                       + f"\n\n## Reported Bug ({date})\n{desc}\n",
                       encoding="utf-8")
    except OSError:
        pass
    test_path = None
    try:
        test_path = await _generate_regression_test(ws, desc)
    except Exception:
        test_path = None
    goal = f"Fix this reported bug and keep the regression test passing: {desc}"
    session = await start(goal, workspace=ws, profile_id=profile_id,
                          decompose=True)
    return {"ok": True, "workspace": ws, "regression_test": test_path,
            "session": session, "lesson": desc}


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
    return (Path(DATA_DIR) / "projects" / _project_slug(raw)).resolve()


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
    return Path(DATA_DIR) / "lessons.md"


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


async def launch(goal: str, project: Optional[str] = None,
                 workspace: Optional[str] = None,
                 profile_id: Optional[str] = None,
                 agent_models: Optional[dict] = None,
                 coder_models: Optional[list[str]] = None,
                 planner_model: Optional[str] = None) -> dict:
    """One-step entry: project + goal -> plan -> start the agent swarm."""
    resolved = resolve_project_workspace(project, workspace)
    if not resolved:
        raise HTTPException(400, "A project folder or name is required")
    return await start(
        goal, resolved, profile_id, agent_models, coder_models,
        True, planner_model)


def _followup_message(goal: str, status: str, summary: str) -> str:
    reason = " ".join((summary or "").split())[:1200]
    return (
        "A previous orchestrated attempt at this goal ended with status "
        f"'{status}'.\nFailure summary: {reason or '(none recorded)'}\n"
        "Continue the same goal in this workspace. Inspect the actual files "
        "and logs, fix the root cause of that failure, and finish the task. "
        f"Original goal: {goal}"
    )


async def _wait_for_run(session_id: str, run_id: str) -> str:
    """Block until the child run leaves 'running', or the session is stopped."""
    while True:
        session = await db.get_orchestrator_run(session_id)
        if session is None:
            return "stopped"
        if session["status"] in ("stopping", "stopped"):
            return "stopped"
        if session_id in _STOPPING:
            return "stopped"
        row = await db.get_swarm_run(run_id)
        if row is None:
            return "failed"
        if row.get("status") != "running":
            return str(row.get("status") or "failed")
        await asyncio.sleep(3)


async def _wait_for_workspace(workspace: str, session_id: str) -> bool:
    """Wait until the workspace lock is free. False if the session stopped."""
    while _active_run_in_workspace(workspace):
        if session_id in _STOPPING:
            return False
        await asyncio.sleep(3)
    return True


async def _supervise(session_id: str, first_run_id: str) -> None:
    try:
        run_id = first_run_id
        error_history: list[str] = []
        last_sig = ""
        stuck_count = 0
        while True:
            status = await _wait_for_run(session_id, run_id)
            session = await db.get_orchestrator_run(session_id)
            if session is None:
                return
            if status == "success":
                snap = (session.get("plan") or {}).get("snapshot_dir")
                if snap and Path(snap).is_dir():
                    try:
                        _workspace_diff(Path(snap), session["workspace"],
                                        session_id, "single",
                                        int(session.get("attempts") or 1))
                        shutil.rmtree(snap, ignore_errors=True)
                    except Exception:
                        pass
                await db.update_orchestrator_run(session_id, status="success",
                                                 error="")
                _record_retro(session.get("goal", ""), "success",
                              attempts=int(session.get("attempts") or 0))
                return
            if status == "stopped" or session_id in _STOPPING:
                await db.update_orchestrator_run(
                    session_id, status="stopped", error="stopped by user")
                return

            attempts = int(session.get("attempts") or 0)
            plan = session.get("plan") or {}

            if not await _wait_for_workspace(session["workspace"], session_id):
                await db.update_orchestrator_run(
                    session_id, status="stopped", error="stopped by user")
                return
            run_row = await db.get_swarm_run(run_id)
            summary = (run_row or {}).get("error_summary") or ""
            snap = plan.get("snapshot_dir")
            if snap and Path(snap).is_dir():
                try:
                    _workspace_diff(Path(snap), session["workspace"],
                                    session_id, "single",
                                    int(session.get("attempts") or 1))
                    _restore_workspace(Path(snap), session["workspace"])
                except Exception:
                    pass
            sig = _error_signature(summary)
            if not _run_made_changes(run_row):
                sig = "no-diff:" + sig
            error_history.append(sig)
            error_history = error_history[-4:]
            stuck_count = stuck_count + 1 if sig == last_sig else 1
            last_sig = sig
            oscillating = (len(error_history) >= 3
                           and error_history[-1] == error_history[-3])
            prefix = ""
            if stuck_count >= 2 or oscillating:
                action = _escalate_config(plan, _profiles())
                if action:
                    await db.update_orchestrator_run(session_id, plan=plan)
                    prefix = (
                        f"STUCK ESCALATION ({action}): the previous attempts "
                        f"failed with the same/no-progress result {stuck_count} "
                        "time(s). Change approach; do not repeat the same fix. ")
                    stuck_count = 0
                    error_history = []
                    last_sig = ""
            message = prefix + _followup_message(session["goal"], status, summary)
            try:
                row, _active = await start_swarm_run(
                    message, session["workspace"],
                    plan.get("agent_models") or None,
                    plan.get("coder_models") or None)
            except HTTPException as exc:
                log.warning("[orchestrator %s] follow-up start failed: %s",
                            session_id[:8], exc.detail)
                await asyncio.sleep(5)
                continue
            run_ids = list(session.get("run_ids") or [])
            run_ids.append(row["id"])
            await db.update_orchestrator_run(
                session_id, current_run_id=row["id"], run_ids=run_ids,
                attempts=attempts + 1)
            run_id = row["id"]
            log.info("[orchestrator %s] attempt %d started run %s",
                     session_id[:8], attempts + 1, run_id[:8])
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # a supervisor bug must not vanish silently
        log.exception("[orchestrator %s] supervisor failed", session_id[:8])
        try:
            await db.update_orchestrator_run(
                session_id, status="failed", error=f"orchestrator error: {exc}")
        except Exception:
            pass
    finally:
        _TASKS.pop(session_id, None)
        _STOPPING.discard(session_id)


async def _stop_plan_runs(plan: dict) -> None:
    for task in plan.get("tasks") or []:
        if task.get("status") == "running" and task.get("run_id"):
            try:
                await stop_run(task["run_id"])
            except HTTPException:
                pass


def _single_task_plan(goal: str, workspace: str, profile: dict,
                      use_agents: dict, use_coders: list[str]) -> dict:
    return {"summary": "single task (planner unavailable or not used)",
            "tasks": [{
                "id": "t1", "title": " ".join(goal.split())[:80],
                "workspace": workspace, "profile_id": profile["id"],
                "task": goal, "original_task": goal, "depends_on": [],
                "status": "pending", "run_id": None, "attempts": 0,
                "error": "", "agent_models": use_agents,
                "coder_models": use_coders,
            }]}


async def _plan_loop(session_id: str) -> None:
    """Execute a task plan: parallel across workspaces, retries per task."""
    try:
        while True:
            session = await db.get_orchestrator_run(session_id)
            if session is None:
                return
            if session["status"] in ("stopping", "stopped") or session_id in _STOPPING:
                await _stop_plan_runs(session.get("plan") or {})
                await db.update_orchestrator_run(
                    session_id, status="stopped",
                    error=session.get("error") or "stopped by user")
                return
            plan = dict(session.get("plan") or {})
            tasks = plan.get("tasks") or []
            if not tasks:
                await db.update_orchestrator_run(
                    session_id, status="failed", error="plan has no tasks")
                return
            by_id = {t["id"]: t for t in tasks}
            changed = False

            # A failed dependency blocks everything downstream of it.
            for task in tasks:
                if task.get("status") != "pending":
                    continue
                dep_states = [by_id[d].get("status") for d in task.get("depends_on") or []
                              if d in by_id]
                if any(s in ("failed", "skipped", "stopped") for s in dep_states):
                    task["status"] = "skipped"
                    task["error"] = "blocked by failed dependency"
                    changed = True

            # Start every ready task whose workspace is free. Distinct
            # workspaces fan out; same-workspace tasks naturally queue.
            running = [t for t in tasks if t.get("status") == "running"]
            running_exclusive = any(_uses_exclusive(t) for t in running)
            for task in tasks:
                if task.get("status") != "pending":
                    continue
                deps = task.get("depends_on") or []
                if any(by_id.get(d, {}).get("status") != "success" for d in deps):
                    continue
                workspace = task.get("workspace") or session["workspace"]
                if _active_run_in_workspace(workspace):
                    continue
                if running_exclusive:
                    continue
                if _uses_exclusive(task) and running:
                    continue
                attempt_no = int(task.get("attempts") or 0) + 1
                snap = _snapshot_workspace(workspace, session_id,
                                           str(task["id"]), attempt_no)
                if snap:
                    task["snapshot_dir"] = str(snap)
                    task["snapshot_attempt"] = attempt_no
                try:
                    row, _active = await start_swarm_run(
                        task.get("task") or task.get("original_task") or "",
                        workspace, task.get("agent_models") or None,
                        task.get("coder_models") or None)
                except HTTPException as exc:
                    if getattr(exc, "status_code", None) == 409:
                        if snap:
                            shutil.rmtree(snap, ignore_errors=True)
                            task["snapshot_dir"] = None
                        continue
                    if task.get("snapshot_dir"):
                        shutil.rmtree(task["snapshot_dir"], ignore_errors=True)
                        task["snapshot_dir"] = None
                    task["error"] = str(exc.detail)[:500]
                    task["status"] = "pending"
                    changed = True
                    continue
                task["status"] = "running"
                task["run_id"] = row["id"]
                task["attempts"] = int(task.get("attempts") or 0) + 1
                task["error"] = ""
                running.append(task)
                if _uses_exclusive(task):
                    running_exclusive = True
                run_ids = list(session.get("run_ids") or [])
                run_ids.append(row["id"])
                session["run_ids"] = run_ids
                session["attempts"] = int(session.get("attempts") or 0) + 1
                session["current_run_id"] = row["id"]
                changed = True
                log.info("[orchestrator %s] task %s started run %s",
                         session_id[:8], task["id"], row["id"][:8])

            # Poll active child runs; retry a failed task within its budget.
            for task in tasks:
                if task.get("status") != "running":
                    continue
                run_id = task.get("run_id")
                row = await db.get_swarm_run(run_id) if run_id else None
                if row is None:
                    task["status"] = "pending"
                    task["run_id"] = None
                    task["error"] = "run row missing"
                    changed = True
                    continue
                if row.get("status") == "running":
                    continue
                rstatus = str(row.get("status") or "failed")
                if rstatus == "success":
                    snap = task.get("snapshot_dir")
                    if snap and Path(snap).is_dir():
                        try:
                            _workspace_diff(Path(snap), workspace, session_id,
                                            str(task["id"]),
                                            int(task.get("snapshot_attempt") or 1))
                            shutil.rmtree(snap, ignore_errors=True)
                        except Exception:
                            pass
                    task["snapshot_dir"] = None
                    task["status"] = "success"
                    task["error"] = ""
                    changed = True
                elif rstatus == "stopped":
                    task["status"] = "stopped"
                    task["error"] = row.get("error_summary") or "stopped"
                    changed = True
                else:
                    summary = row.get("error_summary") or ""
                    original = task.get("original_task") or task.get("task") or ""
                    ws_task = task.get("workspace") or session["workspace"]
                    new_ids = _adapt_plan_after_audit(plan, task, summary)
                    if new_ids:
                        snap = task.get("snapshot_dir")
                        if snap and Path(snap).is_dir():
                            try:
                                _workspace_diff(Path(snap), ws_task, session_id,
                                                str(task["id"]),
                                                int(task.get("snapshot_attempt") or 1))
                                shutil.rmtree(snap, ignore_errors=True)
                            except Exception:
                                pass
                        task["snapshot_dir"] = None
                        changed = True
                        log.info("[orchestrator %s] task %s adapted: follow-up %s",
                                 session_id[:8], task["id"], ", ".join(new_ids))
                        continue
                    snap = task.get("snapshot_dir")
                    if snap and Path(snap).is_dir():
                        try:
                            _workspace_diff(Path(snap), ws_task, session_id,
                                            str(task["id"]),
                                            int(task.get("snapshot_attempt") or 1))
                            _restore_workspace(Path(snap), ws_task)
                            shutil.rmtree(snap, ignore_errors=True)
                        except Exception:
                            pass
                    task["snapshot_dir"] = None
                    sig = _error_signature(summary)
                    if not _run_made_changes(row):
                        sig = "no-diff:" + sig
                    history = list(task.get("error_history") or [])
                    history.append(sig)
                    history = history[-4:]
                    task["error_history"] = history
                    same = (int(task.get("stuck_count") or 0) + 1
                            if sig == task.get("last_error_sig") else 1)
                    task["last_error_sig"] = sig
                    task["stuck_count"] = same
                    oscillating = (len(history) >= 3
                                   and history[-1] == history[-3])
                    prefix = ""
                    if same >= 2 or oscillating:
                        action = _escalate_config(task, _profiles())
                        if action:
                            task["escalations"] = int(task.get("escalations") or 0) + 1
                            prefix = (
                                f"STUCK ESCALATION ({action}): the previous "
                                f"attempts failed with the same/no-progress "
                                f"result {same} time(s). Change approach; do "
                                "not repeat the same fix. ")
                            task["stuck_count"] = 0
                            task["error_history"] = []
                            task["last_error_sig"] = ""
                            log.info("[orchestrator %s] task %s escalated: %s",
                                     session_id[:8], task["id"], action)
                    task["task"] = prefix + _followup_message(
                        original, rstatus, summary)
                    task["status"] = "pending"
                    task["run_id"] = None
                    task["error"] = summary[:500]
                    changed = True

            states = [t.get("status") for t in tasks]
            if all(s == "success" for s in states):
                await db.update_orchestrator_run(
                    session_id, plan=plan,
                    run_ids=session.get("run_ids") or [],
                    attempts=int(session.get("attempts") or 0),
                    current_run_id=session.get("current_run_id"),
                    status="success", error="")
                _record_retro(session.get("goal", ""), "success",
                              attempts=int(session.get("attempts") or 0))
                return
            if not any(s in ("pending", "running") for s in states):
                reason = next(
                    (t.get("error") for t in tasks
                     if t.get("status") in ("failed", "stopped", "skipped")),
                    "task failed")
                await db.update_orchestrator_run(
                    session_id, plan=plan,
                    run_ids=session.get("run_ids") or [],
                    attempts=int(session.get("attempts") or 0),
                    current_run_id=session.get("current_run_id"),
                    status="failed", error=reason or "task failed")
                _record_retro(session.get("goal", ""), "failed",
                              reason or "task failed",
                              attempts=int(session.get("attempts") or 0))
                return
            if changed:
                await db.update_orchestrator_run(
                    session_id, plan=plan,
                    run_ids=session.get("run_ids") or [],
                    attempts=int(session.get("attempts") or 0),
                    current_run_id=session.get("current_run_id"))
            await asyncio.sleep(2)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.exception("[orchestrator %s] plan supervisor failed", session_id[:8])
        try:
            await db.update_orchestrator_run(
                session_id, status="failed", error=f"orchestrator error: {exc}")
        except Exception:
            pass
    finally:
        _TASKS.pop(session_id, None)
        _STOPPING.discard(session_id)


async def preview(goal: str, workspace: Optional[str] = None,
                  profile_id: Optional[str] = None,
                  agent_models: Optional[dict] = None,
                  coder_models: Optional[list[str]] = None,
                  planner_model: Optional[str] = None) -> dict:
    """Return a task plan without starting any run (for UI preview/edit)."""
    goal = (goal or "").strip()
    if not goal:
        raise HTTPException(400, "A goal is required")
    profiles = _profiles()
    profile = choose_profile(goal, profile_id)
    workspace = await resolve_workspace(workspace)
    planned = await plan_tasks(goal, workspace, profiles, profile, planner_model)
    if planned is None:
        if profile_id is None and agent_models is None and coder_models is None:
            # Same rule as start(): only the goal-keyword pick is checked
            # against the loader. An explicit pick is honored, so the preview
            # must not claim a profile the run will not actually use.
            profile = await _available_profile(profile, profiles)
        use_agents = dict(agent_models or {}) or (profile.get("agent_models") or {})
        use_coders = list(coder_models or []) or list(profile.get("coder_models") or [])
        tasks = _single_task_plan(goal, workspace, profile, use_agents, use_coders)["tasks"]
        summary = "single task (planner unavailable or not used)"
    else:
        tasks = planned["tasks"]
        summary = planned.get("summary", "")
        use_agents = dict(agent_models or {}) or (profile.get("agent_models") or {})
        use_coders = list(coder_models or []) or list(profile.get("coder_models") or [])
    return {
        "summary": summary,
        "planned": planned is not None,
        "profile_id": profile["id"],
        "profile_name": profile["name"],
        "workspace": workspace,
        "planner_model": planner_model or os.environ.get("SYRUDAS_ORCHESTRATOR_MODEL") or _PLANNER_MODEL,
        "agent_models": use_agents,
        "coder_models": use_coders,
        "tasks": tasks,
    }


async def start(goal: str, workspace: Optional[str] = None,
                profile_id: Optional[str] = None,
                agent_models: Optional[dict] = None,
                coder_models: Optional[list[str]] = None,
                decompose: bool = False,
                planner_model: Optional[str] = None,
                plan_override: Optional[dict] = None) -> dict:
    """Create an orchestration session and start its first child run.

    decompose=False keeps the single-run supervisor; decompose=True asks the
    local loader model for a task plan and fans independent tasks out across
    their workspaces. plan_override skips planning and runs an approved plan.
    A planner failure falls back to one task.
    """
    goal = (goal or "").strip()
    if not goal:
        raise HTTPException(400, "A goal is required")
    profile = choose_profile(goal, profile_id)
    workspace = await resolve_workspace(workspace)
    preflight = preflight_project(workspace, goal)
    if not preflight["ok"]:
        detail = "Toolchain preflight failed: " + ", ".join(preflight["missing"])
        if preflight.get("report"):
            detail += " (" + preflight["report"] + ")"
        raise HTTPException(400, detail)
    profiles = _profiles()
    if profile_id is None and agent_models is None and coder_models is None:
        # The goal-keyword pick can name a profile the live loader cannot
        # serve ("design"/"plan" -> reasoning, whose coder is qwen3.8). The
        # single-run path has no planner to filter that, so the child's first
        # model call would 503. An explicit profile or model pick is the
        # caller's choice and is left alone.
        profile = await _available_profile(profile, profiles)
    use_agents = dict(agent_models or {}) or (profile.get("agent_models") or {})
    use_coders = list(coder_models or []) or list(profile.get("coder_models") or [])

    if decompose:
        planned = None
        if plan_override:
            planned = _parse_plan(json.dumps(plan_override), workspace,
                                  profiles, profile)
            if planned is not None:
                planned["summary"] = str(plan_override.get("summary")
                                         or planned.get("summary") or "")
        elif not plan_override:
            planned = await plan_tasks(goal, workspace, profiles, profile,
                                       planner_model)
        if planned is None:
            profile = await _available_profile(profile, profiles)
            if not agent_models:
                use_agents = profile.get("agent_models") or {}
            if not coder_models:
                use_coders = profile.get("coder_models") or []
        plan = {
            "profile_id": profile["id"],
            "profile_name": profile["name"],
            "task": goal,
            "workspace": workspace,
            "started_at": time.time(),
            "preflight": preflight,
            "strategy": "approved-plan" if plan_override else "llm-decompose",
            "planner_model": planner_model or os.environ.get(
                "SYRUDAS_ORCHESTRATOR_MODEL") or _PLANNER_MODEL,
            "summary": (planned or {}).get("summary", ""),
            "agent_models": use_agents,
            "coder_models": use_coders,
            "tasks": (planned or {}).get("tasks") or _single_task_plan(
                goal, workspace, profile, use_agents, use_coders)["tasks"],
        }
        session = await db.create_orchestrator_run(goal, workspace, profile["id"], plan)
        _TASKS[session["id"]] = asyncio.create_task(_plan_loop(session["id"]))
        # Give the loop a moment to start the first child run so callers get a
        # run_id immediately; the UI also polls the session either way.
        for _ in range(20):
            await asyncio.sleep(0.1)
            current = await db.get_orchestrator_run(session["id"])
            if current and current.get("current_run_id"):
                return current
            if current and current["status"] != "running":
                return current
        return await db.get_orchestrator_run(session["id"]) or session

    plan = {
        "profile_id": profile["id"],
        "profile_name": profile["name"],
        "task": goal,
        "workspace": workspace,
        "started_at": time.time(),
        "preflight": preflight,
        "strategy": "retry-failed-run-with-summary",
        "agent_models": use_agents,
        "coder_models": use_coders,
    }
    session = await db.create_orchestrator_run(goal, workspace, profile["id"], plan)
    snap = _snapshot_workspace(workspace, session["id"], "single", 1)
    if snap:
        plan["snapshot_dir"] = str(snap)
        await db.update_orchestrator_run(session["id"], plan=plan)
    try:
        row, _active = await start_swarm_run(
            goal, workspace, use_agents, use_coders)
    except HTTPException as exc:
        await db.update_orchestrator_run(
            session["id"], status="failed", error=f"first run could not start: {exc.detail}")
        raise
    await db.update_orchestrator_run(
        session["id"], current_run_id=row["id"], run_ids=[row["id"]], attempts=1)
    _TASKS[session["id"]] = asyncio.create_task(
        _supervise(session["id"], row["id"]))
    return await db.get_orchestrator_run(session["id"]) or session


async def task_action(session_id: str, task_id: str, action: str) -> dict:
    """Skip, retry or cancel one task inside an orchestrator session."""
    session = await db.get_orchestrator_run(session_id)
    if session is None:
        raise HTTPException(404, "Unknown orchestrator session")
    action = (action or "").strip().lower()
    if action not in ("skip", "retry", "cancel"):
        raise HTTPException(400, "action must be skip, retry or cancel")
    plan = dict(session.get("plan") or {})
    tasks = [dict(t) for t in (plan.get("tasks") or [])]
    task = next((t for t in tasks if t.get("id") == task_id), None)
    if task is None:
        raise HTTPException(404, "Unknown task")
    if action == "skip":
        if task.get("status") in ("running", "success"):
            raise HTTPException(409, "Cannot skip a running or completed task")
        task["status"] = "skipped"
        task["error"] = "skipped by user"
    elif action == "cancel":
        if task.get("status") == "running" and task.get("run_id"):
            try:
                await stop_run(task["run_id"])
            except HTTPException:
                pass
        task["status"] = "stopped"
        task["error"] = "cancelled by user"
        task["run_id"] = None
    else:  # retry
        if task.get("status") == "running":
            raise HTTPException(409, "Task is already running")
        task["status"] = "pending"
        task["error"] = ""
        task["run_id"] = None
        task["attempts"] = 0
        task["task"] = task.get("original_task") or task.get("task") or ""
    plan["tasks"] = tasks
    fields = {"plan": plan}
    if action == "retry" and session.get("status") != "running":
        plan["started_at"] = time.time()
        fields.update(status="running", error="", current_run_id=None)
        old = _TASKS.pop(session_id, None)
        if old is not None and not old.done():
            old.cancel()
        _STOPPING.discard(session_id)
        fields["plan"] = plan
    await db.update_orchestrator_run(session_id, **fields)
    if action == "retry" and session.get("status") != "running":
        _TASKS[session_id] = asyncio.create_task(_plan_loop(session_id))
        for _ in range(20):
            await asyncio.sleep(0.1)
            current = await db.get_orchestrator_run(session_id)
            if current and current.get("current_run_id"):
                return current
            if current and current["status"] != "running":
                return current
    return await db.get_orchestrator_run(session_id) or session


async def retry(session_id: str) -> dict:
    """Re-queue failed/skipped/pending tasks in an existing session."""
    session = await db.get_orchestrator_run(session_id)
    if session is None:
        raise HTTPException(404, "Unknown orchestrator session")
    if session.get("status") == "running":
        raise HTTPException(409, "Orchestrator session is already running")
    plan = dict(session.get("plan") or {})
    tasks = [dict(t) for t in (plan.get("tasks") or [])]
    retryable = [t for t in tasks
                 if t.get("status") in ("failed", "skipped", "pending", "stopped")]
    if not retryable:
        raise HTTPException(400, "No failed tasks to retry")
    for task in retryable:
        task["status"] = "pending"
        task["error"] = ""
        task["run_id"] = None
        task["attempts"] = 0
        task["task"] = task.get("original_task") or task.get("task") or ""
    plan["tasks"] = tasks
    plan["started_at"] = time.time()
    old = _TASKS.pop(session_id, None)
    if old is not None and not old.done():
        old.cancel()
    _STOPPING.discard(session_id)
    await db.update_orchestrator_run(
        session_id, status="running", error="", plan=plan,
        current_run_id=None, attempts=0)
    _TASKS[session_id] = asyncio.create_task(_plan_loop(session_id))
    for _ in range(20):
        await asyncio.sleep(0.1)
        current = await db.get_orchestrator_run(session_id)
        if current and current.get("current_run_id"):
            return current
        if current and current["status"] != "running":
            return current
    return await db.get_orchestrator_run(session_id) or session


async def resume_interrupted_sessions() -> int:
    """Auto-resume sessions interrupted by an app restart."""
    resumed = 0
    try:
        sessions = await db.list_orchestrator_runs()
    except Exception:
        return 0
    for s in sessions:
        if s.get("status") != "failed":
            continue
        if "restart" not in str(s.get("error") or "").lower():
            continue
        try:
            asyncio.create_task(retry(s["id"]))
            resumed += 1
        except Exception:
            pass
    return resumed


async def stop(session_id: str) -> dict:
    session = await db.get_orchestrator_run(session_id)
    if session is None:
        raise HTTPException(404, "Unknown orchestrator session")
    _STOPPING.add(session_id)
    plan = session.get("plan") or {}
    if plan.get("tasks"):
        await _stop_plan_runs(plan)
    run_id = session.get("current_run_id")
    if run_id:
        try:
            await stop_run(run_id)
        except HTTPException:
            pass
    await db.update_orchestrator_run(
        session_id, status="stopped", error="stopped by user")
    return await db.get_orchestrator_run(session_id) or session

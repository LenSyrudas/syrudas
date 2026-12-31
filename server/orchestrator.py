"""Top-level run orchestrator for Syrudas.

codex-agent plans and reviews inside one run; this layer owns the goal, asks a
local planner for a task plan, runs swarm tasks across workspaces, retries
failures with escalation, snapshots/rolls back the workspace, and records
lessons. Planning/memory/snapshot helpers live in orchestrator_planning.py,
orchestrator_memory.py and orchestrator_utils.py.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import time
from pathlib import Path
from typing import Optional

from fastapi import HTTPException

from . import db
from .config import DATA_DIR, DEFAULT_WORKSPACE
from .orchestrator_agents import agent_stage_overrides
from .orchestrator_memory import (
    _append_global_lesson, _generate_regression_test, _global_lessons_path,
    _global_lessons_text, _prior_sessions, _project_memory_text,
    _project_slug, _project_target, _record_retro, _same_workspace,
    _schedule_skill_evolution, memory, preview_project_workspace,
    resolve_project_workspace, resolve_workspace, save_global_lessons,
    save_memory,
)
from .orchestrator_planning import (
    _PLANNER_MODEL, _available_profile, _critique_plan, _loader_model_ids,
    _parse_plan, _profile_models, _profiles, _served_default, choose_profile,
    plan_tasks, resolve_planner_model,
)
from .orchestrator_utils import (
    _adapt_plan_after_audit, _audit_findings_from_error, _error_signature,
    _escalate_config, _extract_json, _ignore_snapshot,
    _iter_workspace_files, _restore_workspace, _run_made_changes,
    _run_tool, _run_used_mock, _snapshot_workspace, _workspace_diff,
    preflight_project,
)
from .routes.swarm import (
    SWARM_PROFILES, _active_run_in_workspace, _python_cmd, _swarm_path,
    start_swarm_run, stop_run,
)

log = logging.getLogger(__name__)
_EXCLUSIVE_MODELS = {"qwen3-coder-next"}
_TASKS: dict[str, asyncio.Task] = {}
_STOPPING: set[str] = set()

def _uses_exclusive(task: dict) -> bool:
    used = set((task.get("agent_models") or {}).values())
    used.update(task.get("coder_models") or [])
    return bool(used & _EXCLUSIVE_MODELS)


def _apply_model_overrides(planned: Optional[dict],
                           agent_models: Optional[dict] = None,
                           coder_models: Optional[list[str]] = None
                           ) -> Optional[dict]:
    """Honor explicit per-run model picks on every planned task.

    _parse_plan fills task-level agent_models/coder_models from the selected
    profile. A caller that explicitly overrides a role or the coder ensemble
    (for example pinning every role to one model) must not be silently
    reverted to the profile when a plan is used or previewed.
    """
    if not planned or not planned.get("tasks"):
        return planned
    for task in planned["tasks"]:
        if agent_models:
            merged = dict(task.get("agent_models") or {})
            merged.update(agent_models)
            task["agent_models"] = merged
        if coder_models:
            task["coder_models"] = list(coder_models)
    return planned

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
    goal = f"Fix this reported bug and keep the regression test passing: {desc}"
    profile = choose_profile(goal, profile_id)
    test_path = None
    try:
        test_path = await _generate_regression_test(
            ws, desc, resolve_planner_model(profile))
    except Exception:
        test_path = None
    session = await start(goal, workspace=ws, profile_id=profile["id"],
                          decompose=True)
    return {"ok": True, "workspace": ws, "regression_test": test_path,
            "session": session, "lesson": desc}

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
        escalations = 0
        mock_note = ""
        while True:
            mock_note = ""
            status = await _wait_for_run(session_id, run_id)
            session = await db.get_orchestrator_run(session_id)
            if session is None:
                return
            if status == "success":
                row_check = await db.get_swarm_run(run_id)
                if _run_used_mock(row_check):
                    mock_note = ("child run used offline mock LLM "
                                 "(FakeLLMClient); refusing to count as success")
                    status = "failed"
                else:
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
            summary = mock_note or (run_row or {}).get("error_summary") or ""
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
                if escalations >= 3:
                    await db.update_orchestrator_run(
                        session_id, status="blocked",
                        error=("blocked after 3 escalations with no progress: "
                               + summary[:500]))
                    _record_retro(session.get("goal", ""), "blocked",
                                  summary[:500],
                                  int(session.get("attempts") or 0))
                    return
                action = _escalate_config(plan, _profiles())
                if action:
                    escalations += 1
                    await db.update_orchestrator_run(session_id, plan=plan)
                    prefix = (
                        f"STUCK ESCALATION ({action}): the previous attempts "
                        f"failed with the same/no-progress result {stuck_count} "
                        "time(s). Change approach; do not repeat the same fix. ")
                    stuck_count = 0
                    error_history = []
                    last_sig = ""
                elif stuck_count >= 4:
                    await db.update_orchestrator_run(
                        session_id, status="blocked",
                        error=("blocked: no further escalation available: "
                               + summary[:500]))
                    _record_retro(session.get("goal", ""), "blocked",
                                  summary[:500],
                                  int(session.get("attempts") or 0))
                    return
            message = prefix + _followup_message(session["goal"], status, summary)
            launch_kwargs = {}
            overrides = agent_stage_overrides(plan.get("agents"))
            if overrides:
                launch_kwargs["stage_overrides"] = overrides
            try:
                row, _active = await start_swarm_run(
                    message, session["workspace"],
                    plan.get("agent_models") or None,
                    plan.get("coder_models") or None, **launch_kwargs)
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
                "coder_models": use_coders, "agents": [],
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
                launch_kwargs = {}
                overrides = agent_stage_overrides(task.get("agents"))
                if overrides:
                    launch_kwargs["stage_overrides"] = overrides
                try:
                    row, _active = await start_swarm_run(
                        task.get("task") or task.get("original_task") or "",
                        workspace, task.get("agent_models") or None,
                        task.get("coder_models") or None, **launch_kwargs)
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

            # Poll active child runs; retry or escalate failed tasks.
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
                if rstatus == "success" and _run_used_mock(row):
                    rstatus = "failed"
                    row = {**(row or {}),
                           "error_summary": ("child run used offline mock LLM "
                                             "(FakeLLMClient); refusing to "
                                             "count as success")}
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
                        escalations = int(task.get("escalations") or 0)
                        if escalations >= 3:
                            await _stop_plan_runs(plan)
                            reason = ("blocked after 3 escalations with no "
                                      "progress: " + summary[:500])
                            for other in tasks:
                                if other.get("status") == "running":
                                    other["status"] = "failed"
                                    other["error"] = reason[:500]
                                    other["run_id"] = None
                            await db.update_orchestrator_run(
                                session_id, plan=plan,
                                run_ids=session.get("run_ids") or [],
                                attempts=int(session.get("attempts") or 0),
                                current_run_id=None,
                                status="blocked", error=reason)
                            _record_retro(session.get("goal", ""), "blocked",
                                          summary[:500],
                                          int(session.get("attempts") or 0))
                            return
                        action = _escalate_config(task, _profiles())
                        if action:
                            task["escalations"] = escalations + 1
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
                        elif same >= 4:
                            await _stop_plan_runs(plan)
                            reason = ("blocked: no further escalation "
                                      "available: " + summary[:500])
                            for other in tasks:
                                if other.get("status") == "running":
                                    other["status"] = "failed"
                                    other["error"] = reason[:500]
                                    other["run_id"] = None
                            await db.update_orchestrator_run(
                                session_id, plan=plan,
                                run_ids=session.get("run_ids") or [],
                                attempts=int(session.get("attempts") or 0),
                                current_run_id=None,
                                status="blocked", error=reason)
                            _record_retro(session.get("goal", ""), "blocked",
                                          summary[:500],
                                          int(session.get("attempts") or 0))
                            return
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
    # An explicit profile pick means every planned task stays on that profile;
    # letting the planner assign heavy-coding/reasoning to one task forces
    # needless model swaps and loader churn. The UI can still edit a task's
    # profile before approving.
    offered = [profile] if profile_id else profiles
    workspace = await resolve_workspace(workspace)
    planned = await plan_tasks(goal, workspace, offered, profile, planner_model)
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
        _apply_model_overrides(planned, agent_models, coder_models)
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
        "planner_model": resolve_planner_model(profile, planner_model),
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
    offered = [profile] if profile_id else profiles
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
        planner_model_used = resolve_planner_model(profile, planner_model)
        if plan_override:
            planned = _parse_plan(json.dumps(plan_override), workspace,
                                  profiles, profile, goal=goal)
            if planned is not None:
                planned["summary"] = str(plan_override.get("summary")
                                         or planned.get("summary") or "")
        elif not plan_override:
            planned = await plan_tasks(goal, workspace, offered, profile,
                                       planner_model)
        if planned is None:
            profile = await _available_profile(profile, profiles)
            if not agent_models:
                use_agents = profile.get("agent_models") or {}
            if not coder_models:
                use_coders = profile.get("coder_models") or []
        else:
            _apply_model_overrides(planned, agent_models, coder_models)
        plan = {
            "profile_id": profile["id"],
            "profile_name": profile["name"],
            "task": goal,
            "workspace": workspace,
            "started_at": time.time(),
            "preflight": preflight,
            "strategy": "approved-plan" if plan_override else "llm-decompose",
            "planner_model": planner_model_used,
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
        "agents": [],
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

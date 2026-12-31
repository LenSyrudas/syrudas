"""Goal decomposition, profile selection, plan parsing and the plan critic."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from typing import Optional

import httpx
from fastapi import HTTPException

from .orchestrator_agents import normalize_agents
from .orchestrator_memory import (_global_lessons_text, _prior_sessions,
                                  _project_memory_text)
from .orchestrator_skills import apply_skills
from .orchestrator_utils import _extract_json
from .routes.swarm import SWARM_PROFILES

log = logging.getLogger(__name__)
MAX_PLAN_TASKS = 6
_PLANNER_MODEL = "codestral"


async def _loader_ids(port: int) -> set[str]:
    from . import orchestrator
    return await orchestrator._loader_model_ids(port)

def _profiles() -> list[dict]:
    return list(SWARM_PROFILES)

def resolve_planner_model(profile: Optional[dict] = None,
                          explicit: Optional[str] = None) -> str:
    """Model the orchestrator uses for planning/critique/regression tests.

    Explicit pick or SYRUDAS_ORCHESTRATOR_MODEL wins; otherwise use the chosen
    profile's planner model so planning does not cold-start a different model
    on the same GPU as the swarm's agents (e.g. Everyday -> qwen3.8, Forge ->
    codestral, Heavy -> qwen3-coder-next, Reasoning -> gpt-oss-20b).
    """
    if explicit:
        return explicit
    env = os.environ.get("SYRUDAS_ORCHESTRATOR_MODEL")
    if env:
        return env
    models = (profile or {}).get("agent_models") or {}
    return str(models.get("planner") or _PLANNER_MODEL)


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
        model_ids = await _loader_ids(_loader_port(_loader_dir()))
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
    model = resolve_planner_model(default_profile, model)
    try:
        from .model_loader import _loader_dir, _loader_port
        port = _loader_port(_loader_dir())
    except Exception:
        return None
    # Never route a planned task to a profile whose model the loader cannot
    # serve (e.g. qwen3.8 is disabled in the live config, so Everyday would 503).
    model_ids = await _loader_ids(port)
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
        '"task": "complete self-contained brief", "depends_on": [], '
        '"agents": ["planner", "coder", "reviewer", "tester", "auditor"]}]}\n'
        "Rules: 1-4 tasks; each task is a standalone run, not a note; use the "
        "given workspace unless the goal explicitly names another existing "
        "directory; independent tasks in different workspaces may run in "
        "parallel; tasks in the same workspace run sequentially; depends_on "
        "may only name earlier task ids; prefer one task if unsure. "
        "Keep plans proportionate: a small goal is one task, not a chain of "
        "design/implement/verify/docs/test tasks. Use the default profile for "
        "every task unless a task genuinely needs a different one; do not "
        "switch profiles within one plan for a small goal. "
        "Every task brief must be self-contained: include the original goal "
        "and the concrete requirements and acceptance criteria for that task. "
        "Never write 'implement the spec' or 'follow the plan' without either "
        "restating the needed details in the brief or naming an exact spec "
        "file that an earlier task writes in the workspace (docs/spec.md). "
        "If a task produces a design or spec, require the agents to write it "
        "to docs/spec.md in the workspace (Problem, User Stories, Acceptance "
        "criteria, Interfaces, Testing decisions, Out of Scope) and tell "
        "dependent tasks to read that file. "
        "If project_memory, prior_sessions or global_lessons are provided, "
        "build on them: do not redo work already completed, respect recorded "
        "decisions and gotchas, and avoid repeating approaches that failed "
        "before.\n"
        "You command the codex-agent swarm's specialist agents (planner, "
        "coder, reviewer, tester, debugger, explorer, polisher, docs, "
        "archivist, release, auditor, compiler, asset). Each task is executed "
        "by those agents. In every task brief, name the agents that must act "
        "and what each must do (e.g. 'explorer: map X; coder: implement Y "
        "with TDD; tester: cover Z; reviewer: check W'); use depends_on to "
        "sequence phases such as research -> spec -> implement -> review -> "
        "audit when needed.\n"
        "Optional: agents lists the agents this task needs from: planner, "
        "coder, reviewer, tester, debugger, archivist, auditor, explorer, "
        "polisher, compiler, asset, docs, release. Always-on agents (planner, "
        "coder, reviewer, tester, debugger, archivist, auditor) cannot be "
        "disabled; omit optional agents (explorer, polisher, compiler, asset, "
        "docs, release) when the task does not need them (e.g. research, "
        "spec or small refactor tasks). Omit agents entirely when unsure "
        "(full pipeline).\n"
        f"Available profiles:\n{profile_lines}"
    )
    system = apply_skills(system, "planner")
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
    planned = _parse_plan(content, base_workspace, profiles, default_profile,
                          goal=goal)
    if planned is not None:
        try:
            revised = await _critique_plan(
                goal, base_workspace, profiles, default_profile, planned, model)
            if revised is not None:
                planned = revised
        except Exception:
            pass
    return _collapse_small_plan(goal, planned, default_profile)


_PROCESS_TASK_RE = re.compile(
    r"^\s*(?:investigate|identify|analy[sz]e|diagnose|ensure|avoid|"
    r"clean\s*up|prefer|write|add|improve|confirm|inspect|review|refactor|"
    r"run\s+(?:the\s+)?(?:(?:failing|game|full|headless)\s+)*"
    r"(?:tests?|rebuild|build|game|app|application|verification|checks?|"
    r"pipeline|scripts?|entrypoints?)|"
    r"fix\s+(?:the\s+)?(?:root\s+causes?|"
    r"(?:(?:any|real|reported|remaining)\s+)*failures?)|"
    r"(?:verify|check|validate|test|use)\s+(?:the\s+)?(?:acceptance|"
    r"rebuild|results?|fixes?|each|every|all)|"
    r"create\s+(?:a\s+)?follow[- ]?up\s+task|"
    r"report\s+(?:the\s+)?results?|summari[sz]e)\b", re.IGNORECASE)
_PROCESS_TITLE_RE = re.compile(
    r"^\s*(?:investigate|identify|analy[sz]e|diagnose|run|fix|verify|check|"
    r"validate|ensure|avoid|clean\s*up|use|prefer|write|add|improve|test|"
    r"confirm|inspect|review|refactor|report|summari[sz]e|"
    r"create\s+(?:a\s+)?follow)",
    re.IGNORECASE)


def _is_process_task(task: dict) -> bool:
    """A process/meta step (investigate, run tests, verify, report), not a
    distinct implementation deliverable. The engine already runs its own
    plan -> implement -> review -> fix -> audit loop inside one child run."""
    title = str(task.get("title") or "")
    if title and _PROCESS_TITLE_RE.search(title):
        return True
    text = " ".join(str(task.get(k) or "") for k in ("title", "task"))
    return bool(_PROCESS_TASK_RE.search(text))


def _collapse_small_plan(goal: str, planned: Optional[dict],
                         profile: dict) -> Optional[dict]:
    """Keep a single-workspace goal as ONE self-contained task.

    Small goals were being split into spec/implement/verify/TDD/cleanup
    chains; the spec task then ran the full implementation pipeline and the
    child planner invented a partial API that failed held-out tests. Long
    single-workspace goals are also collapsed when every planned task is a
    process/meta step (investigate -> run test -> analyze -> fix -> verify):
    the engine already runs that loop inside one child run, so five
    sequential tasks would just re-run the full tool stage five times.
    """
    if not planned or not planned.get("tasks"):
        return planned
    tasks = planned["tasks"]
    words = len(str(goal or "").split())
    workspaces = {
        os.path.normcase(os.path.abspath(str(t.get("workspace") or "")))
        for t in tasks
    }
    process_chain = all(_is_process_task(t) for t in tasks)
    if (len(tasks) <= 1 or len(workspaces) != 1
            or (words > 30 and not process_chain)):
        return planned
    goal_text = " ".join(str(goal or "").split())
    brief = (
        f"Original goal: {goal_text}\n\n"
        "Complete the original goal in this workspace autonomously: run the "
        "real build/verification loop, fix only real failures in the source "
        "files, and do not weaken tests, contract checks or existing "
        "logging.\n\n"
        "Acceptance criteria: the workspace must satisfy the original goal "
        "above, with working behaviour verified by tests."
    )
    ws = tasks[0].get("workspace") or ""
    return {
        "summary": planned.get("summary") or goal_text[:120],
        "tasks": [{
            "id": "t1",
            "title": goal_text[:80] or "Task 1",
            "workspace": ws,
            "profile_id": profile.get("id") or tasks[0].get("profile_id") or "forge",
            "task": brief,
            "original_task": brief,
            "depends_on": [],
            "status": "pending",
            "run_id": None,
            "attempts": 0,
            "error": "",
            "agent_models": dict(profile.get("agent_models") or {}),
            "coder_models": list(profile.get("coder_models") or []),
            "agents": [],
        }],
    }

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
        '"task": "complete self-contained brief", "depends_on": [], '
        '"agents": ["planner", "coder", "reviewer", "tester", "auditor"]}]}\n'
        "Fix gaps, add missing tasks (max 6), remove duplicates, correct "
        "dependencies. If the plan already fully covers the goal, return it "
        "unchanged. Use the existing absolute workspace unless the goal names "
        "another existing directory; only use valid profile ids. If "
        "project_memory, prior_sessions or global_lessons are provided, respect "
        "them and avoid repeating failed approaches.\n"
        "Check that every task brief names the swarm agents that must act "
        "(explorer, coder, tester, reviewer, auditor, ...) and what each must "
        "do, and that dependencies sequence the work sensibly. Check that "
        "agents lists only valid agent names and omits optional agents "
        "(explorer, polisher, compiler, asset, docs, release) only when the "
        "task genuinely does not need them; always-on agents (planner, coder, "
        "reviewer, tester, debugger, archivist, auditor) are never disabled.\n"
        "Reject any task brief that refers to 'the spec' or 'the plan' "
        "without restating the requirements or naming an exact spec file "
        "(docs/spec.md) an earlier task writes; every brief must restate the "
        "original goal and concrete acceptance criteria. Keep plans "
        "proportionate: collapse over-decomposed chains for small goals into "
        "one self-contained task. Keep all tasks on the default profile "
        "unless one genuinely needs a different model; avoid profile/model "
        "switching inside one plan.\n"
        f"Available profiles:\n{profile_lines}"
    )
    system = apply_skills(system, "critic")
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
    return _parse_plan(content, base_workspace, profiles, default_profile,
                       goal=goal)

def _parse_plan(content: str, base_workspace: str, profiles: list[dict],
                default_profile: dict, goal: str = "") -> Optional[dict]:
    """Validate a planner reply into task dicts.

    Unknown profiles and non-existent workspaces fall back to the defaults;
    dependencies may only point at earlier tasks so the plan is acyclic.
    Every task brief is prefixed with the original goal so a child run never
    loses it when a plan splits the work across tasks.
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
        goal_text = " ".join(str(goal or "").split())
        if goal_text and goal_text.lower() not in " ".join(task_text.split()).lower():
            task_text = (f"Original goal: {goal_text}\n\n"
                         f"Your part of the goal: {task_text}")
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
            "agents": normalize_agents(raw.get("agents")),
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
    # Deterministic handoff guards: a spec task that feeds other tasks must
    # write docs/spec.md, dependent spec readers must read it, and every brief
    # carries an explicit acceptance-criteria line.
    dependents: dict[str, list[str]] = {t["id"]: [] for t in tasks}
    for task in tasks:
        for dep in task["depends_on"]:
            dependents.setdefault(dep, []).append(task["id"])
    for task in tasks:
        brief = task["task"]
        title = str(task.get("title", ""))
        low = f"{title} {brief}".lower()
        mentions_spec = bool(re.search(r"\b(spec|specification)\b", low))
        # A producer *creates* a spec (title says spec/design, or the brief
        # says create/write/draft/define/design ... spec). An implementer that
        # merely says "based on the spec" is a consumer, not a producer.
        is_spec_producer = bool(
            re.search(r"\b(spec|specification|design)\b", title.lower())
            or re.search(
                r"\b(create|write|draft|define|design)\b[^.\n]{0,60}"
                r"\b(spec|specification)\b", low))
        if (is_spec_producer and dependents.get(task["id"])
                and "docs/spec.md" not in brief):
            brief += ("\n\nWrite the specification to docs/spec.md in the "
                      "workspace (Problem, User Stories, Acceptance criteria, "
                      "Interfaces, Testing decisions, Out of Scope) so later "
                      "tasks can read it.")
        if (mentions_spec and not is_spec_producer and task["depends_on"]
                and "docs/spec.md" not in brief):
            brief += ("\n\nRead docs/spec.md in the workspace before "
                      "implementing; do not guess requirements.")
        if "acceptance criteria:" not in brief.lower():
            brief += ("\n\nAcceptance criteria: the workspace must satisfy "
                      "the original goal above, with working behaviour "
                      "verified by tests.")
        task["task"] = brief
        task["original_task"] = brief
    return {"summary": str(data.get("summary") or "").strip()[:400],
            "tasks": tasks}

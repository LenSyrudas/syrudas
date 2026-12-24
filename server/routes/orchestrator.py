"""API for the top-level run orchestrator."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import db, orchestrator

router = APIRouter(prefix="/orchestrator", tags=["orchestrator"])


class OrchestratorStart(BaseModel):
    goal: str
    project: Optional[str] = None
    workspace: Optional[str] = None
    profile_id: Optional[str] = None
    max_runs: int = 2
    agent_models: Optional[dict[str, str]] = None
    coder_models: Optional[list[str]] = None
    decompose: bool = False
    planner_model: Optional[str] = None
    plan: Optional[dict] = None
    max_total_runs: int = 6
    max_seconds: int = 3600


class OrchestratorLaunch(BaseModel):
    goal: str
    project: Optional[str] = None
    workspace: Optional[str] = None
    profile_id: Optional[str] = None
    max_runs: int = 2
    agent_models: Optional[dict[str, str]] = None
    coder_models: Optional[list[str]] = None
    planner_model: Optional[str] = None
    max_total_runs: int = 6
    max_seconds: int = 3600


class OrchestratorPlan(BaseModel):
    goal: str
    project: Optional[str] = None
    workspace: Optional[str] = None
    profile_id: Optional[str] = None
    max_runs: int = 2
    agent_models: Optional[dict[str, str]] = None
    coder_models: Optional[list[str]] = None
    planner_model: Optional[str] = None


@router.get("/resolve")
async def resolve(project: Optional[str] = None, workspace: Optional[str] = None):
    """Preview the folder a project name/path resolves to without creating it."""
    return orchestrator.preview_project_workspace(project, workspace)


@router.get("/memory")
async def project_memory(project: Optional[str] = None,
                         workspace: Optional[str] = None):
    """Return the project's remembered notes and prior sessions."""
    return await orchestrator.memory(project, workspace)


@router.post("/plan")
async def plan(req: OrchestratorPlan):
    """Dry-run: return the task plan without starting a run."""
    workspace = req.workspace
    if req.project and not workspace:
        workspace = orchestrator.resolve_project_workspace(req.project)
    return await orchestrator.preview(
        req.goal, workspace, req.profile_id, req.max_runs,
        req.agent_models, req.coder_models, req.planner_model)


@router.post("/launch")
async def launch(req: OrchestratorLaunch):
    """Project + goal -> plan and start the swarm in one call."""
    return await orchestrator.launch(
        req.goal, req.project, req.workspace, req.profile_id, req.max_runs,
        req.agent_models, req.coder_models, req.planner_model,
        req.max_total_runs, req.max_seconds)


@router.post("/start")
async def start(req: OrchestratorStart):
    workspace = req.workspace
    if req.project and not workspace:
        workspace = orchestrator.resolve_project_workspace(req.project)
    session = await orchestrator.start(
        req.goal, workspace, req.profile_id, req.max_runs,
        req.agent_models, req.coder_models, req.decompose, req.planner_model,
        req.plan, req.max_total_runs, req.max_seconds)
    return session


@router.get("/runs")
async def list_runs():
    return await db.list_orchestrator_runs()


@router.get("/runs/{session_id}")
async def get_run(session_id: str):
    session = await db.get_orchestrator_run(session_id)
    if not session:
        raise HTTPException(404, "Unknown orchestrator session")
    return session


@router.post("/runs/{session_id}/stop")
async def stop_run(session_id: str):
    session = await orchestrator.stop(session_id)
    return {"ok": True, "session": session}


@router.post("/runs/{session_id}/retry")
async def retry_run(session_id: str):
    session = await orchestrator.retry(session_id)
    return session


@router.delete("/runs/{session_id}")
async def delete_run(session_id: str):
    session = await db.get_orchestrator_run(session_id)
    if not session:
        raise HTTPException(404, "Unknown orchestrator session")
    if session.get("status") == "running":
        await orchestrator.stop(session_id)
    deleted = await db.delete_orchestrator_run(session_id)
    if not deleted:
        raise HTTPException(404, "Unknown orchestrator session")
    return {"ok": True}

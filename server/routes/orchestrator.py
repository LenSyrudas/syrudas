"""API for the top-level run orchestrator."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import db, orchestrator

router = APIRouter(prefix="/orchestrator", tags=["orchestrator"])


class OrchestratorStart(BaseModel):
    goal: str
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


class OrchestratorPlan(BaseModel):
    goal: str
    workspace: Optional[str] = None
    profile_id: Optional[str] = None
    max_runs: int = 2
    agent_models: Optional[dict[str, str]] = None
    coder_models: Optional[list[str]] = None
    planner_model: Optional[str] = None


@router.post("/plan")
async def plan(req: OrchestratorPlan):
    """Dry-run: return the task plan without starting a run."""
    return await orchestrator.preview(
        req.goal, req.workspace, req.profile_id, req.max_runs,
        req.agent_models, req.coder_models, req.planner_model)


@router.post("/start")
async def start(req: OrchestratorStart):
    session = await orchestrator.start(
        req.goal, req.workspace, req.profile_id, req.max_runs,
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

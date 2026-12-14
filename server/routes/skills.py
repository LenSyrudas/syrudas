"""User-controlled lifecycle for versioned procedural skills."""
from fastapi import APIRouter, HTTPException

from .. import db, skills

router = APIRouter(tags=["skills"])


def _not_found_if_missing(skill):
    if not skill:
        raise HTTPException(404, "Skill not found")
    return skill


@router.get("/skills")
async def list_skills():
    return await db.list_skills()


@router.get("/skills/{skill_id}/versions")
async def skill_versions(skill_id: str):
    _not_found_if_missing(await db.get_skill(skill_id))
    return await db.list_skill_versions(skill_id)


@router.get("/skills/{skill_id}/outcomes")
async def skill_outcomes(skill_id: str):
    _not_found_if_missing(await db.get_skill(skill_id))
    return await db.list_skill_outcomes(skill_id)


@router.post("/skills/consolidate")
async def consolidate_skills():
    return await skills.consolidate_skills()


@router.post("/skills/{skill_id}/test")
async def test_skill(skill_id: str):
    _not_found_if_missing(await db.get_skill(skill_id))
    # Validation checks real registered tool availability but executes none.
    from ..agent import collect_tools
    tools = await collect_tools()
    return await skills.test_skill(skill_id, {tool.name for tool in tools})


@router.post("/skills/{skill_id}/activate")
async def activate_skill(skill_id: str):
    try:
        return _not_found_if_missing(await skills.activate_skill(skill_id))
    except ValueError as exc:
        status = 404 if "not found" in str(exc) else 409
        raise HTTPException(status, str(exc))


@router.post("/skills/{skill_id}/disable")
async def disable_skill(skill_id: str):
    try:
        return _not_found_if_missing(await skills.disable_skill(skill_id))
    except ValueError as exc:
        raise HTTPException(404, str(exc))


@router.post("/skills/{skill_id}/rollback/{version}")
async def rollback_skill(skill_id: str, version: int):
    try:
        return await skills.rollback_skill(skill_id, version)
    except ValueError as exc:
        status = 404 if "not found" in str(exc) else 400
        raise HTTPException(status, str(exc))


@router.delete("/skills/{skill_id}")
async def delete_skill(skill_id: str):
    if not await db.delete_skill(skill_id):
        raise HTTPException(404, "Skill not found")
    return {"ok": True}


@router.delete("/skills")
async def clear_skills():
    return {"deleted": await db.clear_skills()}

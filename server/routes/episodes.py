"""Review, search, and deletion surface for distilled agent experiences."""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import db, episodes

router = APIRouter(tags=["episodes"])


class EpisodeSearchIn(BaseModel):
    query: str
    scope: str | None = None
    limit: int = 5


@router.get("/episodes")
async def list_episodes(limit: int = 100):
    return await db.list_episodes(limit=limit)


@router.get("/episodes/{episode_id}")
async def get_episode(episode_id: str):
    episode = await db.get_episode(episode_id)
    if not episode:
        raise HTTPException(404, "Episode not found")
    return episode


@router.post("/episodes/search")
async def search_episodes(body: EpisodeSearchIn):
    query = " ".join(body.query.split())
    if not query:
        raise HTTPException(400, "Query is required")
    try:
        return {"results": await episodes.recall_episodes(
            query, scope=body.scope, limit=body.limit)}
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.delete("/episodes/{episode_id}")
async def delete_episode(episode_id: str):
    if not await db.delete_episode(episode_id):
        raise HTTPException(404, "Episode not found")
    return {"ok": True}


@router.delete("/episodes")
async def clear_episodes():
    return {"deleted": await db.clear_episodes()}

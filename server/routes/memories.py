"""Agent memory management: Settings UI, correction, and deletion surface."""
import json
from typing import Optional

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel

from .. import consolidation, db, memory
from ..memory import MAX_MEMORIES

router = APIRouter(tags=["memories"])


class MemoryIn(BaseModel):
    content: str
    kind: Optional[str] = None
    scope: Optional[str] = None
    importance: Optional[float] = None


class MemoryUpdateIn(BaseModel):
    content: str
    kind: Optional[str] = None
    scope: Optional[str] = None
    importance: Optional[float] = None


class ConsolidateIn(BaseModel):
    scope: Optional[str] = None
    min_conversations: int = 2
    dry_run: bool = False


class MemoryImportItem(BaseModel):
    content: str
    kind: Optional[str] = None
    scope: Optional[str] = None
    confidence: Optional[float] = None
    importance: Optional[float] = None
    status: Optional[str] = None


class MemoryImportIn(BaseModel):
    memories: list[MemoryImportItem]


@router.get("/memories")
async def list_memories():
    # Include superseded rows so the user can audit exactly what changed.
    return await db.list_memories()


@router.post("/memories")
async def add_memory(body: MemoryIn):
    try:
        return await memory.save_memory(
            body.content, cap=MAX_MEMORIES, source_type="user", kind=body.kind,
            scope=body.scope, importance=body.importance)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/memories/consolidate")
async def consolidate_memories(body: Optional[ConsolidateIn] = None):
    """Promote repeated success and failure episodes into durable lessons."""
    body = body or ConsolidateIn()
    try:
        return await consolidation.consolidate_episodes(
            scope=body.scope, min_conversations=body.min_conversations,
            dry_run=body.dry_run)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/memories/export")
async def export_memories():
    """Download every memory row, including superseded history, as JSON."""
    payload = {
        "format": "syrudas-memories",
        "version": 1,
        "exported_at": db.now(),
        "memories": await db.list_memories(),
    }
    return Response(
        content=json.dumps(payload, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition":
                 f'attachment; filename="syrudas-memories-{db.now()[:10]}.json"'})


@router.post("/memories/import")
async def import_memories(body: MemoryImportIn):
    """Import active memories, preserving kind/scope/confidence/importance.

    Superseded rows are skipped: they are audit history, not current facts.
    Exact duplicates in the same scope are skipped, so importing twice is safe.
    """
    if len(body.memories) > MAX_MEMORIES:
        raise HTTPException(400, f"too many memories (max {MAX_MEMORIES})")
    active = await db.list_memories(active_only=True)
    known = {(item["scope"], item["content"]) for item in active}
    imported = skipped = 0
    invalid: list[dict] = []
    for index, item in enumerate(body.memories):
        if item.status and item.status != "active":
            skipped += 1
            continue
        content = " ".join(str(item.content or "").split())
        if not content:
            invalid.append({"index": index, "error": "empty content"})
            continue
        if len(content) > memory.MAX_MEMORY_CHARS:
            invalid.append({
                "index": index,
                "error": f"content too long (max {memory.MAX_MEMORY_CHARS})",
            })
            continue
        scope = " ".join(str(item.scope or "global").split()) or "global"
        if (scope, content) in known:
            skipped += 1
            continue
        try:
            await memory.save_memory(
                content, cap=MAX_MEMORIES, source_type="import",
                kind=item.kind, scope=scope, confidence=item.confidence,
                importance=item.importance)
        except ValueError as exc:
            invalid.append({"index": index, "error": str(exc)})
            continue
        known.add((scope, content))
        imported += 1
    return {"imported": imported, "skipped": skipped, "invalid": invalid}


@router.patch("/memories/{mem_id}")
async def update_memory(mem_id: str, body: MemoryUpdateIn):
    try:
        return await memory.correct_memory(
            mem_id, body.content, source_type="user", kind=body.kind,
            scope=body.scope, importance=body.importance)
    except ValueError as exc:
        status = 404 if "no active memory" in str(exc) else 400
        raise HTTPException(status, str(exc))


@router.delete("/memories/{mem_id}")
async def delete_memory(mem_id: str):
    if not await db.delete_memory(mem_id):
        raise HTTPException(404, "Memory not found")
    return {"ok": True}


@router.delete("/memories")
async def clear_memories():
    return {"deleted": await db.clear_memories()}

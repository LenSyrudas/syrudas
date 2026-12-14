"""Agent memory tools and request-local recall prompt construction.

Memories live in the local SQLite DB. Relevant facts are retrieved semantically
and/or lexically into the agent system prompt, and every memory remains visible
and deletable under Settings -> Agent memory. Plain chat never sees memories.
"""
from __future__ import annotations

from typing import Any, Optional

from .. import db
from .. import memory as memory_service
from . import Tool

MAX_MEMORY_CHARS = memory_service.MAX_MEMORY_CHARS
MAX_MEMORIES = memory_service.MAX_MEMORIES
PROMPT_BUDGET_CHARS = 4000


def _clean(text: str) -> str:
    return " ".join(text.split())


def _format(mems: list[dict]) -> str:
    lines = []
    for mem in mems:
        label = f"- [{mem['id']}]"
        if mem.get("scope", "global") != "global":
            label += f" ({mem['scope']}; {mem.get('kind', 'fact')})"
        lines.append(f"{label} {mem['content']}")
    return "\n".join(lines)


class MemorySaveTool(Tool):
    name = "memory_save"
    description = (
        "Remember a short durable fact across conversations (user preferences, "
        "project context, decisions, validated lessons). One distilled sentence "
        "per memory. Never save secrets, credentials, or transient details."
    )
    parameters = {
        "type": "object",
        "properties": {
            "content": {"type": "string", "description": "The fact to remember, one sentence"},
            "kind": {
                "type": "string", "enum": sorted(memory_service.MEMORY_KINDS),
                "description": "Memory category; defaults to fact",
            },
            "scope": {
                "type": "string",
                "description": "global, or a short project/context name; defaults to global",
            },
            "importance": {
                "type": "number", "minimum": 0, "maximum": 1,
                "description": "Optional lasting importance from 0 to 1",
            },
        },
        "required": ["content"],
    }

    async def run(self, args: dict[str, Any]) -> str:
        try:
            mem = await memory_service.save_memory(
                args.get("content"), cap=MAX_MEMORIES, source_type="agent",
                kind=args.get("kind"), scope=args.get("scope"),
                importance=args.get("importance"))
        except ValueError as exc:
            return f"Error: {exc}"
        return f"Saved memory [{mem['id']}]"


class MemoryUpdateTool(Tool):
    name = "memory_update"
    description = (
        "Correct an active memory by id. The corrected version becomes active "
        "and the old version is retained as superseded history, never recalled "
        "as current fact. Use this instead of saving contradictory memories."
    )
    parameters = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "The active memory id shown in brackets"},
            "content": {"type": "string", "description": "The corrected one-sentence memory"},
            "kind": {"type": "string", "enum": sorted(memory_service.MEMORY_KINDS)},
            "scope": {"type": "string", "description": "Optional corrected scope"},
            "importance": {"type": "number", "minimum": 0, "maximum": 1},
        },
        "required": ["id", "content"],
    }

    async def run(self, args: dict[str, Any]) -> str:
        mem_id = str(args.get("id", "")).strip().strip("[]")
        if not mem_id:
            return "Error: empty id"
        try:
            mem = await memory_service.correct_memory(
                mem_id, args.get("content"), source_type="agent",
                kind=args.get("kind"), scope=args.get("scope"),
                importance=args.get("importance"))
        except ValueError as exc:
            return f"Error: {exc}"
        return f"Corrected memory [{mem_id}] with new active memory [{mem['id']}]"


class MemoryDeleteTool(Tool):
    name = "memory_delete"
    description = "Forget a saved memory by its id (shown in brackets in the memory list)."
    parameters = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "The memory id to delete"},
        },
        "required": ["id"],
    }

    async def run(self, args: dict[str, Any]) -> str:
        mem_id = str(args.get("id", "")).strip().strip("[]")
        if not mem_id:
            return "Error: empty id"
        if await db.delete_memory(mem_id):
            return f"Deleted memory [{mem_id}]"
        return f"Error: no memory with id [{mem_id}]"


class MemorySearchTool(Tool):
    name = "memory_search"
    description = (
        "Recall active memories relevant to a query using semantic similarity "
        "when an embedding model is configured, plus keyword/token matching. "
        "Optionally restrict results to global memories or one named scope."
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "What you need to remember"},
            "scope": {
                "type": "string",
                "description": "Optional named scope; global memories are included",
            },
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        },
        "required": ["query"],
    }

    async def run(self, args: dict[str, Any]) -> str:
        query = _clean(str(args.get("query", "")))
        if not query:
            return "Error: empty query"
        scope_arg: Optional[str] = args.get("scope")
        scope = _clean(str(scope_arg)) if scope_arg else None
        try:
            limit = int(args.get("limit", 20))
        except (TypeError, ValueError):
            return "Error: limit must be an integer"
        try:
            mems = await memory_service.recall_memories(
                query, scope=scope, limit=limit)
        except ValueError as exc:
            return f"Error: {exc}"
        if not mems:
            return f"No memories matching {query!r}"
        return _format(mems)


async def memory_prompt_block(query: str = "", scope: Optional[str] = None) -> str:
    """Build a bounded, request-local block of memories relevant to this turn."""
    all_mems = await db.list_memories(active_only=True, scope=scope)
    if not all_mems:
        return ""
    mems = await memory_service.recall_memories(
        query, scope=scope, limit=50) if _clean(query) else all_mems
    if not mems:
        return (
            "Saved memories from earlier conversations are available, but none "
            "matched this request. Use memory_search with a more specific query "
            "when earlier facts, decisions, or lessons would help."
        )
    shown: list[dict] = []
    used = 0
    for mem in mems:
        line_len = len(mem["id"]) + len(mem["content"]) + 6
        if mem.get("scope", "global") != "global":
            line_len += len(mem["scope"]) + len(mem.get("kind", "fact")) + 5
        if shown and used + line_len > PROMPT_BUDGET_CHARS:
            break
        shown.append(mem)
        used += line_len
    block = (
        "Saved memories relevant to earlier conversations and this request "
        "(the user can review and delete these under Settings > Agent memory):\n"
        + _format(shown)
    )
    hidden = len(all_mems) - len(shown)
    if hidden > 0:
        block += f"\n({hidden} additional active memories not shown - memory_search finds them)"
    return block

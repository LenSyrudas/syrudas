"""Consolidate repeated episodic experience into durable lesson memories.

Two deterministic patterns are promoted:

- success: the same successful tool sequence repeated in independent
  conversations with shared goal terms -> "this sequence worked".
- failure: the same tool failing in independent conversations with shared
  goal terms -> "inspect the error before retrying".

Episodes are detailed but capped and only recalled as experience. Lessons
survive episode pruning, appear in the normal memory block, and can be
corrected or deleted like any other memory.

No model call and no invented causes. A user correction wins: the lookup
matches content across all statuses, so a superseded lesson is not recreated.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from . import db, memory
from .skills import successful_signature

log = logging.getLogger(__name__)

MIN_CONVERSATIONS = 2
MAX_GROUPS = 50
MAX_SOURCE_IDS = 8
MAX_LESSON_CHARS = memory.MAX_MEMORY_CHARS


def _ordered(episodes: list[dict]) -> list[dict]:
    return sorted(
        episodes,
        key=lambda episode: (episode.get("created_at") or "",
                             episode.get("id") or ""))


def _shared_label(episodes: list[dict]) -> str:
    """Stable label from the first independent pair that shares goal terms."""
    ordered = _ordered(episodes)
    token_sets = [memory.significant_tokens(episode.get("goal", ""))
                  for episode in ordered]
    for left in range(len(ordered)):
        if not token_sets[left]:
            continue
        for right in range(left + 1, len(ordered)):
            if ordered[left]["conversation_id"] == ordered[right]["conversation_id"]:
                continue
            shared = token_sets[left] & token_sets[right]
            if shared:
                return " ".join(sorted(shared, key=lambda term: (-len(term), term))[:3])
    return ""


def _clip(content: str) -> str:
    if len(content) <= MAX_LESSON_CHARS:
        return content
    return content[:MAX_LESSON_CHARS - 1].rstrip() + "…"


def _success_lesson(scope: str, signature: str, label: str) -> str:
    tools = " -> ".join(signature.split("->"))
    where = "goals" if scope == "global" else f"{scope} goals"
    return _clip(
        f"Successful sequence for {where} involving {label}: {tools}. "
        "Confirmed in separate conversations; treat it as relevant experience, "
        "not a guarantee that the same side effects fit a new task.")


def _failure_lesson(scope: str, tool: str, label: str) -> str:
    where = "goals" if scope == "global" else f"{scope} goals"
    return _clip(
        f"Tool {tool} failed repeatedly for {where} involving {label}; "
        "inspect the recorded error before retrying and prefer a verified "
        "alternative.")


def _success_groups(episodes: list[dict]) -> dict[tuple[str, str], list[dict]]:
    groups: dict[tuple[str, str], list[dict]] = {}
    for episode in episodes:
        signature = successful_signature(episode)
        if signature is not None:
            groups.setdefault(
                (episode.get("scope") or "global", signature), []).append(episode)
    return groups


def _failure_groups(episodes: list[dict]) -> dict[tuple[str, str], list[dict]]:
    groups: dict[tuple[str, str], list[dict]] = {}
    for episode in episodes:
        if episode.get("outcome") != "partial":
            continue
        failed = {str(action.get("name", "")).strip()
                  for action in episode.get("actions") or []
                  if not action.get("ok")}
        for tool in failed:
            if tool:
                groups.setdefault(
                    (episode.get("scope") or "global", tool), []).append(episode)
    return groups


async def consolidate_episodes(*, scope: Optional[str] = None,
                               min_conversations: int = MIN_CONVERSATIONS,
                               dry_run: bool = False) -> dict:
    """Promote repeated success and failure patterns into durable memories.

    scope=None consolidates every scope separately; a named scope only reads
    episodes from that exact scope. min_conversations is floored at 2 because
    two runs in one conversation are not independent evidence.
    """
    try:
        minimum = max(MIN_CONVERSATIONS, min(int(min_conversations), 10))
    except (TypeError, ValueError) as exc:
        raise ValueError("min_conversations must be an integer") from exc

    episodes = await db.list_episodes()
    if scope is not None:
        episodes = [episode for episode in episodes
                    if episode.get("scope") == scope]

    candidates: list[dict[str, Any]] = []
    for (group_scope, signature), items in _success_groups(episodes).items():
        candidates.append({
            "kind": "success", "scope": group_scope, "key": signature,
            "items": items,
        })
    for (group_scope, tool), items in _failure_groups(episodes).items():
        candidates.append({
            "kind": "failure", "scope": group_scope, "key": tool,
            "items": items,
        })
    candidates.sort(key=lambda item: (item["kind"], item["scope"], item["key"]))

    known = {(item["scope"], item["content"]): item
             for item in await db.list_memories()}
    lessons: list[dict] = []
    created = existing = skipped = 0
    created_success = created_failure = 0
    existing_success = existing_failure = 0

    for candidate in candidates:
        if created + existing >= MAX_GROUPS:
            break
        items = candidate["items"]
        conversations = {item["conversation_id"] for item in items}
        if len(conversations) < minimum:
            skipped += 1
            continue
        label = _shared_label(items)
        if not label:
            skipped += 1
            continue
        if candidate["kind"] == "success":
            content = _success_lesson(candidate["scope"], candidate["key"], label)
            confidence = min(0.9, 0.55 + 0.1 * (len(conversations) - 1))
            importance = 0.6
        else:
            content = _failure_lesson(candidate["scope"], candidate["key"], label)
            confidence = min(0.85, 0.5 + 0.1 * (len(conversations) - 1))
            importance = 0.55
        found = known.get((candidate["scope"], content))
        if found is not None:
            existing += 1
            if candidate["kind"] == "success":
                existing_success += 1
            else:
                existing_failure += 1
            lessons.append({
                "memory_id": found["id"], "content": content,
                "scope": candidate["scope"], "kind": candidate["kind"],
                "signature": candidate["key"],
                "conversations": len(conversations),
            })
            continue
        source_ids = list(dict.fromkeys(
            item["id"] for item in _ordered(items)))[:MAX_SOURCE_IDS]
        source_id = ",".join(source_ids)[:memory.MAX_SOURCE_CHARS]
        entry: dict[str, Any] = {
            "memory_id": None, "content": content, "scope": candidate["scope"],
            "kind": candidate["kind"], "signature": candidate["key"],
            "conversations": len(conversations), "source_id": source_id,
            "confidence": round(confidence, 2),
        }
        if dry_run:
            created += 1
            if candidate["kind"] == "success":
                created_success += 1
            else:
                created_failure += 1
            lessons.append(entry)
            continue
        try:
            saved = await memory.save_memory(
                content, source_type="episode", source_id=source_id,
                kind="lesson", scope=candidate["scope"],
                confidence=confidence, importance=importance)
        except ValueError as exc:
            # A full store must not abort consolidation of the remaining groups.
            log.warning("Could not consolidate %s/%s: %s",
                        candidate["scope"], candidate["key"], exc)
            skipped += 1
            continue
        entry["memory_id"] = saved["id"]
        known[(candidate["scope"], content)] = saved
        created += 1
        if candidate["kind"] == "success":
            created_success += 1
        else:
            created_failure += 1
        lessons.append(entry)

    return {
        "episodes": len(episodes),
        "groups": len(candidates),
        "eligible": created + existing,
        "created": created,
        "existing": existing,
        "skipped": skipped,
        "created_success": created_success,
        "created_failure": created_failure,
        "existing_success": existing_success,
        "existing_failure": existing_failure,
        "dry_run": bool(dry_run),
        "lessons": lessons,
    }

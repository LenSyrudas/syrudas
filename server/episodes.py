"""Episodic memory: distill completed tool runs and recall relevant experience.

Episodes are derived from actual execution events, not an extra unconstrained
model reflection. This keeps the record evidence-based, avoids an additional
model call after every run, and makes cancellation/provider failure ineligible
for automatic learning. The original conversation remains the source evidence.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from . import db, knowledge, memory
from .config import MEMORY_AUTO_CONSOLIDATE_EVERY

log = logging.getLogger(__name__)

MAX_EPISODES = 5_000
MAX_GOAL_CHARS = 1_000
MAX_SUMMARY_CHARS = 1_600
MAX_ERROR_CHARS = 300
MAX_ACTIONS = 50
EPISODE_IGNORED_TOOLS = {
    "memory_save", "memory_update", "memory_delete", "memory_search", "episode_search",
    "skill_search", "skill_use", "skill_report",
}
EMBED_BATCH = memory.EMBED_BATCH
MAX_BACKFILL_PER_RECALL = memory.MAX_BACKFILL_PER_RECALL

# Episode count at the last automatic consolidation pass. A module global is
# enough: the trigger is an optimization, and running it once per process on
# the first episode after a restart is harmless.
_last_auto_consolidate_count = 0


def _clip(value: Any, maximum: int) -> str:
    cleaned = " ".join(str(value or "").split())
    if len(cleaned) <= maximum:
        return cleaned
    return cleaned[:maximum - 1].rstrip() + "…"


def _unique(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))


def episode_search_text(episode: dict) -> str:
    """The compact text indexed and matched for episodic recall."""
    return "\n".join(filter(None, (
        f"Goal: {episode.get('goal', '')}",
        f"Lesson: {episode.get('lesson', '')}",
        f"Worked: {episode.get('worked', '')}",
        f"Failed: {episode.get('failed', '')}",
        f"Outcome: {episode.get('summary', '')}",
    )))


def distill_run(*, run_id: str, conversation_id: str, goal: Any, model: str,
                actions: list[dict], final_response: Any, stop_reason: str,
                steps: int, duration_ms: int, scope: str = "global") -> dict:
    """Convert one verified run into a compact episode without inventing causes."""
    if stop_reason != "complete":
        raise ValueError("only completed agent runs can become episodes")
    clean_goal = _clip(goal, MAX_GOAL_CHARS)
    if not clean_goal:
        raise ValueError("an episode needs a user goal")
    clean_actions = [
        {
            "name": str(action.get("name", "unknown")),
            "ok": bool(action.get("ok")),
            **({"error": _clip(action.get("error"), MAX_ERROR_CHARS)}
               if not action.get("ok") and action.get("error") else {}),
        }
        for action in actions[:MAX_ACTIONS]
    ]
    if not clean_actions:
        raise ValueError("an episode needs at least one executed tool")

    succeeded = [action["name"] for action in clean_actions if action["ok"]]
    failed = [action for action in clean_actions if not action["ok"]]
    sequence = " -> ".join(action["name"] for action in clean_actions)
    worked = ", ".join(_unique(succeeded))
    failed_text = "\n".join(
        f"{action['name']}: {action.get('error', 'Tool failed')}" for action in failed)
    outcome = "partial" if failed else "success"
    summary = _clip(final_response, MAX_SUMMARY_CHARS)
    if not summary:
        summary = f"Completed {len(clean_actions)} tool call(s): {sequence}."

    if failed:
        lesson = (
            f"For a similar goal, {', '.join(_unique(succeeded)) or 'no tools'} completed, "
            f"but {', '.join(_unique(action['name'] for action in failed))} failed. "
            "Review the recorded errors before repeating this approach."
        )
    else:
        lesson = (
            f"For a similar goal, consider the previously successful sequence: {sequence}. "
            "Treat this as relevant experience, not proof that the same side effects are "
            "appropriate in a new environment."
        )
    return {
        "run_id": run_id, "conversation_id": conversation_id, "goal": clean_goal,
        "summary": summary, "outcome": outcome, "worked": worked, "failed": failed_text,
        "lesson": lesson, "actions": clean_actions, "scope": _clip(scope, 100) or "global",
        "model": model, "steps": steps, "tool_count": len(clean_actions),
        "duration_ms": max(0, int(duration_ms)),
    }


async def maybe_consolidate() -> None:
    """Run one consolidation pass after N newly recorded episodes.

    Counting new episodes (not total modulo N) matters at the 5k cap: the
    total stops growing there, and a modulo check would re-scan on every run.
    """
    global _last_auto_consolidate_count
    total = await db.count_episodes()
    if total < _last_auto_consolidate_count:
        _last_auto_consolidate_count = total
        return
    if total - _last_auto_consolidate_count < MEMORY_AUTO_CONSOLIDATE_EVERY:
        return
    _last_auto_consolidate_count = total
    from .consolidation import consolidate_episodes
    await consolidate_episodes()


async def record_run(**run: Any) -> dict:
    fields = distill_run(**run)
    episode = await db.add_episode(fields, cap=MAX_EPISODES)
    if episode["outcome"] == "success":
        try:
            # Imported lazily: procedural discovery consumes episodes, while the
            # episode recorder only needs this one optional promotion hook.
            from .skills import discover_from_episode
            await discover_from_episode(episode)
        except Exception:
            # Candidate generation is an optimization; losing it must never
            # discard the underlying episode or fail the completed user run.
            log.exception("Could not evaluate episode %s for skill discovery", episode["id"])
    if MEMORY_AUTO_CONSOLIDATE_EVERY > 0:
        try:
            await maybe_consolidate()
        except Exception:
            # Learning is an optimization; the completed user run is already
            # durable in the episodes table.
            log.exception("Automatic memory consolidation failed")
    return episode


async def recall_episodes(query: Any, *, scope: Optional[str] = None,
                          limit: int = 5, touch: bool = True) -> list[dict]:
    """Hybrid semantic + lexical retrieval over distilled experiences."""
    cleaned = " ".join(str(query or "").split())
    limit = max(1, min(int(limit), 20))
    rows = await db.list_episodes(include_embeddings=True)
    if scope is not None:
        rows = [row for row in rows if row["scope"] in ("global", scope)]
    if not cleaned:
        results = [db._public_episode(row) for row in rows[:limit]]
    else:
        query_vector: Optional[list[float]] = None
        model_key: Optional[str] = None
        try:
            resolved = await memory.get_memory_embedder()
            if resolved is not None:
                provider, model, model_key = resolved
                vectors = await provider.embed(model, [cleaned])
                if len(vectors) == 1 and vectors[0]:
                    query_vector = knowledge.normalize(vectors[0])
                missing = [
                    row for row in rows
                    if not row.get("embedding") or row.get("embedding_model") != model_key
                ][:MAX_BACKFILL_PER_RECALL]
                updates: list[tuple[str, bytes, str]] = []
                for start in range(0, len(missing), EMBED_BATCH):
                    batch = missing[start:start + EMBED_BATCH]
                    embedded = await provider.embed(
                        model, [episode_search_text(row) for row in batch])
                    if len(embedded) != len(batch):
                        break
                    for row, vector in zip(batch, embedded):
                        if not vector:
                            continue
                        packed = knowledge.pack(knowledge.normalize(vector))
                        row["embedding"] = packed
                        row["embedding_model"] = model_key
                        updates.append((row["id"], packed, model_key))
                await db.set_episode_embeddings(updates)
        except Exception as exc:
            log.debug("Semantic episode recall unavailable; using lexical recall: %s", exc)
            query_vector = None

        ranked: list[tuple[float, dict]] = []
        for row in rows:
            lexical = memory.lexical_score(cleaned, episode_search_text(row))
            semantic: Optional[float] = None
            if query_vector is not None and row.get("embedding") \
                    and row.get("embedding_model") == model_key:
                try:
                    vector = knowledge.unpack(row["embedding"])
                    if len(vector) == len(query_vector):
                        semantic = max(0.0, sum(
                            a * b for a, b in zip(query_vector, vector)))
                except (TypeError, ValueError):
                    semantic = None
            if query_vector is not None:
                if lexical < memory.MIN_LEXICAL_SCORE and (
                        semantic is None or semantic < memory.MIN_SEMANTIC_SCORE):
                    continue
                score = 0.45 * lexical + 0.50 * (semantic or 0.0)
            else:
                if lexical < memory.MIN_LEXICAL_SCORE:
                    continue
                score = 0.90 * lexical
            score += 0.05 if row["outcome"] == "success" else 0.03
            score += 0.02 * min(int(row.get("use_count") or 0), 10) / 10
            result = db._public_episode(row)
            result["score"] = round(score, 4)
            result["lexical_score"] = round(lexical, 4)
            result["semantic_score"] = round(semantic, 4) if semantic is not None else None
            ranked.append((score, result))
        ranked.sort(key=lambda item: item[0], reverse=True)
        results = [result for _score, result in ranked[:limit]]

    if touch and results:
        await db.touch_episodes([row["id"] for row in results])
    return results

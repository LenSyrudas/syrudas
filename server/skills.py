"""Procedural memory: reviewed, versioned workflows learned from successful runs.

Candidate discovery is automatic; activation is deliberately a user decision.
Using a skill returns a declarative runbook to the agent. It never executes a
recorded command or bypasses the ordinary tool approval and sandbox contracts.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any, Optional

from . import db, knowledge, memory

log = logging.getLogger(__name__)

MIN_SUCCESSFUL_CONVERSATIONS = 2


def successful_signature(episode: dict) -> Optional[str]:
    """A stable sequence key; partial/failed experiences are not skill evidence."""
    actions = episode.get("actions") or []
    if episode.get("outcome") != "success" or not actions:
        return None
    if any(not action.get("ok") for action in actions):
        return None
    names = [str(action.get("name", "")).strip() for action in actions]
    return "->".join(names) if all(names) else None


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-") or "global"


async def discover_from_episode(episode: dict) -> Optional[dict]:
    """Create an inactive candidate only from repeated, related success evidence."""
    signature = successful_signature(episode)
    if signature is None:
        return None
    related = []
    for candidate in await db.list_episodes():
        if candidate.get("scope") == episode.get("scope") \
                and successful_signature(candidate) == signature:
            related.append(candidate)
    # Two runs in one conversation are not independent evidence of reliability.
    by_conversation = {item["conversation_id"]: item for item in related}
    related = list(by_conversation.values())
    if len(related) < MIN_SUCCESSFUL_CONVERSATIONS:
        return None
    token_sets = [memory.significant_tokens(item.get("goal", "")) for item in related]
    if not token_sets or not all(token_sets):
        return None
    shared = set.intersection(*token_sets)
    if not shared:
        return None

    # Identity follows scope + verified sequence, so later matching episodes do
    # not create duplicates merely because their wording introduces new terms.
    digest = hashlib.sha256(signature.encode("utf-8")).hexdigest()[:10]
    slug = f"learned-{_slug(episode.get('scope', 'global'))}-{digest}"
    existing = await db.find_skill_by_slug(slug)
    if existing:
        source_ids = [item["id"] for item in related]
        if existing["status"] != "candidate" \
                or set(source_ids) <= set(existing["source_episode_ids"]):
            return None
        # Consolidate new independent evidence into a new candidate version.
        # Active/disabled skills are never silently rewritten by later episodes.
        label = " ".join(sorted(shared, key=lambda term: (-len(term), term))[:3])
        return await db.add_skill_version(existing["id"], {
            "trigger_text": (
                f"Consider for related goals involving {label}. Learned from "
                f"{len(related)} successful runs in separate conversations; "
                "review and test before activation."
            ),
            "procedure": existing["procedure"], "verification": existing["verification"],
            "source_episode_ids": source_ids, "signature": existing["signature"],
        })
    terms = sorted(shared, key=lambda term: (-len(term), term))[:3]
    label = " ".join(terms)
    tools = signature.split("->")
    procedure = [
        {
            "step": index,
            "tool": tool,
            "instruction": (
                f"Assess the current goal and use {tool} with fresh, task-appropriate "
                "inputs. Do not reuse earlier arguments, paths, or commands blindly."
            ),
        }
        for index, tool in enumerate(tools, start=1)
    ]
    verification = [
        "Confirm that the current user's actual goal is satisfied, not merely that tools ran.",
        "Run the relevant existing checks or tests and inspect their real output.",
        "Stop and report any failed or inapplicable step instead of claiming success.",
    ]
    skill = await db.create_skill({
        "slug": slug,
        "name": f"{label.title()} workflow",
        "scope": episode.get("scope", "global"),
        "trigger_text": (
            f"Consider for related goals involving {label}. Learned from "
            f"{len(related)} successful runs in separate conversations; "
            "review and test before activation."
        ),
        "procedure": procedure,
        "verification": verification,
        "source_episode_ids": [item["id"] for item in related],
        "signature": signature,
    })
    log.info("Created inactive skill candidate %s from %d successful conversations",
             skill["id"], len(related))
    return skill


def validate_skill(skill: dict, available_tools: set[str]) -> dict:
    """Side-effect-free structural and tool-availability validation."""
    errors: list[str] = []
    procedure = skill.get("procedure") or []
    verification = skill.get("verification") or []
    if not skill.get("name") or not skill.get("trigger_text"):
        errors.append("Skill needs a name and trigger description")
    if not procedure:
        errors.append("Skill procedure is empty")
    checked: list[str] = []
    for index, step in enumerate(procedure, start=1):
        if not isinstance(step, dict):
            errors.append(f"Step {index} is not an object")
            continue
        tool = str(step.get("tool", ""))
        if not tool:
            errors.append(f"Step {index} has no tool")
        elif tool not in available_tools:
            errors.append(f"Step {index} references unavailable tool '{tool}'")
        else:
            checked.append(tool)
        if not str(step.get("instruction", "")).strip():
            errors.append(f"Step {index} has no instruction")
    if not verification or not all(str(item).strip() for item in verification):
        errors.append("Skill needs non-empty verification steps")
    return {
        "passed": not errors,
        "errors": errors,
        "checked_tools": checked,
        "message": "Skill structure and tool availability verified" if not errors
        else "Skill validation failed",
    }


async def test_skill(skill_id: str, available_tools: set[str]) -> dict:
    skill = await db.get_skill(skill_id)
    if not skill:
        raise ValueError("skill not found")
    report = validate_skill(skill, available_tools)
    await db.update_skill_state(
        skill_id, last_tested_at=db.now(),
        last_test_status="passed" if report["passed"] else "failed",
        last_test_report=json.dumps(report, ensure_ascii=False))
    return report


async def activate_skill(skill_id: str) -> dict:
    skill = await db.get_skill(skill_id)
    if not skill:
        raise ValueError("skill not found")
    if skill.get("last_test_status") != "passed":
        raise ValueError("test the current skill version successfully before activation")
    await db.update_skill_state(skill_id, status="active")
    return await db.get_skill(skill_id)


async def disable_skill(skill_id: str) -> dict:
    if not await db.get_skill(skill_id):
        raise ValueError("skill not found")
    await db.update_skill_state(skill_id, status="disabled")
    return await db.get_skill(skill_id)


async def rollback_skill(skill_id: str, version: int) -> dict:
    """Copy an old version forward; history remains immutable and retest is required."""
    old = await db.get_skill_version(skill_id, version)
    if not old:
        raise ValueError("skill version not found")
    return await db.add_skill_version(skill_id, {
        "trigger_text": old["trigger_text"], "procedure": old["procedure"],
        "verification": old["verification"],
        "source_episode_ids": old["source_episode_ids"], "signature": old["signature"],
    })


def skill_search_text(skill: dict) -> str:
    tools = " ".join(step.get("tool", "") for step in skill.get("procedure", []))
    return "\n".join((
        skill.get("name", ""), skill.get("trigger_text", ""),
        skill.get("scope", "global"), tools,
    ))


async def search_skills(query: Any, *, scope: Optional[str] = None,
                        active_only: bool = True, limit: int = 5) -> list[dict]:
    """Hybrid recall over skills; automatic and agent recall default to active only."""
    cleaned = " ".join(str(query or "").split())
    limit = max(1, min(int(limit), 20))
    rows = await db.list_skills(
        status="active" if active_only else None, include_embeddings=True)
    if active_only:
        rows = [row for row in rows if row.get("last_test_status") == "passed"]
    if scope is not None:
        rows = [row for row in rows if row["scope"] in ("global", scope)]
    if not cleaned:
        return [db._public_skill(row) for row in rows[:limit]]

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
            ][:memory.MAX_BACKFILL_PER_RECALL]
            updates: list[tuple[str, bytes, str]] = []
            for start in range(0, len(missing), memory.EMBED_BATCH):
                batch = missing[start:start + memory.EMBED_BATCH]
                embedded = await provider.embed(
                    model, [skill_search_text(row) for row in batch])
                if len(embedded) != len(batch):
                    break
                for row, vector in zip(batch, embedded):
                    if not vector:
                        continue
                    packed = knowledge.pack(knowledge.normalize(vector))
                    row["embedding"] = packed
                    row["embedding_model"] = model_key
                    updates.append((row["version_id"], packed, model_key))
            await db.set_skill_embeddings(updates)
    except Exception as exc:
        log.debug("Semantic skill recall unavailable; using lexical recall: %s", exc)
        query_vector = None

    ranked: list[tuple[float, dict]] = []
    for row in rows:
        lexical = memory.lexical_score(cleaned, skill_search_text(row))
        semantic: Optional[float] = None
        if query_vector is not None and row.get("embedding") \
                and row.get("embedding_model") == model_key:
            try:
                vector = knowledge.unpack(row["embedding"])
                if len(vector) == len(query_vector):
                    semantic = max(0.0, sum(a * b for a, b in zip(query_vector, vector)))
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
        score += 0.02 * min(int(row.get("use_count") or 0), 10) / 10
        result = db._public_skill(row)
        result["score"] = round(score, 4)
        result["lexical_score"] = round(lexical, 4)
        result["semantic_score"] = round(semantic, 4) if semantic is not None else None
        ranked.append((score, result))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [result for _score, result in ranked[:limit]]


async def use_skill(skill_id: str) -> dict:
    """Return an active runbook and record usage; execution remains agent-mediated."""
    skill = await db.get_skill(skill_id)
    if not skill:
        raise ValueError("skill not found")
    if skill.get("status") != "active":
        raise ValueError("only active skills can be used")
    if skill.get("last_test_status") != "passed":
        raise ValueError("the current skill version has not passed validation")
    await db.touch_skill(skill_id)
    return await db.get_skill(skill_id)


async def report_skill_outcome(skill_id: str, outcome: str, note: Any = "", *,
                               conversation_id: Optional[str] = None,
                               run_id: Optional[str] = None) -> dict:
    """Record a verified result for an actual active-skill use."""
    skill = await db.get_skill(skill_id)
    if not skill:
        raise ValueError("skill not found")
    if skill.get("status") != "active" or skill.get("last_test_status") != "passed":
        raise ValueError("only an active, validated skill can receive outcome reports")
    if not skill.get("use_count"):
        raise ValueError("use the skill before reporting its outcome")
    outcome = str(outcome or "").strip().casefold()
    if outcome not in {"success", "failure"}:
        raise ValueError("outcome must be success or failure")
    clean_note = " ".join(str(note or "").split())[:1000]
    return await db.record_skill_outcome({
        "skill_id": skill_id, "version": skill["current_version"], "outcome": outcome,
        "note": clean_note, "conversation_id": conversation_id, "run_id": run_id,
    })


async def consolidate_skills() -> dict:
    """Reconcile retained feedback and retire repeatedly failing active skills."""
    before = await db.list_skills()
    for skill in before:
        await db.reconcile_skill_outcomes(skill["id"])
    consolidated = await db.list_skills()
    return {
        "skills": len(consolidated),
        "active": sum(skill["status"] == "active" for skill in consolidated),
        "candidates": sum(skill["status"] == "candidate" for skill in consolidated),
        "retired": sum(skill["status"] == "retired" for skill in consolidated),
        "outcomes": sum(
            skill["success_count"] + skill["failure_count"] for skill in consolidated),
    }

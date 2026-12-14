"""Durable memory services: validation, embeddings, recall, and correction.

The database remains the source of truth. Embeddings are an optional index:
without a configured provider, literal/token recall continues to work; with
one, semantic and lexical evidence are ranked together. No model weights are
modified and no memory content is sent anywhere except the user's explicitly
configured embedding provider.
"""
from __future__ import annotations

import json
import logging
import math
import re
from typing import Any, Optional

from . import db, knowledge

log = logging.getLogger(__name__)

MAX_MEMORY_CHARS = 500
# Relevance retrieval replaces the old need to keep the whole store prompt-sized.
MAX_MEMORIES = 10_000
MEMORY_KINDS = {"fact", "preference", "decision", "lesson"}
MAX_SCOPE_CHARS = 100
MAX_SOURCE_CHARS = 100
EMBED_BATCH = 32
MAX_BACKFILL_PER_RECALL = 100
MIN_LEXICAL_SCORE = 0.18
MIN_SEMANTIC_SCORE = 0.58

# Query words that carry almost no retrieval signal. Project-specific terms and
# all words inside memory content still participate in token scoring.
_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "been", "but", "by", "can",
    "could", "did", "do", "does", "for", "from", "had", "has", "have", "how",
    "i", "in", "is", "it", "its", "me", "my", "of", "on", "or", "our", "please",
    "should", "tell", "that", "the", "their", "them", "there", "these", "they",
    "this", "to", "us", "was", "we", "were", "what", "when", "where", "which",
    "who", "why", "will", "with", "would", "you", "your",
}


def significant_tokens(text: str) -> set[str]:
    return {
        token for token in re.findall(r"[^\W_]+", text.casefold(), flags=re.UNICODE)
        if len(token) > 1 and token not in _STOPWORDS
    }


def lexical_score(query: str, content: str) -> float:
    """Return deterministic phrase/token similarity in the range 0..1."""
    query_clean = " ".join(query.casefold().split())
    content_clean = " ".join(content.casefold().split())
    if not query_clean or not content_clean:
        return 0.0
    if query_clean in content_clean:
        return 1.0
    query_tokens = significant_tokens(query_clean)
    content_tokens = significant_tokens(content_clean)
    if not query_tokens or not content_tokens:
        return 0.0
    overlap = len(query_tokens & content_tokens)
    if not overlap:
        return 0.0
    coverage = overlap / len(query_tokens)
    f1 = 2 * overlap / (len(query_tokens) + len(content_tokens))
    return min(1.0, 0.8 * coverage + 0.2 * f1)


def _clean_content(content: Any) -> str:
    cleaned = " ".join(str(content or "").split())
    if not cleaned:
        raise ValueError("empty content")
    if len(cleaned) > MAX_MEMORY_CHARS:
        raise ValueError(
            f"memory too long ({len(cleaned)} chars, max {MAX_MEMORY_CHARS}) - distill it")
    return cleaned


def _clean_text(value: Any, default: str, maximum: int, label: str) -> str:
    cleaned = " ".join(str(value if value is not None else default).split())
    if not cleaned:
        raise ValueError(f"{label} cannot be empty")
    if len(cleaned) > maximum:
        raise ValueError(f"{label} is too long (max {maximum} characters)")
    return cleaned


def _unit_interval(value: Any, default: float, label: str) -> float:
    try:
        number = float(default if value is None else value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a number between 0 and 1") from exc
    if not math.isfinite(number) or not 0 <= number <= 1:
        raise ValueError(f"{label} must be between 0 and 1")
    return number


def _metadata(*, kind: Any = None, scope: Any = None, source_type: Any = None,
              source_id: Any = None, confidence: Any = None,
              importance: Any = None, old: Optional[dict] = None) -> dict:
    old = old or {}
    kind_clean = _clean_text(
        kind if kind is not None else old.get("kind"), "fact", 32, "kind").casefold()
    if kind_clean not in MEMORY_KINDS:
        raise ValueError("kind must be fact, preference, decision, or lesson")
    return {
        "kind": kind_clean,
        "scope": _clean_text(
            scope if scope is not None else old.get("scope"), "global",
            MAX_SCOPE_CHARS, "scope"),
        "source_type": _clean_text(
            source_type if source_type is not None else old.get("source_type"),
            "user", 32, "source_type"),
        "source_id": _clean_text(
            source_id if source_id is not None else old.get("source_id"),
            "", MAX_SOURCE_CHARS, "source_id") if (
                source_id is not None or old.get("source_id")) else None,
        "confidence": _unit_interval(
            confidence if confidence is not None else old.get("confidence"),
            1.0, "confidence"),
        "importance": _unit_interval(
            importance if importance is not None else old.get("importance"),
            0.5, "importance"),
    }


async def get_memory_embedder() -> Optional[tuple[Any, str, str]]:
    """Resolve the Knowledge embedder and a model identity for vector compatibility."""
    raw = await db.get_setting(knowledge.EMBEDDING_KEY)
    if not raw:
        return None
    try:
        config = json.loads(raw)
        provider, model = await knowledge.get_embedder()
        provider_id = str(config["provider_id"])
        if not model:
            return None
        return provider, model, f"{provider_id}/{model}"
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        log.debug("Memory embeddings are unavailable: %s", exc)
        return None


async def _embed_one(content: str) -> tuple[Optional[bytes], Optional[str]]:
    try:
        resolved = await get_memory_embedder()
        if resolved is None:
            return None, None
        provider, model, model_key = resolved
        vectors = await provider.embed(model, [content])
        if len(vectors) != 1 or not vectors[0]:
            return None, None
        return knowledge.pack(knowledge.normalize(vectors[0])), model_key
    except Exception as exc:
        # A memory is still durable without its optional semantic index.
        log.debug("Could not embed memory; saving it for lexical recall: %s", exc)
        return None, None


async def save_memory(content: Any, *, cap: Optional[int] = MAX_MEMORIES,
                      source_type: str = "user", source_id: Optional[str] = None,
                      kind: Any = None, scope: Any = None, confidence: Any = None,
                      importance: Any = None) -> dict:
    cleaned = _clean_content(content)
    metadata = _metadata(
        kind=kind, scope=scope, source_type=source_type, source_id=source_id,
        confidence=confidence, importance=importance)
    embedding, model_key = await _embed_one(cleaned)
    return await db.add_memory(
        cleaned, cap=cap, **metadata, embedding=embedding, embedding_model=model_key)


async def correct_memory(mem_id: str, content: Any, *, source_type: str = "user",
                         source_id: Optional[str] = None, kind: Any = None,
                         scope: Any = None, confidence: Any = None,
                         importance: Any = None) -> dict:
    """Replace an active fact while retaining its superseded source row."""
    mem_id = str(mem_id or "").strip().strip("[]")
    old = await db.get_memory(mem_id)
    if not old or old.get("status") != "active":
        raise ValueError(f"no active memory with id [{mem_id}]")
    cleaned = _clean_content(content)
    metadata = _metadata(
        kind=kind, scope=scope, source_type=source_type, source_id=source_id,
        confidence=confidence, importance=importance, old=old)
    embedding, model_key = await _embed_one(cleaned)
    return await db.replace_memory(
        mem_id, cleaned, **metadata, embedding=embedding, embedding_model=model_key)


async def recall_memories(query: Any, *, scope: Optional[str] = "global",
                          limit: int = 8, touch: bool = True) -> list[dict]:
    """Hybrid semantic + lexical recall, filtered to active, in-scope memories."""
    cleaned = " ".join(str(query or "").split())
    limit = max(1, min(int(limit), 50))
    rows = await db.list_memories(
        active_only=True, scope=scope, include_embeddings=True)
    if not cleaned:
        results = [db._public_memory(row) for row in rows[:limit]]
    else:
        query_vector: Optional[list[float]] = None
        model_key: Optional[str] = None
        try:
            resolved = await get_memory_embedder()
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
                    embedded = await provider.embed(model, [row["content"] for row in batch])
                    if len(embedded) != len(batch):
                        break
                    for row, vector in zip(batch, embedded):
                        if not vector:
                            continue
                        packed = knowledge.pack(knowledge.normalize(vector))
                        row["embedding"] = packed
                        row["embedding_model"] = model_key
                        updates.append((row["id"], packed, model_key))
                await db.set_memory_embeddings(updates)
        except Exception as exc:
            # Embedding providers are optional and may be offline. Never make the
            # agent unusable merely because semantic recall is unavailable.
            log.debug("Semantic memory recall unavailable; using lexical recall: %s", exc)
            query_vector = None

        ranked: list[tuple[float, dict]] = []
        for row in rows:
            lexical = lexical_score(cleaned, row["content"])
            semantic: Optional[float] = None
            if query_vector is not None and row.get("embedding") \
                    and row.get("embedding_model") == model_key:
                try:
                    vector = knowledge.unpack(row["embedding"])
                    if len(vector) == len(query_vector):
                        semantic = max(0.0, sum(
                            a * b for a, b in zip(query_vector, vector)))
                except (ValueError, TypeError):
                    semantic = None
            if query_vector is not None:
                if lexical < MIN_LEXICAL_SCORE and (
                        semantic is None or semantic < MIN_SEMANTIC_SCORE):
                    continue
                semantic_part = semantic or 0.0
                score = 0.45 * lexical + 0.50 * semantic_part
            else:
                if lexical < MIN_LEXICAL_SCORE:
                    continue
                score = 0.90 * lexical
            score += 0.05 * float(row.get("importance") or 0.0)
            score += 0.03 * float(row.get("confidence") or 0.0)
            score += 0.02 * min(int(row.get("use_count") or 0), 10) / 10
            result = db._public_memory(row)
            result["score"] = round(score, 4)
            result["lexical_score"] = round(lexical, 4)
            result["semantic_score"] = round(semantic, 4) if semantic is not None else None
            ranked.append((score, result))
        ranked.sort(key=lambda item: item[0], reverse=True)
        results = [result for _score, result in ranked[:limit]]

    if touch and results:
        await db.touch_memories([row["id"] for row in results])
    return results

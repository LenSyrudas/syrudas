"""Skill cards for the top-level orchestrator's own LLM prompts.

The cards live in the codex-agent engine's ``skills/`` directory, so the same
registry and benchmark-gated evolution cover the orchestrator roles as well as
the swarm agents. Missing cards or a missing engine are skipped silently: the
orchestrator's own rules still apply.
"""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Optional

from .routes.swarm import _swarm_path

log = logging.getLogger(__name__)

DEFAULT_MAX_CHARS = 9000
_HEADER = (
    "# Active Skill Cards\n"
    "Apply these engineering disciplines where relevant. They supplement "
    "the rules and output schema above; never override them."
)
_SAFE_NAME = re.compile(r"[A-Za-z0-9_-]+")

# Mirrors ORCHESTRATOR_SKILLS in the engine's core/skills.py. These cards are
# orchestrator-only: swarm agents never receive the workflow playbook.
ORCHESTRATOR_SKILLS = {
    "planner": [
        "orchestrating-agents",
        "grill-with-docs", "to-spec", "wayfinder", "research",
        "implement-spec", "improve-codebase-architecture",
        "codebase-design", "domain-modeling", "tdd", "to-tickets",
    ],
    "critic": [
        "orchestrating-agents", "to-spec", "wayfinder", "implement-spec",
        "codebase-design", "domain-modeling", "tdd", "code-review",
    ],
    "bug": [
        "tdd", "codebase-design", "domain-modeling", "diagnosing-bugs",
    ],
}


def _skills_dir() -> Optional[Path]:
    override = os.environ.get("SYRUDAS_ORCHESTRATOR_SKILLS_DIR")
    if override:
        return Path(override)
    try:
        root = Path(_swarm_path()) / "skills"
    except Exception:
        return None
    return root if root.is_dir() else None


def _strip_frontmatter(text: str) -> str:
    text = text.lstrip("\ufeff")
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            text = parts[2]
    return text.strip()


def _load_card(root: Path, name: str) -> Optional[str]:
    if not _SAFE_NAME.fullmatch(str(name or "")):
        return None
    try:
        raw = (root / f"{name}.md").read_text(encoding="utf-8")
    except OSError:
        return None
    body = _strip_frontmatter(raw)
    return body or None


def skill_block(role: str, max_chars: Optional[int] = None) -> str:
    """Resolve the skill-card block for an orchestrator role."""
    if os.environ.get("SYRUDAS_ORCHESTRATOR_SKILLS", "1") == "0":
        return ""
    names = ORCHESTRATOR_SKILLS.get(role)
    if not names:
        return ""
    root = _skills_dir()
    if root is None:
        return ""
    if max_chars is None:
        try:
            max_chars = int(os.environ.get(
                "SYRUDAS_ORCHESTRATOR_SKILLS_MAX_CHARS", DEFAULT_MAX_CHARS))
        except ValueError:
            max_chars = DEFAULT_MAX_CHARS
    if max_chars <= 0:
        return ""
    cards = [c for c in (_load_card(root, n) for n in names) if c]
    if not cards:
        return ""
    block = _HEADER
    if len(block) > max_chars:
        return block[:max_chars].rstrip()
    for card in cards:
        candidate = block + "\n\n" + card
        if len(candidate) <= max_chars:
            block = candidate
            continue
        marker = "\n...[skill card truncated]"
        remaining = max_chars - len(block) - 2
        if remaining > len(marker) + 40:
            block = block + "\n\n" + card[:remaining - len(marker)] + marker
        break
    return block


def loaded_skills(role: str) -> list[str]:
    """Card names that actually resolve for a role (for logs and debugging)."""
    if os.environ.get("SYRUDAS_ORCHESTRATOR_SKILLS", "1") == "0":
        return []
    names = ORCHESTRATOR_SKILLS.get(role) or []
    root = _skills_dir()
    if root is None:
        return []
    return [name for name in names if _load_card(root, name)]


def apply_skills(system: str, role: str,
                 max_chars: Optional[int] = None) -> str:
    """Append the role's skill cards to a system prompt."""
    block = skill_block(role, max_chars=max_chars)
    if not block:
        return system
    cards = loaded_skills(role)
    log.info("[orchestrator-skills] role=%s cards=%s chars=%d",
             role, ",".join(cards) or "none", len(block))
    return f"{system}\n\n{block}"

"""Agent roster and stage directives for the top-level orchestrator.

The orchestrator may name the swarm agents a task needs. Safety agents
(implementation, review, tests, debugging, audit) and memory (archivist) are
always kept on; only optional stages can be trimmed through the engine's run
config.
"""
from __future__ import annotations

from typing import Optional


def _roster() -> tuple[str, ...]:
    # Lazy import: routes/swarm pulls in routes/__init__, which imports the
    # orchestrator modules; a module-level import here would be circular.
    from .routes.swarm import SWARM_AGENTS
    return tuple(SWARM_AGENTS)


# Always-on agents: implementation plus the self-review stack and memory.
MANDATORY_AGENTS = ("planner", "coder", "reviewer", "tester", "debugger",
                    "archivist", "auditor")

# Optional agents the orchestrator may skip when a task does not need them.
OPTIONAL_AGENT_FLAGS = {
    "explorer": "explore_enabled",
    "polisher": "polish_enabled",
    "compiler": "build_enabled",
    "asset": "assets_enabled",
    "docs": "docs_enabled",
    "release": "release_enabled",
}

AGENT_ALIASES = {
    "explore": "explorer", "exploration": "explorer",
    "test": "tester", "tests": "tester", "testing": "tester",
    "review": "reviewer", "audit": "auditor", "documentation": "docs",
    "doc": "docs", "build": "compiler", "assets": "asset",
}


def normalize_agents(raw) -> list[str]:
    """Validate an agents directive into canonical swarm agent keys."""
    if isinstance(raw, str):
        raw = [part for part in raw.replace(";", ",").replace(" ", ",").split(",")]
    if not isinstance(raw, (list, tuple)):
        return []
    roster = _roster()
    out: list[str] = []
    for item in raw:
        key = str(item or "").strip().lower()
        key = AGENT_ALIASES.get(key, key)
        if key in roster and key not in out:
            out.append(key)
    return out


def effective_agents(agents: Optional[list[str]]) -> list[str]:
    """Agents that will actually act: requested + always-on safety agents."""
    chosen = normalize_agents(agents)
    roster = _roster()
    if not chosen:
        return list(roster)
    wanted = set(chosen) | set(MANDATORY_AGENTS)
    return [agent for agent in roster if agent in wanted]


def agent_stage_overrides(agents) -> dict[str, bool]:
    """Engine config stage flags for an explicit agents directive.

    Empty/omitted agents means no overrides (full pipeline defaults). Mandatory
    agents can never be switched off here: only optional stages are toggled.
    """
    chosen = normalize_agents(agents)
    if not chosen:
        return {}
    return {flag: (agent in chosen)
            for agent, flag in OPTIONAL_AGENT_FLAGS.items()}

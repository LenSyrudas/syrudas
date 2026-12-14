"""Request-local provenance for tools that record learning outcomes."""
from __future__ import annotations

from contextvars import ContextVar

_run_context: ContextVar[dict[str, str]] = ContextVar("syrudas_tool_run", default={})


def set_run_context(conversation_id: str, run_id: str) -> None:
    # Each request/run has its own async context. A later run overwrites the value
    # in shared test tasks; separate application requests never share the mapping.
    _run_context.set({"conversation_id": conversation_id, "run_id": run_id})


def current_run_context() -> dict[str, str]:
    return dict(_run_context.get())

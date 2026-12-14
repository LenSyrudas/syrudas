"""Agent tools for active, reviewed procedural skills."""
from __future__ import annotations

from typing import Any, Optional

from .. import skills as skill_service
from . import Tool
from .context import current_run_context


def _summary(skill: dict) -> str:
    tools = " -> ".join(step.get("tool", "") for step in skill.get("procedure", []))
    return (
        f"- [{skill['id']}] {skill['name']} (v{skill['current_version']}; "
        f"{skill['scope']})\n  Trigger: {skill['trigger_text']}\n  Tools: {tools}"
    )


class SkillSearchTool(Tool):
    name = "skill_search"
    description = (
        "Search active, user-reviewed skills relevant to the current task. "
        "Candidates and disabled skills are not offered. Use skill_use with an "
        "id to load the full procedure; normal tool approvals still apply."
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "The current goal or problem"},
            "scope": {"type": "string", "description": "Optional global/project scope"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20},
        },
        "required": ["query"],
    }

    async def run(self, args: dict[str, Any]) -> str:
        query = " ".join(str(args.get("query", "")).split())
        if not query:
            return "Error: empty query"
        scope_arg: Optional[str] = args.get("scope")
        scope = " ".join(str(scope_arg).split()) if scope_arg else None
        try:
            limit = int(args.get("limit", 5))
            found = await skill_service.search_skills(
                query, scope=scope, active_only=True, limit=limit)
        except ValueError as exc:
            return f"Error: {exc}"
        if not found:
            return f"No active skills matching {query!r}"
        return "\n".join(_summary(skill) for skill in found)


class SkillUseTool(Tool):
    name = "skill_use"
    description = (
        "Load an active, validated skill by id. This returns a declarative runbook; "
        "it does not replay recorded arguments or execute tools automatically. "
        "Adapt every step to the current task and follow normal approval rules."
    )
    parameters = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "Active skill id shown in brackets"},
        },
        "required": ["id"],
    }

    async def run(self, args: dict[str, Any]) -> str:
        skill_id = str(args.get("id", "")).strip().strip("[]")
        if not skill_id:
            return "Error: empty id"
        try:
            skill = await skill_service.use_skill(skill_id)
        except ValueError as exc:
            return f"Error: {exc}"
        lines = [
            f"Active skill [{skill['id']}] {skill['name']} — version {skill['current_version']}",
            f"Trigger: {skill['trigger_text']}", "Procedure:",
        ]
        for step in skill["procedure"]:
            lines.append(
                f"{step.get('step', '?')}. [{step.get('tool', '')}] {step.get('instruction', '')}")
        lines.append("Verification:")
        lines.extend(f"- {item}" for item in skill["verification"])
        lines.append(
            "Use fresh inputs and follow all ordinary tool approval and sandbox rules. "
            "After verification, call skill_report with the real success or failure outcome."
        )
        return "\n".join(lines)


class SkillReportTool(Tool):
    name = "skill_report"
    description = (
        "After using a skill, report its verified real-world outcome as success "
        "or failure. Success requires the current goal and verification steps to "
        "pass; failure needs an honest short note. Two consecutive failures retire "
        "the skill from use. Never report success merely because a tool returned."
    )
    parameters = {
        "type": "object",
        "properties": {
            "skill_id": {"type": "string", "description": "The skill id that was used"},
            "outcome": {"type": "string", "enum": ["success", "failure"]},
            "note": {"type": "string", "description": "Short verified result or failure evidence"},
        },
        "required": ["skill_id", "outcome"],
    }

    async def run(self, args: dict[str, Any]) -> str:
        skill_id = str(args.get("skill_id", "")).strip().strip("[]")
        if not skill_id:
            return "Error: empty skill_id"
        context = current_run_context()
        try:
            skill = await skill_service.report_skill_outcome(
                skill_id, args.get("outcome", ""), args.get("note", ""),
                conversation_id=context.get("conversation_id"), run_id=context.get("run_id"))
        except ValueError as exc:
            return f"Error: {exc}"
        return (
            f"Recorded {skill['last_outcome']} for skill [{skill_id}] "
            f"v{skill['current_version']}. Lifetime: {skill['success_count']} succeeded, "
            f"{skill['failure_count']} failed. Status: {skill['status']}."
        )


async def skill_prompt_block(query: str = "", scope: Optional[str] = None) -> str:
    """Offer only compact active-skill summaries; skill_use loads the procedure."""
    if not " ".join(query.split()):
        return ""
    found = await skill_service.search_skills(
        query, scope=scope, active_only=True, limit=2)
    if not found:
        return ""
    return (
        "Relevant active skills reviewed by the user. Use skill_use to load a full "
        "runbook only when it applies; these are guidance, not authorization:\n"
        + "\n".join(_summary(skill) for skill in found)
    )

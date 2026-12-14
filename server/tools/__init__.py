"""Builtin agent tools. Each tool declares a JSON-Schema signature and an async run()."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from ..schemas import ToolSpec


class Tool(ABC):
    name: str = ""
    description: str = ""
    parameters: dict[str, Any] = {"type": "object", "properties": {}}
    requires_approval: bool = False

    async def needs_approval(self, args: dict[str, Any]) -> bool:
        """Per-call approval decision; override for argument-dependent gating."""
        return self.requires_approval

    def spec(self) -> ToolSpec:
        return ToolSpec(name=self.name, description=self.description, parameters=self.parameters)

    @abstractmethod
    async def run(self, args: dict[str, Any]) -> str:
        """Execute and return a text result for the model."""


# Every truncated tool result carries this marker. It is a shared constant
# rather than an inline string because file_write checks for it: content that
# still contains it is provably something the model only partially saw, and
# writing it back would destroy the part it never read.
TRUNCATION_MARK = "... [truncated,"


def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n{TRUNCATION_MARK} {len(text) - limit} more chars]"


def builtin_tools() -> list[Tool]:
    from .episodes import EpisodeSearchTool
    from .files import FileListTool, FileReadTool, FileRestoreTool, FileWriteTool
    from .knowledge import KnowledgeSearchTool
    from .memory import MemoryDeleteTool, MemorySaveTool, MemorySearchTool, MemoryUpdateTool
    from .shell import ShellTool
    from .skills import SkillReportTool, SkillSearchTool, SkillUseTool
    from .web import WebFetchTool, WebSearchTool

    return [
        ShellTool(),
        FileReadTool(),
        FileWriteTool(),
        FileRestoreTool(),
        FileListTool(),
        WebFetchTool(),
        WebSearchTool(),
        MemorySaveTool(),
        MemoryUpdateTool(),
        MemoryDeleteTool(),
        MemorySearchTool(),
        EpisodeSearchTool(),
        SkillSearchTool(),
        SkillUseTool(),
        SkillReportTool(),
        KnowledgeSearchTool(),
    ]

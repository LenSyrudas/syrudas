from fastapi import APIRouter

from . import (
    approvals, arena, attachments, chat, conversations, cookbook, documents,
    episodes, hardware, knowledge, loader, mcp, memories, providers, runs, settings,
    skills, swarm,
)
from . import orchestrator

api_router = APIRouter(prefix="/api")
api_router.include_router(conversations.router)
api_router.include_router(providers.router)
api_router.include_router(mcp.router)
api_router.include_router(approvals.router)
api_router.include_router(attachments.router)
api_router.include_router(settings.router)
api_router.include_router(memories.router)
api_router.include_router(episodes.router)
api_router.include_router(skills.router)
api_router.include_router(knowledge.router)
api_router.include_router(loader.router)
api_router.include_router(arena.router)
api_router.include_router(documents.router)
api_router.include_router(hardware.router)
api_router.include_router(cookbook.router)
api_router.include_router(chat.router)
api_router.include_router(runs.router)
api_router.include_router(swarm.router)
api_router.include_router(orchestrator.router)

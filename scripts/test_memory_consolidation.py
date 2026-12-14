r"""Offline tests for episode -> durable lesson consolidation.

Run: .venv\Scripts\python.exe scripts\test_memory_consolidation.py
"""
import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="syrudas-consolidate-"))

from server import db  # noqa: E402
db.DB_PATH = TMP / "test.db"

from server import consolidation, episodes  # noqa: E402

TOOLS = [{"name": "file_read", "ok": True}, {"name": "shell", "ok": True}]
CONVERSATIONS: dict[str, str] = {}


async def resolve_conversation(label: str) -> str:
    if label not in CONVERSATIONS:
        conv = await db.create_conversation("inst", "fake-model", True)
        CONVERSATIONS[label] = conv["id"]
    return CONVERSATIONS[label]


async def add_episode(run_id, conversation, goal, *, scope="global",
                      partial=False):
    actions = TOOLS if not partial else [
        {"name": "file_read", "ok": True},
        {"name": "shell", "ok": False, "error": "boom"},
    ]
    fields = episodes.distill_run(
        run_id=run_id, conversation_id=await resolve_conversation(conversation),
        goal=goal, model="fake", actions=actions, final_response="done",
        stop_reason="complete", steps=1, duration_ms=1, scope=scope)
    return await db.add_episode(fields)


async def reset():
    CONVERSATIONS.clear()
    await db.clear_memories()
    await db.clear_episodes()


async def test_repeated_success_becomes_a_durable_lesson():
    await reset()
    first = await add_episode("run-a", "conv-a", "Deploy the docker container")
    second = await add_episode("run-b", "conv-b", "Deploy docker container safely")
    result = await consolidation.consolidate_episodes()
    assert result["created"] == 1, result
    assert result["existing"] == 0 and result["skipped"] == 0, result
    memories = await db.list_memories(active_only=True)
    assert len(memories) == 1
    lesson = memories[0]
    assert lesson["kind"] == "lesson" and lesson["source_type"] == "episode"
    assert "file_read -> shell" in lesson["content"]
    assert "deploy" in lesson["content"].casefold()
    assert lesson["confidence"] > 0.5
    assert set(lesson["source_id"].split(",")) == {first["id"], second["id"]}

    again = await consolidation.consolidate_episodes()
    assert again["created"] == 0 and again["existing"] == 1, again
    assert await db.count_memories() == 1
    print("consolidation: repeated success -> one durable lesson, idempotent OK")


async def test_same_conversation_is_not_independent_evidence():
    await reset()
    await add_episode("run-c1", "conv-c", "Deploy the docker container")
    await add_episode("run-c2", "conv-c", "Deploy docker again")
    result = await consolidation.consolidate_episodes()
    assert result["created"] == 0 and result["skipped"] == 1, result
    assert await db.count_memories() == 0
    print("consolidation: two runs in one conversation do not qualify OK")


async def test_unrelated_goals_do_not_share_a_lesson():
    await reset()
    await add_episode("run-d1", "conv-d1", "Deploy the docker container")
    await add_episode("run-d2", "conv-d2", "Bake sourdough bread")
    result = await consolidation.consolidate_episodes()
    assert result["created"] == 0, result
    assert await db.count_memories() == 0
    print("consolidation: same tools but unrelated goals are not merged OK")


async def test_partial_runs_are_not_success_evidence():
    await reset()
    await add_episode("run-e1", "conv-e1", "Deploy the docker container")
    await add_episode("run-e2", "conv-e2", "Deploy docker container", partial=True)
    result = await consolidation.consolidate_episodes()
    assert result["created"] == 0, result
    assert await db.count_memories() == 0
    print("consolidation: partial/failed runs do not become lessons OK")


async def test_repeated_failure_becomes_an_avoid_lesson():
    await reset()
    await add_episode("run-i1", "conv-i1", "Deploy the docker container",
                      partial=True)
    await add_episode("run-i2", "conv-i2", "Deploy docker container safely",
                      partial=True)
    result = await consolidation.consolidate_episodes()
    assert result["created"] == 1 and result["created_failure"] == 1, result
    assert result["created_success"] == 0, result
    lesson = (await db.list_memories(active_only=True))[0]
    assert "Tool shell failed repeatedly" in lesson["content"], lesson
    assert "docker" in lesson["content"].casefold()
    print("consolidation: repeated failure -> avoid lesson OK")


async def test_automatic_consolidation_at_threshold():
    await reset()
    episodes._last_auto_consolidate_count = 0
    old = episodes.MEMORY_AUTO_CONSOLIDATE_EVERY
    episodes.MEMORY_AUTO_CONSOLIDATE_EVERY = 2
    try:
        first = await resolve_conversation("auto-1")
        await episodes.record_run(
            run_id="auto-run-1", conversation_id=first,
            goal="Deploy the docker container", model="fake",
            actions=TOOLS, final_response="done", stop_reason="complete",
            steps=1, duration_ms=1)
        assert await db.count_memories() == 0, \
            "one episode is below the automatic threshold"
        second = await resolve_conversation("auto-2")
        await episodes.record_run(
            run_id="auto-run-2", conversation_id=second,
            goal="Deploy docker container safely", model="fake",
            actions=TOOLS, final_response="done", stop_reason="complete",
            steps=1, duration_ms=1)
        assert await db.count_memories() == 1, \
            "the second episode triggers the automatic consolidation pass"
    finally:
        episodes.MEMORY_AUTO_CONSOLIDATE_EVERY = old
        episodes._last_auto_consolidate_count = 0
    print("consolidation: automatic pass runs at the episode threshold OK")


async def test_scope_is_preserved_and_filtered():
    await reset()
    await add_episode("run-f1", "conv-f1", "Deploy the docker container",
                      scope="project-x")
    await add_episode("run-f2", "conv-f2", "Deploy docker container safely",
                      scope="project-x")
    result = await consolidation.consolidate_episodes(scope="project-x")
    assert result["created"] == 1, result
    lesson = (await db.list_memories(active_only=True))[0]
    assert lesson["scope"] == "project-x"
    other = await consolidation.consolidate_episodes(scope="other")
    assert other["created"] == 0 and other["episodes"] == 0, other
    print("consolidation: named scope is preserved and filtered OK")


async def test_dry_run_writes_nothing():
    await reset()
    await add_episode("run-g1", "conv-g1", "Deploy the docker container")
    await add_episode("run-g2", "conv-g2", "Deploy docker container safely")
    preview = await consolidation.consolidate_episodes(dry_run=True)
    assert preview["created"] == 1 and preview["dry_run"] is True, preview
    assert await db.count_memories() == 0
    real = await consolidation.consolidate_episodes()
    assert real["created"] == 1
    print("consolidation: dry run reports without writing OK")


async def test_user_correction_is_not_recreated():
    await reset()
    await add_episode("run-h1", "conv-h1", "Deploy the docker container")
    await add_episode("run-h2", "conv-h2", "Deploy docker container safely")
    await consolidation.consolidate_episodes()
    original = (await db.list_memories(active_only=True))[0]
    from server import memory
    await memory.correct_memory(
        original["id"], "Use the project deploy script, not shell.")
    result = await consolidation.consolidate_episodes()
    assert result["created"] == 0 and result["existing"] == 1, result
    active = await db.list_memories(active_only=True)
    assert len(active) == 1 and active[0]["content"].startswith("Use the project")
    print("consolidation: a user correction is not recreated from old episodes OK")


async def test_route():
    from starlette.testclient import TestClient
    from server.main import app

    client = TestClient(app)
    local = {"Host": "127.0.0.1:8040"}
    response = client.post("/api/memories/consolidate", headers=local,
                           json={"dry_run": True})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["dry_run"] is True and body["created"] == 1, body
    assert client.post("/api/memories/consolidate", headers=local,
                       json={"min_conversations": "many"}).status_code == 422
    print("route: POST /api/memories/consolidate returns a preview OK")


async def main():
    try:
        await test_repeated_success_becomes_a_durable_lesson()
        await test_same_conversation_is_not_independent_evidence()
        await test_unrelated_goals_do_not_share_a_lesson()
        await test_partial_runs_are_not_success_evidence()
        await test_repeated_failure_becomes_an_avoid_lesson()
        await test_automatic_consolidation_at_threshold()
        await test_scope_is_preserved_and_filtered()
        await test_dry_run_writes_nothing()
        await test_user_correction_is_not_recreated()
        # Leave one eligible pair for the REST suite, then close the shared
        # aiosqlite connection before TestClient drives its own event loop.
        await reset()
        await add_episode("run-route-1", "conv-route-1", "Deploy the docker container")
        await add_episode("run-route-2", "conv-route-2", "Deploy docker container safely")
        await db.close_db()
        await test_route()
        print("\nALL MEMORY CONSOLIDATION TESTS PASSED")
    finally:
        await db.close_db()


if __name__ == "__main__":
    asyncio.run(main())

r"""Offline tests for reviewed, versioned procedural memory.

Run: .venv\Scripts\python.exe scripts\test_procedural_memory.py
"""
import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="syrudas-skills-"))

from server import db, episodes, memory, skills  # noqa: E402
db.DB_PATH = TMP / "test.db"

from server.tools.context import set_run_context  # noqa: E402
from server.tools.skills import (  # noqa: E402
    SkillReportTool, SkillSearchTool, SkillUseTool, skill_prompt_block,
)


async def conversation(goal):
    conv = await db.create_conversation("inst", "fake-model", True)
    await db.add_message(conv["id"], "user", goal)
    return conv


async def successful_run(conv, run_id, goal, tool_names=("file_read", "shell"), scope="global"):
    return await episodes.record_run(
        run_id=run_id, conversation_id=conv["id"], goal=goal, model="fake", scope=scope,
        actions=[{"name": name, "ok": True} for name in tool_names],
        final_response="Verified successfully.", stop_reason="complete",
        steps=len(tool_names) + 1, duration_ms=10)


async def test_candidate_discovery():
    await db.clear_skills()
    await db.clear_episodes()
    first = await conversation("Repair Windows build")
    await successful_run(first, "run-1", "Repair Windows build")
    assert await db.list_skills() == [], "one successful run is not enough evidence"

    # Repetition inside the same conversation is not independent evidence.
    await successful_run(first, "run-1b", "Repair Windows build")
    assert await db.list_skills() == []

    second = await conversation("Fix Windows build")
    await successful_run(second, "run-2", "Fix Windows build")
    found = await db.list_skills()
    assert len(found) == 1, found
    skill = found[0]
    assert skill["status"] == "candidate" and skill["current_version"] == 1
    assert skill["signature"] == "file_read->shell"
    assert len(skill["source_episode_ids"]) == 2
    assert [step["tool"] for step in skill["procedure"]] == ["file_read", "shell"]
    assert len(skill["verification"]) == 3

    # A third matching run adds independent evidence but never duplicates the
    # skill. A still-inactive candidate consolidates that evidence into a new
    # immutable candidate version; active/disabled skills are never rewritten.
    third = await conversation("Windows build maintenance")
    await successful_run(third, "run-3", "Windows build maintenance")
    assert len(await db.list_skills()) == 1
    versions = await db.list_skill_versions(skill["id"])
    assert [item["version"] for item in versions] == [2, 1], versions
    assert versions[1]["procedure"] == versions[0]["procedure"]
    assert len(versions[0]["source_episode_ids"]) == 3
    current = await db.get_skill(skill["id"])
    assert current is not None
    assert current["status"] == "candidate" and current["last_test_status"] is None
    print("discovery: repeated independent success creates exactly one inactive candidate OK")


async def test_related_goal_and_success_requirements():
    await db.clear_skills()
    await db.clear_episodes()
    first = await conversation("Bake chocolate cake")
    second = await conversation("Repair network adapter")
    await successful_run(first, "unrelated-1", "Bake chocolate cake", ("web_search",))
    await successful_run(second, "unrelated-2", "Repair network adapter", ("web_search",))
    assert await db.list_skills() == [], "same tools without a shared goal must not become a skill"

    # Partial/failed runs never contribute to a procedural success signature.
    await db.clear_episodes()
    conv = await conversation("Repair Windows build")
    await episodes.record_run(
        run_id="partial-skill", conversation_id=conv["id"], goal="Repair Windows build",
        model="fake", actions=[{"name": "file_read", "ok": True},
                               {"name": "shell", "ok": False, "error": "failed"}],
        final_response="partial", stop_reason="complete", steps=2, duration_ms=1)
    assert skills.successful_signature((await db.list_episodes())[0]) is None
    assert await db.list_skills() == []
    print("discovery: related-goal and successful-outcome requirements OK")


async def test_validation_activation_use_and_rollback():
    await db.clear_skills()
    await db.clear_episodes()
    first = await conversation("Repair Windows build")
    second = await conversation("Fix Windows build")
    await successful_run(first, "lifecycle-1", "Repair Windows build")
    await successful_run(second, "lifecycle-2", "Fix Windows build")
    skill = (await db.list_skills())[0]

    assert await skills.search_skills("Windows build") == [], "candidates are not agent-visible"
    try:
        await skills.use_skill(skill["id"])
        raise AssertionError("candidate skill must not be usable")
    except ValueError as exc:
        assert "active" in str(exc)

    failed = await skills.test_skill(skill["id"], {"file_read"})
    assert not failed["passed"] and "unavailable tool 'shell'" in failed["errors"][0]
    try:
        await skills.activate_skill(skill["id"])
        raise AssertionError("failed validation must block activation")
    except ValueError as exc:
        assert "test" in str(exc)

    passed = await skills.test_skill(skill["id"], {"file_read", "shell"})
    assert passed["passed"]
    skill = await skills.activate_skill(skill["id"])
    assert skill["status"] == "active" and skill["last_test_status"] == "passed"

    found = await skills.search_skills("Windows build")
    assert [item["id"] for item in found] == [skill["id"]]
    block = await skill_prompt_block("Fix another Windows build")
    assert skill["id"] in block and "skill_use" in block
    assert "Do not reuse earlier arguments" not in block, "prompt offers summaries, not full runbooks"

    search_result = await SkillSearchTool().run({"query": "Windows build"})
    assert skill["id"] in search_result
    use_result = await SkillUseTool().run({"id": skill["id"]})
    assert "Procedure:" in use_result and "file_read" in use_result
    assert "ordinary tool approval" in use_result
    used = await db.get_skill(skill["id"])
    assert used["use_count"] == 1 and used["last_used_at"]

    await skills.test_skill(skill["id"], {"file_read"})
    assert await skills.search_skills("Windows build") == [], \
        "an active skill that fails revalidation must leave agent recall immediately"
    await skills.test_skill(skill["id"], {"file_read", "shell"})
    assert await skills.search_skills("Windows build")

    restored = await skills.rollback_skill(skill["id"], 1)
    assert restored["current_version"] == 2 and restored["status"] == "candidate"
    assert restored["last_test_status"] is None
    assert await skills.search_skills("Windows build") == [], "rollback requires fresh review"
    history = await db.list_skill_versions(skill["id"])
    assert [item["version"] for item in history] == [2, 1]
    assert history[1]["procedure"] == history[0]["procedure"]
    await skills.test_skill(skill["id"], {"file_read", "shell"})
    assert (await skills.activate_skill(skill["id"]))["status"] == "active"
    print("lifecycle: validation, activation, active-only recall, guided use, and rollback OK")


async def test_outcome_feedback_consolidation_and_privacy():
    await db.clear_skills()
    await db.clear_episodes()
    first = await conversation("Repair Windows build")
    second = await conversation("Fix Windows build")
    await successful_run(first, "feedback-discovery-1", "Repair Windows build")
    await successful_run(second, "feedback-discovery-2", "Fix Windows build")
    skill = (await db.list_skills())[0]
    await skills.test_skill(skill["id"], {"file_read", "shell"})
    await skills.activate_skill(skill["id"])

    rejected = await SkillReportTool().run({
        "skill_id": skill["id"], "outcome": "success", "note": "not actually used"})
    assert rejected.startswith("Error:") and "use the skill" in rejected
    assert "Procedure:" in await SkillUseTool().run({"id": skill["id"]})

    async def report(conv, run_id, outcome, note):
        set_run_context(conv["id"], run_id)
        result = await SkillReportTool().run({
            "skill_id": skill["id"], "outcome": outcome, "note": note})
        assert result.startswith(f"Recorded {outcome}"), result
        return await db.get_skill(skill["id"])

    current = await report(first, "feedback-run-1", "success", "build and tests passed")
    assert (current["success_count"], current["failure_count"],
            current["consecutive_failures"]) == (1, 0, 0)
    assert current["last_outcome"] == "success" and current["last_outcome_at"]

    current = await report(first, "feedback-run-2", "failure", "compiler unavailable")
    assert (current["success_count"], current["failure_count"],
            current["consecutive_failures"]) == (1, 1, 1)
    assert current["status"] == "active"
    current = await report(second, "feedback-run-3", "success", "repair verified")
    assert current["consecutive_failures"] == 0, "a success resets the current streak"
    current = await report(first, "feedback-run-4", "failure", "tests still fail")
    assert current["consecutive_failures"] == 1 and current["status"] == "active"
    current = await report(second, "feedback-run-5", "failure", "second verification failed")
    assert (current["success_count"], current["failure_count"],
            current["consecutive_failures"]) == (2, 3, 2)
    assert current["status"] == "retired"
    assert await skills.search_skills("Windows build") == []
    assert "Error:" in await SkillUseTool().run({"id": skill["id"]})

    history = await db.list_skill_outcomes(skill["id"])
    assert len(history) == 5
    latest = history[0]
    assert latest["version"] == 1 and latest["note"] == "second verification failed"
    assert latest["conversation_id"] == second["id"] and latest["run_id"] == "feedback-run-5"
    assert all(row["conversation_id"] and row["run_id"] for row in history)

    consolidated = await skills.consolidate_skills()
    assert consolidated == {
        "skills": 1, "active": 0, "candidates": 0, "retired": 1, "outcomes": 5}

    # Conversation deletion removes its private notes and rebuilds totals. Even
    # though fewer than two failures remain, a retired skill never self-activates.
    await db.delete_conversation(first["id"])
    history = await db.list_skill_outcomes(skill["id"])
    assert len(history) == 2
    assert all(row["conversation_id"] == second["id"] for row in history)
    assert all(row["note"] not in {"build and tests passed", "compiler unavailable",
                                   "tests still fail"} for row in history)
    current = await db.get_skill(skill["id"])
    assert (current["success_count"], current["failure_count"],
            current["consecutive_failures"]) == (1, 1, 1)
    assert current["status"] == "retired"
    assert (await skills.consolidate_skills())["outcomes"] == 2

    # Human review can restore a retired skill; it is never automatic.
    assert (await skills.test_skill(skill["id"], {"file_read", "shell"}))["passed"]
    current = await skills.activate_skill(skill["id"])
    assert current["status"] == "active"
    assert await skills.search_skills("Windows build")

    # A restored historical version is a new candidate with a fresh current
    # streak, while retained outcomes still contribute to lifetime totals.
    current = await skills.rollback_skill(skill["id"], 1)
    assert current["current_version"] == 2 and current["status"] == "candidate"
    assert current["consecutive_failures"] == 0 and current["last_outcome"] is None
    assert (current["success_count"], current["failure_count"]) == (1, 1)
    consolidated = await skills.consolidate_skills()
    assert consolidated["candidates"] == 1 and consolidated["retired"] == 0
    current = await db.get_skill(skill["id"])
    assert current["consecutive_failures"] == 0 and current["status"] == "candidate"
    print("feedback: verified outcomes, retirement, consolidation, privacy, and review OK")


class FakeEmbedder:
    async def embed(self, model, texts):
        vectors = []
        for text in texts:
            lowered = text.casefold()
            if any(word in lowered for word in ("container", "deployment", "rollout")):
                vectors.append([1.0, 0.0])
            else:
                vectors.append([0.0, 1.0])
        return vectors


async def test_semantic_skill_recall():
    await db.clear_skills()
    fields = {
        "slug": "release-rollout", "name": "Release workflow",
        "trigger_text": "Use for a production rollout", "scope": "global",
        "procedure": [{"step": 1, "tool": "shell", "instruction": "Verify the release"}],
        "verification": ["Confirm the release is healthy"],
        "source_episode_ids": [], "signature": "shell",
    }
    release = await db.create_skill(fields)
    other = await db.create_skill({
        **fields, "slug": "tea-selection", "name": "Tea selection",
        "trigger_text": "Choose a pleasant tea", "procedure": [
            {"step": 1, "tool": "web_search", "instruction": "Compare teas"}],
        "signature": "web_search",
    })
    for skill in (release, other):
        await skills.test_skill(skill["id"], {"shell", "web_search"})
        await skills.activate_skill(skill["id"])

    original = memory.get_memory_embedder

    async def resolver():
        return FakeEmbedder(), "fake-embed", "fake/fake-embed"

    memory.get_memory_embedder = resolver
    try:
        # No lexical overlap: the release skill is recalled by meaning alone.
        found = await skills.search_skills("container deployment")
        assert [item["id"] for item in found] == [release["id"]], found
        assert found[0]["semantic_score"] == 1.0
        version = await db.get_skill_version(release["id"], 1)
        assert version["trigger_text"] == release["trigger_text"]
        raw = await db.get_skill(release["id"], include_embedding=True)
        assert raw["embedding"] and raw["embedding_model"] == "fake/fake-embed"
    finally:
        memory.get_memory_embedder = original
    print("semantic recall: active skill vectors indexed and ranked without lexical overlap OK")


async def prepare_route_skill():
    await db.clear_skills()
    await db.clear_episodes()
    first = await conversation("Repair Windows build")
    second = await conversation("Fix Windows build")
    await successful_run(first, "route-1", "Repair Windows build")
    await successful_run(second, "route-2", "Fix Windows build")
    return (await db.list_skills())[0]


def test_routes():
    from starlette.testclient import TestClient
    from server.main import app

    client = TestClient(app)
    local = {"Host": "127.0.0.1:8040"}
    response = client.get("/api/skills", headers=local)
    assert response.status_code == 200 and len(response.json()) == 1
    skill = response.json()[0]
    assert "embedding" not in skill and skill["procedure"]
    outcomes = client.get(f"/api/skills/{skill['id']}/outcomes", headers=local)
    assert outcomes.status_code == 200 and outcomes.json() == []
    assert client.get("/api/skills/missing/outcomes", headers=local).status_code == 404
    consolidated = client.post("/api/skills/consolidate", headers=local)
    assert consolidated.status_code == 200
    assert consolidated.json() == {
        "skills": 1, "active": 0, "candidates": 1, "retired": 0, "outcomes": 0}

    assert client.post(f"/api/skills/{skill['id']}/activate", headers=local).status_code == 409
    tested = client.post(f"/api/skills/{skill['id']}/test", headers=local)
    assert tested.status_code == 200 and tested.json()["passed"], tested.text
    activated = client.post(f"/api/skills/{skill['id']}/activate", headers=local)
    assert activated.status_code == 200 and activated.json()["status"] == "active"
    disabled = client.post(f"/api/skills/{skill['id']}/disable", headers=local)
    assert disabled.status_code == 200 and disabled.json()["status"] == "disabled"
    assert client.post(f"/api/skills/{skill['id']}/activate", headers=local).status_code == 200

    versions = client.get(f"/api/skills/{skill['id']}/versions", headers=local).json()
    assert len(versions) == 1
    restored = client.post(f"/api/skills/{skill['id']}/rollback/1", headers=local)
    assert restored.status_code == 200 and restored.json()["current_version"] == 2
    assert restored.json()["status"] == "candidate"
    assert len(client.get(f"/api/skills/{skill['id']}/versions", headers=local).json()) == 2
    assert client.delete(f"/api/skills/{skill['id']}", headers=local).status_code == 200
    assert client.delete(f"/api/skills/{skill['id']}", headers=local).status_code == 404
    assert client.delete("/api/skills", headers=local).json() == {"deleted": 0}
    print("routes: outcomes/consolidation and review/test/activation lifecycle OK")


async def main():
    try:
        await test_candidate_discovery()
        await test_related_goal_and_success_requirements()
        await test_validation_activation_use_and_rollback()
        await test_outcome_feedback_consolidation_and_privacy()
        await test_semantic_skill_recall()
        await prepare_route_skill()
        await db.close_db()
        test_routes()
        print("\nALL PROCEDURAL MEMORY TESTS PASSED")
    finally:
        await db.close_db()


if __name__ == "__main__":
    asyncio.run(main())

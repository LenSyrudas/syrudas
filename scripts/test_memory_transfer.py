r"""Offline tests for memory export/import.

Run: .venv\Scripts\python.exe scripts\test_memory_transfer.py
"""
import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="syrudas-transfer-"))

from server import db  # noqa: E402
db.DB_PATH = TMP / "test.db"

from server import memory  # noqa: E402


async def main():
    try:
        await db.clear_memories()
        await memory.save_memory(
            "I prefer metric units.", source_type="user", kind="preference",
            scope="global", importance=0.8)
        project = await memory.save_memory(
            "Deploy uses the staging cluster.", source_type="agent", kind="fact",
            scope="project-x", confidence=0.7, importance=0.6)
        await memory.correct_memory(
            project["id"], "Deploy uses the production cluster.",
            source_type="user", kind="fact", scope="project-x")
        await db.close_db()

        from starlette.testclient import TestClient
        from server.main import app

        client = TestClient(app)
        local = {"Host": "127.0.0.1:8040"}

        exported = client.get("/api/memories/export", headers=local)
        assert exported.status_code == 200, exported.text
        assert "attachment" in exported.headers["content-disposition"]
        payload = exported.json()
        assert payload["format"] == "syrudas-memories", payload
        assert payload["version"] == 1
        assert len(payload["memories"]) == 3, payload
        statuses = [item["status"] for item in payload["memories"]]
        assert statuses.count("active") == 2 and statuses.count("superseded") == 1

        cleared = client.delete("/api/memories", headers=local)
        assert cleared.json()["deleted"] == 3, cleared.text

        imported = client.post("/api/memories/import", headers=local,
                               json={"memories": payload["memories"]})
        assert imported.status_code == 200, imported.text
        body = imported.json()
        assert body["imported"] == 2 and body["skipped"] == 1, body
        assert body["invalid"] == [], body

        rows = client.get("/api/memories", headers=local).json()
        active = [row for row in rows if row["status"] == "active"]
        assert len(active) == 2, active
        by_content = {row["content"]: row for row in active}
        metric = by_content["I prefer metric units."]
        assert metric["kind"] == "preference" and metric["importance"] == 0.8
        deploy = by_content["Deploy uses the production cluster."]
        assert deploy["scope"] == "project-x"
        assert all(row["source_type"] == "import" for row in active)

        again = client.post("/api/memories/import", headers=local,
                            json={"memories": payload["memories"]})
        assert again.json()["imported"] == 0, again.json()
        assert again.json()["skipped"] == 3, again.json()

        bad = client.post("/api/memories/import", headers=local, json={
            "memories": [
                {"content": "   "},
                {"content": "x" * 501},
                {"content": "Valid content", "kind": "not-a-kind"},
            ],
        })
        assert bad.status_code == 200, bad.text
        assert len(bad.json()["invalid"]) == 3, bad.json()

        print("export: all rows, format, version, and attachment header OK")
        print("import: active-only, metadata preserved, idempotent, invalid reported OK")
        print("\nALL MEMORY TRANSFER TESTS PASSED")
    finally:
        await db.close_db()


if __name__ == "__main__":
    asyncio.run(main())

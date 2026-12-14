"""Schema migrations must work for any table, and refuse what they can't handle.

The previous mechanism read `PRAGMA table_info(messages)` and nothing else, so
it could only ever add a column to one table. The first column added to
conversations, documents, memories or settings would have shipped a build that
raised on every existing install and worked perfectly on the developer's own
machine - invisible to the author, certain for everyone upgrading.

Run: .venv\\Scripts\\python.exe scripts\\test_migrations.py
"""
import asyncio
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import db  # noqa: E402


def fresh_dir() -> Path:
    return Path(tempfile.mkdtemp(prefix="syrudas-migrate-"))


async def open_at(path: Path):
    """Point the module at a database and open it, running migrations."""
    await db.close_db()
    db.DB_PATH = path
    return await db.get_db()


def version_of(path: Path) -> int:
    con = sqlite3.connect(path)
    try:
        return con.execute("PRAGMA user_version").fetchone()[0]
    finally:
        con.close()


def legacy_db(path: Path) -> None:
    """A database as an older build left it: no token columns, version 0."""
    con = sqlite3.connect(path)
    try:
        con.executescript("""
            CREATE TABLE conversations (
                id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT 'New chat',
                provider_id TEXT, model TEXT,
                agent_mode INTEGER NOT NULL DEFAULT 0,
                system_prompt TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE messages (
                id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL,
                role TEXT NOT NULL, content TEXT NOT NULL DEFAULT '',
                tool_calls TEXT, tool_call_id TEXT, created_at TEXT NOT NULL);
            INSERT INTO conversations VALUES
                ('c1','irreplaceable','p','m',0,'','2026-01-01','2026-01-01');
            INSERT INTO messages VALUES ('m1','c1','user','keep me',NULL,NULL,'2026-01-01');
        """)
        con.commit()
    finally:
        con.close()


# --- tests ---

async def test_fresh_database_is_stamped():
    path = fresh_dir() / "new.db"
    await open_at(path)
    await db.close_db()

    assert version_of(path) == db.SCHEMA_VERSION, \
        f"a new database should open at v{db.SCHEMA_VERSION}, got v{version_of(path)}"
    assert not list(path.parent.glob("*pre-v*")), \
        "nothing existed to back up, so no backup should have been written"
    print(f"fresh database: opened and stamped at v{db.SCHEMA_VERSION}, no backup OK")


async def test_legacy_database_is_migrated_and_backed_up():
    d = fresh_dir()
    path = d / "syrudas.db"
    legacy_db(path)
    assert version_of(path) == 0

    conn = await open_at(path)
    cols = {r["name"] for r in await conn.execute_fetchall("PRAGMA table_info(messages)")}
    conv_cols = {r["name"] for r in
                 await conn.execute_fetchall("PRAGMA table_info(conversations)")}
    convs = await db.list_conversations()
    await db.close_db()

    assert {"input_tokens", "output_tokens"} <= cols, f"columns not added: {cols}"
    assert "auto_approved" in cols, f"messages not migrated: {cols}"
    assert "attachments" in cols, f"messages not migrated: {cols}"
    assert "auto_approve" in conv_cols, f"conversations not migrated: {conv_cols}"
    assert version_of(path) == db.SCHEMA_VERSION
    assert [c["title"] for c in convs] == ["irreplaceable"], "existing data was lost"
    backups = list(d.glob("*pre-v0*"))
    assert backups, "a database with data in it must be copied before migrating"
    assert version_of(backups[0]) == 0, "the backup should be the pre-migration file"
    print(f"legacy database: migrated, data intact, backed up to {backups[0].name} OK")


async def test_v4_memories_gain_brain_metadata_without_data_loss():
    d = fresh_dir()
    path = d / "syrudas.db"
    con = sqlite3.connect(path)
    try:
        con.execute("""
            CREATE TABLE memories (
                id TEXT PRIMARY KEY, content TEXT NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL)
        """)
        con.execute("INSERT INTO memories VALUES ('old','keep this fact','2026-01-01','2026-01-01')")
        con.execute("PRAGMA user_version = 4")
        con.commit()
    finally:
        con.close()

    conn = await open_at(path)
    cols = {r["name"] for r in await conn.execute_fetchall("PRAGMA table_info(memories)")}
    indexes = {r["name"] for r in await conn.execute_fetchall("PRAGMA index_list(memories)")}
    mem = await db.get_memory("old")
    await db.close_db()

    assert {"kind", "scope", "source_type", "confidence", "importance", "status",
            "supersedes_id", "superseded_by_id", "last_used_at", "use_count",
            "embedding", "embedding_model"} <= cols
    assert "idx_memories_recall" in indexes, "the index must be created after adding columns"
    assert mem["content"] == "keep this fact" and mem["status"] == "active"
    assert mem["scope"] == "global" and mem["kind"] == "fact"
    assert version_of(path) == db.SCHEMA_VERSION
    assert list(d.glob("*pre-v4*")), "the real v4 memory upgrade must be backed up"
    print("v4 memories: metadata/index migrated, original fact preserved and active OK")


async def test_v5_database_gains_episodic_store():
    d = fresh_dir()
    path = d / "syrudas.db"
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        con.execute("PRAGMA user_version = 5")
        con.commit()
    finally:
        con.close()

    conn = await open_at(path)
    cols = {r["name"] for r in await conn.execute_fetchall("PRAGMA table_info(episodes)")}
    await db.close_db()
    assert {"run_id", "conversation_id", "goal", "summary", "outcome", "worked",
            "failed", "lesson", "actions", "embedding", "use_count"} <= cols
    assert version_of(path) == db.SCHEMA_VERSION
    assert list(d.glob("*pre-v5*")), "the v5 episode upgrade must preserve a backup"
    print("v5 database: searchable episodic store added with backup OK")


async def test_v6_database_gains_procedural_store():
    d = fresh_dir()
    path = d / "syrudas.db"
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        con.execute("PRAGMA user_version = 6")
        con.commit()
    finally:
        con.close()

    conn = await open_at(path)
    skill_cols = {r["name"] for r in await conn.execute_fetchall("PRAGMA table_info(skills)")}
    version_cols = {
        r["name"] for r in await conn.execute_fetchall("PRAGMA table_info(skill_versions)")}
    await db.close_db()
    assert {"slug", "status", "current_version", "last_test_status"} <= skill_cols
    assert {"skill_id", "version", "procedure", "verification", "signature"} <= version_cols
    assert version_of(path) == db.SCHEMA_VERSION
    assert list(d.glob("*pre-v6*")), "the v6 procedural upgrade must preserve a backup"
    print("v6 database: versioned skill registry added with backup OK")


async def test_v7_skills_gain_outcome_tracking_without_data_loss():
    d = fresh_dir()
    path = d / "syrudas.db"
    con = sqlite3.connect(path)
    try:
        con.executescript("""
            CREATE TABLE skills (
                id TEXT PRIMARY KEY, slug TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
                scope TEXT NOT NULL DEFAULT 'global', status TEXT NOT NULL DEFAULT 'candidate',
                current_version INTEGER NOT NULL DEFAULT 1, use_count INTEGER NOT NULL DEFAULT 0,
                last_used_at TEXT, last_tested_at TEXT, last_test_status TEXT,
                last_test_report TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE skill_versions (
                id TEXT PRIMARY KEY,
                skill_id TEXT NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
                version INTEGER NOT NULL, trigger_text TEXT NOT NULL,
                procedure TEXT NOT NULL, verification TEXT NOT NULL,
                source_episode_ids TEXT NOT NULL DEFAULT '[]', signature TEXT NOT NULL,
                embedding BLOB, embedding_model TEXT, created_at TEXT NOT NULL,
                UNIQUE(skill_id, version));
            INSERT INTO skills VALUES (
                'old-skill','old-workflow','Keep this workflow','global','active',1,3,
                '2026-01-02','2026-01-02','passed',NULL,'2026-01-01','2026-01-02');
            INSERT INTO skill_versions VALUES (
                'old-version','old-skill',1,'Repair the old build','[]','["Verify it"]',
                '[]','shell',NULL,NULL,'2026-01-01');
            PRAGMA user_version = 7;
        """)
        con.commit()
    finally:
        con.close()

    conn = await open_at(path)
    skill_cols = {r["name"] for r in await conn.execute_fetchall("PRAGMA table_info(skills)")}
    outcome_cols = {
        r["name"] for r in await conn.execute_fetchall("PRAGMA table_info(skill_outcomes)")}
    skill = await db.get_skill("old-skill")
    await db.close_db()

    assert {"success_count", "failure_count", "consecutive_failures",
            "last_outcome", "last_outcome_at"} <= skill_cols
    assert {"skill_id", "version", "outcome", "note", "conversation_id",
            "run_id", "created_at"} <= outcome_cols
    assert skill["name"] == "Keep this workflow" and skill["status"] == "active"
    assert skill["use_count"] == 3 and skill["last_test_status"] == "passed"
    assert skill["success_count"] == 0 and skill["failure_count"] == 0
    assert version_of(path) == db.SCHEMA_VERSION
    backups = list(d.glob("*pre-v7*"))
    assert backups and version_of(backups[0]) == 7, "the real v7 upgrade must be backed up"
    print("v7 skills: reliability fields/outcomes added, workflow and backup preserved OK")


async def test_a_current_database_is_left_alone():
    d = fresh_dir()
    path = d / "syrudas.db"
    await open_at(path)
    await db.close_db()
    for f in d.glob("*pre-v*"):
        f.unlink()

    await open_at(path)          # second open, already current
    await db.close_db()

    assert not list(d.glob("*pre-v*")), \
        "reopening an up-to-date database must not migrate or back it up again"
    print("already-current database: no migration, no second backup OK")


async def test_a_future_database_is_refused():
    d = fresh_dir()
    path = d / "syrudas.db"
    await open_at(path)
    await db.close_db()

    con = sqlite3.connect(path)          # as a newer build would leave it
    con.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION + 5}")
    con.commit()
    con.close()

    try:
        await open_at(path)
        raise AssertionError("opening a newer database should have been refused")
    except RuntimeError as exc:
        assert "newer version" in str(exc), exc
        assert str(db.SCHEMA_VERSION) in str(exc), "the error should name what this build knows"
    finally:
        await db.close_db()
    print("future database: refused rather than written over OK")


async def test_a_migration_can_touch_any_table():
    """The actual defect: the old check could only ever see `messages`."""
    d = fresh_dir()
    path = d / "syrudas.db"
    await open_at(path)
    await db.close_db()

    async def add_a_column_to_conversations(conn):
        cols = {r["name"] for r in
                await conn.execute_fetchall("PRAGMA table_info(conversations)")}
        if "pinned" not in cols:
            await conn.execute("ALTER TABLE conversations ADD COLUMN pinned INTEGER")

    # the database is at the current version; the extra migration moves it one
    # further, so the pre-migration backup carries THIS version's number
    before = db.SCHEMA_VERSION
    db.MIGRATIONS.append(add_a_column_to_conversations)
    db.SCHEMA_VERSION = len(db.MIGRATIONS)
    try:
        conn = await open_at(path)
        cols = {r["name"] for r in
                await conn.execute_fetchall("PRAGMA table_info(conversations)")}
        await db.close_db()
        assert "pinned" in cols, \
            "a migration against a table other than `messages` did not run"
        assert version_of(path) == db.SCHEMA_VERSION
        assert list(d.glob(f"*pre-v{before}*")), \
            "an upgrade of existing data must be backed up"
    finally:
        db.MIGRATIONS.pop()
        db.SCHEMA_VERSION = len(db.MIGRATIONS)
    print("a migration on `conversations` runs and stamps - the old check could not OK")


async def main():
    try:
        await test_fresh_database_is_stamped()
        await test_legacy_database_is_migrated_and_backed_up()
        await test_v4_memories_gain_brain_metadata_without_data_loss()
        await test_v5_database_gains_episodic_store()
        await test_v6_database_gains_procedural_store()
        await test_v7_skills_gain_outcome_tracking_without_data_loss()
        await test_a_current_database_is_left_alone()
        await test_a_future_database_is_refused()
        await test_a_migration_can_touch_any_table()
    finally:
        await db.close_db()
    print("\nALL MIGRATION TESTS PASSED")


if __name__ == "__main__":
    asyncio.run(main())

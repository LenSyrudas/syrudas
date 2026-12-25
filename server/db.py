"""SQLite persistence: conversations, messages, provider instances, MCP servers, settings."""
from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import aiosqlite

from .config import DB_PATH

log = logging.getLogger(__name__)

_conn: Optional[aiosqlite.Connection] = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT 'New chat',
    provider_id TEXT,
    model TEXT,
    agent_mode INTEGER NOT NULL DEFAULT 0,
    auto_approve INTEGER NOT NULL DEFAULT 0,
    system_prompt TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    tool_calls TEXT,
    tool_call_id TEXT,
    created_at TEXT NOT NULL,
    input_tokens INTEGER,
    output_tokens INTEGER,
    auto_approved INTEGER,
    attachments TEXT
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, created_at);
CREATE TABLE IF NOT EXISTS provider_instances (
    id TEXT PRIMARY KEY,
    type_id TEXT NOT NULL,
    name TEXT NOT NULL,
    config TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mcp_servers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    command TEXT NOT NULL,
    args TEXT NOT NULL DEFAULT '[]',
    env TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memories (
    id TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'fact',
    scope TEXT NOT NULL DEFAULT 'global',
    source_type TEXT NOT NULL DEFAULT 'user',
    source_id TEXT,
    confidence REAL NOT NULL DEFAULT 1.0,
    importance REAL NOT NULL DEFAULT 0.5,
    status TEXT NOT NULL DEFAULT 'active',
    supersedes_id TEXT,
    superseded_by_id TEXT,
    last_used_at TEXT,
    use_count INTEGER NOT NULL DEFAULT 0,
    embedding BLOB,
    embedding_model TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS episodes (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL UNIQUE,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    goal TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL,
    worked TEXT NOT NULL DEFAULT '',
    failed TEXT NOT NULL DEFAULT '',
    lesson TEXT NOT NULL DEFAULT '',
    actions TEXT NOT NULL DEFAULT '[]',
    scope TEXT NOT NULL DEFAULT 'global',
    model TEXT NOT NULL DEFAULT '',
    steps INTEGER NOT NULL DEFAULT 0,
    tool_count INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    embedding BLOB,
    embedding_model TEXT,
    last_used_at TEXT,
    use_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_episodes_recall ON episodes(outcome, created_at);
CREATE TABLE IF NOT EXISTS skills (
    id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT 'global',
    status TEXT NOT NULL DEFAULT 'candidate',
    current_version INTEGER NOT NULL DEFAULT 1,
    use_count INTEGER NOT NULL DEFAULT 0,
    success_count INTEGER NOT NULL DEFAULT 0,
    failure_count INTEGER NOT NULL DEFAULT 0,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_outcome TEXT,
    last_outcome_at TEXT,
    last_used_at TEXT,
    last_tested_at TEXT,
    last_test_status TEXT,
    last_test_report TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_versions (
    id TEXT PRIMARY KEY,
    skill_id TEXT NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    trigger_text TEXT NOT NULL,
    procedure TEXT NOT NULL,
    verification TEXT NOT NULL,
    source_episode_ids TEXT NOT NULL DEFAULT '[]',
    signature TEXT NOT NULL,
    embedding BLOB,
    embedding_model TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(skill_id, version)
);
CREATE TABLE IF NOT EXISTS skill_outcomes (
    id TEXT PRIMARY KEY,
    skill_id TEXT NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    outcome TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    conversation_id TEXT REFERENCES conversations(id) ON DELETE CASCADE,
    run_id TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_skill_outcomes_skill
    ON skill_outcomes(skill_id, created_at);
CREATE INDEX IF NOT EXISTS idx_skills_recall ON skills(status, scope);
CREATE TABLE IF NOT EXISTS knowledge_sources (
    id TEXT PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'file',
    chars INTEGER NOT NULL,
    chunk_count INTEGER NOT NULL,
    indexed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS knowledge_chunks (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES knowledge_sources(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    content TEXT NOT NULL,
    embedding BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunks_source ON knowledge_chunks(source_id);
CREATE TABLE IF NOT EXISTS arena_results (
    id TEXT PRIMARY KEY,
    model_a TEXT NOT NULL,
    model_b TEXT NOT NULL,
    winner TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT 'Untitled',
    content TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS swarm_runs (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    task TEXT NOT NULL,
    workspace TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'running',
    duration_s REAL,
    events TEXT NOT NULL DEFAULT '',
    error_summary TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id() -> str:
    return uuid.uuid4().hex


async def get_db() -> aiosqlite.Connection:
    global _conn
    if _conn is None:
        # captured before connecting: connecting creates the file, and the
        # backup below is only worth taking when there was already data in it
        existed = DB_PATH.exists() and DB_PATH.stat().st_size > 0
        _conn = await aiosqlite.connect(DB_PATH)
        _conn.row_factory = aiosqlite.Row
        await _conn.execute("PRAGMA foreign_keys = ON")
        # CREATE TABLE IF NOT EXISTS adds whole tables but never alters an
        # existing one, so it handles new tables and migrations handle columns
        await _conn.executescript(SCHEMA)
        await _migrate(_conn, existed)
        await _conn.commit()
    return _conn


async def _add_token_columns(conn: aiosqlite.Connection) -> None:
    cols = {r["name"] for r in await conn.execute_fetchall("PRAGMA table_info(messages)")}
    for col in ("input_tokens", "output_tokens"):
        if col not in cols:
            await conn.execute(f"ALTER TABLE messages ADD COLUMN {col} INTEGER")  # noqa: S608


async def _add_auto_approve_column(conn: aiosqlite.Connection) -> None:
    cols = {r["name"] for r in await conn.execute_fetchall("PRAGMA table_info(conversations)")}
    if "auto_approve" not in cols:
        await conn.execute(
            "ALTER TABLE conversations ADD COLUMN auto_approve INTEGER NOT NULL DEFAULT 0")


# Ordered, append-only. MIGRATIONS[n] moves a database from version n to n+1,
# and SCHEMA_VERSION is len(MIGRATIONS). Each one must be safe to run against a
# database that already has the change: a fresh install gets the current shape
# from SCHEMA above and is then stamped without any of these doing work.
#
# This replaces a hardcoded `PRAGMA table_info(messages)` check that could only
# ever see one table. Adding a column to conversations, documents, memories or
# settings would have shipped a build that raised on every existing install and
# worked perfectly on the developer's own machine.
async def _add_auto_approved_column(conn: aiosqlite.Connection) -> None:
    cols = {r["name"] for r in await conn.execute_fetchall("PRAGMA table_info(messages)")}
    if "auto_approved" not in cols:
        await conn.execute("ALTER TABLE messages ADD COLUMN auto_approved INTEGER")


async def _add_swarm_error_summary_column(conn: aiosqlite.Connection) -> None:
    """One-line reason a swarm run failed, for the sidebar without opening the log."""

    cols = {r["name"] for r in await conn.execute_fetchall("PRAGMA table_info(swarm_runs)")}
    if "error_summary" not in cols:
        await conn.execute(
            "ALTER TABLE swarm_runs ADD COLUMN error_summary TEXT NOT NULL DEFAULT ''")


async def _add_attachments_column(conn: aiosqlite.Connection) -> None:
    cols = {r["name"] for r in await conn.execute_fetchall("PRAGMA table_info(messages)")}
    if "attachments" not in cols:
        await conn.execute("ALTER TABLE messages ADD COLUMN attachments TEXT")


async def _add_memory_brain_columns(conn: aiosqlite.Connection) -> None:
    """Add durable-learning metadata without discarding existing memories."""
    cols = {r["name"] for r in await conn.execute_fetchall("PRAGMA table_info(memories)")}
    additions = {
        "kind": "TEXT NOT NULL DEFAULT 'fact'",
        "scope": "TEXT NOT NULL DEFAULT 'global'",
        "source_type": "TEXT NOT NULL DEFAULT 'user'",
        "source_id": "TEXT",
        "confidence": "REAL NOT NULL DEFAULT 1.0",
        "importance": "REAL NOT NULL DEFAULT 0.5",
        "status": "TEXT NOT NULL DEFAULT 'active'",
        "supersedes_id": "TEXT",
        "superseded_by_id": "TEXT",
        "last_used_at": "TEXT",
        "use_count": "INTEGER NOT NULL DEFAULT 0",
        "embedding": "BLOB",
        "embedding_model": "TEXT",
    }
    for col, declaration in additions.items():
        if col not in cols:
            # Column names and declarations are fixed above, never user input.
            await conn.execute(f"ALTER TABLE memories ADD COLUMN {col} {declaration}")  # noqa: S608
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_memories_recall"
        " ON memories(status, scope, created_at)")


async def _add_episodes_table(conn: aiosqlite.Connection) -> None:
    """Create the episodic store without changing existing memory rows."""
    await conn.executescript("""
        CREATE TABLE IF NOT EXISTS episodes (
            id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL UNIQUE,
            conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            goal TEXT NOT NULL,
            summary TEXT NOT NULL DEFAULT '',
            outcome TEXT NOT NULL,
            worked TEXT NOT NULL DEFAULT '',
            failed TEXT NOT NULL DEFAULT '',
            lesson TEXT NOT NULL DEFAULT '',
            actions TEXT NOT NULL DEFAULT '[]',
            scope TEXT NOT NULL DEFAULT 'global',
            model TEXT NOT NULL DEFAULT '',
            steps INTEGER NOT NULL DEFAULT 0,
            tool_count INTEGER NOT NULL DEFAULT 0,
            duration_ms INTEGER NOT NULL DEFAULT 0,
            embedding BLOB,
            embedding_model TEXT,
            last_used_at TEXT,
            use_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_episodes_recall ON episodes(outcome, created_at);
    """)


async def _add_skills_tables(conn: aiosqlite.Connection) -> None:
    """Create versioned procedural memory without activating learned workflows."""
    await conn.executescript("""
        CREATE TABLE IF NOT EXISTS skills (
            id TEXT PRIMARY KEY,
            slug TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            scope TEXT NOT NULL DEFAULT 'global',
            status TEXT NOT NULL DEFAULT 'candidate',
            current_version INTEGER NOT NULL DEFAULT 1,
            use_count INTEGER NOT NULL DEFAULT 0,
            last_used_at TEXT,
            last_tested_at TEXT,
            last_test_status TEXT,
            last_test_report TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS skill_versions (
            id TEXT PRIMARY KEY,
            skill_id TEXT NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
            version INTEGER NOT NULL,
            trigger_text TEXT NOT NULL,
            procedure TEXT NOT NULL,
            verification TEXT NOT NULL,
            source_episode_ids TEXT NOT NULL DEFAULT '[]',
            signature TEXT NOT NULL,
            embedding BLOB,
            embedding_model TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(skill_id, version)
        );
        CREATE INDEX IF NOT EXISTS idx_skills_recall ON skills(status, scope);
    """)


async def _add_skill_outcomes(conn: aiosqlite.Connection) -> None:
    """Add measured skill feedback while preserving all learned workflows."""
    cols = {r["name"] for r in await conn.execute_fetchall("PRAGMA table_info(skills)")}
    additions = {
        "success_count": "INTEGER NOT NULL DEFAULT 0",
        "failure_count": "INTEGER NOT NULL DEFAULT 0",
        "consecutive_failures": "INTEGER NOT NULL DEFAULT 0",
        "last_outcome": "TEXT",
        "last_outcome_at": "TEXT",
    }
    for col, declaration in additions.items():
        if col not in cols:
            await conn.execute(f"ALTER TABLE skills ADD COLUMN {col} {declaration}")  # noqa: S608
    await conn.executescript("""
        CREATE TABLE IF NOT EXISTS skill_outcomes (
            id TEXT PRIMARY KEY,
            skill_id TEXT NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
            version INTEGER NOT NULL,
            outcome TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            conversation_id TEXT REFERENCES conversations(id) ON DELETE CASCADE,
            run_id TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_skill_outcomes_skill
            ON skill_outcomes(skill_id, created_at);
    """)


async def _add_orchestrator_runs(conn: aiosqlite.Connection) -> None:
    """9 -> 10: top-level orchestrator sessions (goal, plan, child runs)."""
    await conn.executescript("""
        CREATE TABLE IF NOT EXISTS orchestrator_runs (
            id TEXT PRIMARY KEY,
            goal TEXT NOT NULL,
            workspace TEXT NOT NULL,
            profile_id TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            error TEXT NOT NULL DEFAULT '',
            plan TEXT NOT NULL DEFAULT '{}',
            current_run_id TEXT,
            run_ids TEXT NOT NULL DEFAULT '[]',
            attempts INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_orchestrator_runs_updated
            ON orchestrator_runs(updated_at);
    """)


MIGRATIONS = [
    _add_token_columns,        # 0 -> 1: per-message token accounting
    _add_auto_approve_column,  # 1 -> 2: per-conversation auto-approve for agent runs
    _add_auto_approved_column,  # 2 -> 3: tool results remember they ran unreviewed
    _add_attachments_column,   # 3 -> 4: user messages can carry images/videos
    _add_memory_brain_columns,  # 4 -> 5: scoped, correctable, semantic memories
    _add_episodes_table,        # 5 -> 6: distilled, searchable agent experiences
    _add_skills_tables,         # 6 -> 7: reviewed, versioned procedural memory
    _add_skill_outcomes,        # 7 -> 8: measured feedback and consolidation
    _add_swarm_error_summary_column,  # 8 -> 9: why a swarm run failed, in the summary
    _add_orchestrator_runs,           # 9 -> 10: top-level orchestrator sessions
]
SCHEMA_VERSION = len(MIGRATIONS)


def _backup_path(version: int) -> Path:
    return DB_PATH.with_name(f"{DB_PATH.stem}.pre-v{version}{DB_PATH.suffix}")


async def _migrate(conn: aiosqlite.Connection, existed: bool) -> None:
    """Bring the database up to SCHEMA_VERSION, or refuse to touch it."""
    rows = await conn.execute_fetchall("PRAGMA user_version")
    version = rows[0][0] if rows else 0

    if version > SCHEMA_VERSION:
        # a newer build already migrated this file; carrying on would mean
        # reading a shape this code does not know, and writing over it
        raise RuntimeError(
            f"{DB_PATH} was created by a newer version of Syrudas "
            f"(database schema v{version}, this build understands v{SCHEMA_VERSION}). "
            "Update the application, or point it at a different data folder.")
    if version == SCHEMA_VERSION:
        return

    if existed:
        # keep a copy before altering data the user cannot recreate; safe to
        # take here because nothing has been written in this session yet
        backup = _backup_path(version)
        try:
            shutil.copy2(DB_PATH, backup)
            log.info("Backed up the database to %s before migrating", backup.name)
        except OSError:
            log.exception("Could not back up %s; migrating anyway", DB_PATH)

    for step in range(version, SCHEMA_VERSION):
        log.info("Applying database migration %d -> %d", step, step + 1)
        await MIGRATIONS[step](conn)
    # PRAGMA does not accept a bound parameter; the value is our own int
    await conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")  # noqa: S608


async def close_db() -> None:
    global _conn
    if _conn is not None:
        await _conn.close()
        _conn = None


# --- conversations ---

async def create_conversation(provider_id: str, model: str, agent_mode: bool,
                              system_prompt: str = "", auto_approve: bool = False) -> dict:
    db = await get_db()
    conv = {
        "id": new_id(), "title": "New chat", "provider_id": provider_id, "model": model,
        "agent_mode": int(agent_mode), "auto_approve": int(auto_approve),
        "system_prompt": system_prompt,
        "created_at": now(), "updated_at": now(),
    }
    await db.execute(
        "INSERT INTO conversations (id,title,provider_id,model,agent_mode,auto_approve,system_prompt,created_at,updated_at)"
        " VALUES (:id,:title,:provider_id,:model,:agent_mode,:auto_approve,:system_prompt,:created_at,:updated_at)",
        conv,
    )
    await db.commit()
    return conv


async def list_conversations() -> list[dict]:
    db = await get_db()
    rows = await db.execute_fetchall("SELECT * FROM conversations ORDER BY updated_at DESC")
    return [dict(r) for r in rows]


async def get_conversation(conv_id: str) -> Optional[dict]:
    db = await get_db()
    rows = await db.execute_fetchall("SELECT * FROM conversations WHERE id = ?", (conv_id,))
    return dict(rows[0]) if rows else None


async def update_conversation(conv_id: str, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = now()
    db = await get_db()
    sets = ", ".join(f"{k} = :{k}" for k in fields)
    await db.execute(f"UPDATE conversations SET {sets} WHERE id = :_id", {**fields, "_id": conv_id})
    await db.commit()


async def delete_conversation(conv_id: str) -> None:
    db = await get_db()
    # Outcome evidence follows the conversation's deletion boundary. Recalculate
    # aggregates afterwards so retired/reliability counts never cite deleted data.
    affected = await db.execute_fetchall(
        "SELECT DISTINCT skill_id FROM skill_outcomes WHERE conversation_id = ?", (conv_id,))
    await db.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
    for row in affected:
        await _reconcile_skill_outcomes(db, row["skill_id"])
    await db.commit()


# --- messages ---

async def add_message(conversation_id: str, role: str, content: str = "",
                      tool_calls: Optional[list[dict]] = None,
                      tool_call_id: Optional[str] = None,
                      input_tokens: Optional[int] = None,
                      output_tokens: Optional[int] = None,
                      auto_approved: Optional[bool] = None,
                      attachments: Optional[list[dict]] = None) -> dict:
    db = await get_db()
    msg = {
        "id": new_id(), "conversation_id": conversation_id, "role": role, "content": content,
        "tool_calls": json.dumps(tool_calls) if tool_calls else None,
        "tool_call_id": tool_call_id, "created_at": now(),
        "input_tokens": input_tokens, "output_tokens": output_tokens,
        "auto_approved": None if auto_approved is None else int(auto_approved),
        "attachments": json.dumps(attachments) if attachments else None,
    }
    await db.execute(
        "INSERT INTO messages (id,conversation_id,role,content,tool_calls,tool_call_id,created_at,input_tokens,output_tokens,auto_approved,attachments)"
        " VALUES (:id,:conversation_id,:role,:content,:tool_calls,:tool_call_id,:created_at,:input_tokens,:output_tokens,:auto_approved,:attachments)",
        msg,
    )
    await db.execute("UPDATE conversations SET updated_at = ? WHERE id = ?",
                     (now(), conversation_id))
    await db.commit()
    return msg


async def list_messages(conversation_id: str) -> list[dict]:
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT * FROM messages WHERE conversation_id = ? ORDER BY created_at, rowid",
        (conversation_id,),
    )
    out = []
    for r in rows:
        d = dict(r)
        d["tool_calls"] = json.loads(d["tool_calls"]) if d["tool_calls"] else None
        d["attachments"] = (json.loads(d["attachments"])
                            if d.get("attachments") else None)
        out.append(d)
    return out


async def get_last_user_message(conversation_id: str) -> Optional[dict]:
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT * FROM messages WHERE conversation_id = ? AND role = 'user'"
        " ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (conversation_id,),
    )
    if not rows:
        return None
    d = dict(rows[0])
    d["attachments"] = (json.loads(d["attachments"])
                        if d.get("attachments") else None)
    return d


async def get_messages_after(conversation_id: str, message_id: str) -> list[dict]:
    """Raw message rows (tool_calls still JSON text) after the given message."""
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT rowid FROM messages WHERE id = ? AND conversation_id = ?",
        (message_id, conversation_id),
    )
    if not rows:
        return []
    out = await db.execute_fetchall(
        "SELECT * FROM messages WHERE conversation_id = ? AND rowid > ? ORDER BY rowid",
        (conversation_id, rows[0]["rowid"]),
    )
    return [dict(r) for r in out]


async def restore_messages(rows: list[dict]) -> None:
    """Reinsert raw rows captured by get_messages_after (regenerate rollback)."""
    if not rows:
        return
    db = await get_db()
    for r in rows:
        await db.execute(
            "INSERT OR IGNORE INTO messages (id,conversation_id,role,content,tool_calls,tool_call_id,created_at,input_tokens,output_tokens,attachments)"
            " VALUES (:id,:conversation_id,:role,:content,:tool_calls,:tool_call_id,:created_at,:input_tokens,:output_tokens,:attachments)",
            r,
        )
    await db.commit()


async def delete_messages_from(conversation_id: str, message_id: str,
                               inclusive: bool) -> int:
    """Delete a message (optionally) and everything after it in the conversation."""
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT rowid FROM messages WHERE id = ? AND conversation_id = ?",
        (message_id, conversation_id),
    )
    if not rows:
        return 0
    pivot = rows[0]["rowid"]
    op = ">=" if inclusive else ">"
    cursor = await db.execute(
        f"DELETE FROM messages WHERE conversation_id = ? AND rowid {op} ?",  # noqa: S608
        (conversation_id, pivot),
    )
    await db.execute("UPDATE conversations SET updated_at = ? WHERE id = ?",
                     (now(), conversation_id))
    await db.commit()
    return cursor.rowcount


# --- provider instances ---

async def create_provider_instance(type_id: str, name: str, config: dict) -> dict:
    db = await get_db()
    inst = {"id": new_id(), "type_id": type_id, "name": name,
            "config": json.dumps(config), "created_at": now()}
    await db.execute(
        "INSERT INTO provider_instances (id,type_id,name,config,created_at)"
        " VALUES (:id,:type_id,:name,:config,:created_at)", inst)
    await db.commit()
    inst["config"] = config
    return inst


async def list_provider_instances() -> list[dict]:
    db = await get_db()
    rows = await db.execute_fetchall("SELECT * FROM provider_instances ORDER BY created_at")
    out = []
    for r in rows:
        d = dict(r)
        d["config"] = json.loads(d["config"])
        out.append(d)
    return out


async def get_provider_instance(inst_id: str) -> Optional[dict]:
    db = await get_db()
    rows = await db.execute_fetchall("SELECT * FROM provider_instances WHERE id = ?", (inst_id,))
    if not rows:
        return None
    d = dict(rows[0])
    d["config"] = json.loads(d["config"])
    return d


async def update_provider_instance(inst_id: str, name: str, config: dict) -> None:
    db = await get_db()
    await db.execute("UPDATE provider_instances SET name = ?, config = ? WHERE id = ?",
                     (name, json.dumps(config), inst_id))
    await db.commit()


async def delete_provider_instance(inst_id: str) -> None:
    db = await get_db()
    await db.execute("DELETE FROM provider_instances WHERE id = ?", (inst_id,))
    await db.commit()


# --- MCP servers ---

async def create_mcp_server(name: str, command: str, args: list[str], env: dict) -> dict:
    db = await get_db()
    row = {"id": new_id(), "name": name, "command": command,
           "args": json.dumps(args), "env": json.dumps(env), "enabled": 1}
    await db.execute(
        "INSERT INTO mcp_servers (id,name,command,args,env,enabled)"
        " VALUES (:id,:name,:command,:args,:env,:enabled)", row)
    await db.commit()
    row["args"], row["env"] = args, env
    return row


async def list_mcp_servers() -> list[dict]:
    db = await get_db()
    rows = await db.execute_fetchall("SELECT * FROM mcp_servers")
    out = []
    for r in rows:
        d = dict(r)
        d["args"] = json.loads(d["args"])
        d["env"] = json.loads(d["env"])
        out.append(d)
    return out


async def update_mcp_server(server_id: str, **fields: Any) -> None:
    if not fields:
        return
    for k in ("args", "env"):
        if k in fields and not isinstance(fields[k], str):
            fields[k] = json.dumps(fields[k])
    db = await get_db()
    sets = ", ".join(f"{k} = :{k}" for k in fields)
    await db.execute(f"UPDATE mcp_servers SET {sets} WHERE id = :_id", {**fields, "_id": server_id})
    await db.commit()


async def delete_mcp_server(server_id: str) -> None:
    db = await get_db()
    await db.execute("DELETE FROM mcp_servers WHERE id = ?", (server_id,))
    await db.commit()


# --- agent memories ---

def _public_memory(mem: dict, include_embedding: bool = False) -> dict:
    """Keep binary vectors out of REST responses and ordinary tool output."""
    out = dict(mem)
    if not include_embedding:
        out.pop("embedding", None)
    return out


def _memory_row(content: str, *, kind: str, scope: str, source_type: str,
                source_id: Optional[str], confidence: float, importance: float,
                embedding: Optional[bytes], embedding_model: Optional[str],
                supersedes_id: Optional[str] = None) -> dict:
    timestamp = now()
    return {
        "id": new_id()[:8], "content": content, "kind": kind, "scope": scope,
        "source_type": source_type, "source_id": source_id,
        "confidence": confidence, "importance": importance, "status": "active",
        "supersedes_id": supersedes_id, "superseded_by_id": None,
        "last_used_at": None, "use_count": 0, "embedding": embedding,
        "embedding_model": embedding_model if embedding is not None else None,
        "created_at": timestamp, "updated_at": timestamp,
    }


async def _insert_memory(db: aiosqlite.Connection, mem: dict) -> None:
    columns = ",".join(mem)
    values = ",".join(f":{key}" for key in mem)
    # Short ids are typed back by the model. Retry the vanishingly rare
    # collision rather than surfacing an IntegrityError to the agent.
    for _ in range(5):
        try:
            await db.execute(
                f"INSERT INTO memories ({columns}) VALUES ({values})", mem)  # noqa: S608
            return
        except sqlite3.IntegrityError:
            mem["id"] = new_id()[:8]
    raise RuntimeError("could not allocate a unique memory id")


async def add_memory(content: str, cap: Optional[int] = None, *, kind: str = "fact",
                     scope: str = "global", source_type: str = "user",
                     source_id: Optional[str] = None, confidence: float = 1.0,
                     importance: float = 0.5, embedding: Optional[bytes] = None,
                     embedding_model: Optional[str] = None) -> dict:
    """Insert an active memory; an exact duplicate in the same scope is a no-op.

    Duplicate lookup intentionally precedes the cap check, preserving the old
    save behaviour while allowing substantially larger, relevance-searched stores.
    """
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT * FROM memories WHERE content = ? AND scope = ? AND status = 'active'",
        (content, scope))
    if rows:
        return _public_memory(dict(rows[0]))
    if cap is not None and await count_memories() >= cap:
        raise ValueError(f"memory is full ({cap} entries)")
    mem = _memory_row(
        content, kind=kind, scope=scope, source_type=source_type, source_id=source_id,
        confidence=confidence, importance=importance, embedding=embedding,
        embedding_model=embedding_model)
    await _insert_memory(db, mem)
    await db.commit()
    return _public_memory(mem)


async def replace_memory(mem_id: str, content: str, *, kind: str = "fact",
                         scope: str = "global",
                         source_type: str = "user", source_id: Optional[str] = None,
                         confidence: float = 1.0, importance: float = 0.5,
                         embedding: Optional[bytes] = None,
                         embedding_model: Optional[str] = None) -> dict:
    """Atomically supersede one memory with a corrected, traceable version."""
    db = await get_db()
    try:
        rows = await db.execute_fetchall(
            "SELECT * FROM memories WHERE id = ? AND status = 'active'", (mem_id,))
        if not rows:
            raise ValueError(f"no active memory with id [{mem_id}]")
        # A correction adds a historical row but not another active fact, so
        # the active-memory capacity does not prevent correcting a full store.
        mem = _memory_row(
            content, kind=kind, scope=scope, source_type=source_type, source_id=source_id,
            confidence=confidence, importance=importance, embedding=embedding,
            embedding_model=embedding_model, supersedes_id=mem_id)
        await _insert_memory(db, mem)
        await db.execute(
            "UPDATE memories SET status = 'superseded', superseded_by_id = ?,"
            " updated_at = ? WHERE id = ? AND status = 'active'",
            (mem["id"], now(), mem_id))
        await db.commit()
        return _public_memory(mem)
    except Exception:
        await db.rollback()
        raise


async def list_memories(active_only: bool = False, scope: Optional[str] = None,
                        include_embeddings: bool = False) -> list[dict]:
    """List memories; a specific scope also includes global memories."""
    db = await get_db()
    where: list[str] = []
    params: list[str] = []
    if active_only:
        where.append("status = 'active'")
    if scope is not None:
        where.append("(scope = 'global' OR scope = ?)")
        params.append(scope)
    sql = "SELECT * FROM memories"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += (" ORDER BY CASE WHEN status = 'active' THEN 0 ELSE 1 END,"
            " created_at DESC, rowid DESC")
    rows = await db.execute_fetchall(sql, params)
    return [_public_memory(dict(r), include_embeddings) for r in rows]


async def get_memory(mem_id: str, include_embedding: bool = False) -> Optional[dict]:
    db = await get_db()
    rows = await db.execute_fetchall("SELECT * FROM memories WHERE id = ?", (mem_id,))
    return _public_memory(dict(rows[0]), include_embedding) if rows else None


async def count_memories() -> int:
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT COUNT(*) AS n FROM memories WHERE status = 'active'")
    return rows[0]["n"]


async def search_memories(query: str) -> list[dict]:
    """Backward-compatible literal substring search over active memories."""
    db = await get_db()
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    rows = await db.execute_fetchall(
        "SELECT * FROM memories WHERE status = 'active' AND content LIKE ? ESCAPE '\\'"
        " ORDER BY created_at DESC, rowid DESC",
        (f"%{escaped}%",))
    return [_public_memory(dict(r)) for r in rows]


async def set_memory_embeddings(rows: list[tuple[str, bytes, str]]) -> None:
    if not rows:
        return
    db = await get_db()
    await db.executemany(
        "UPDATE memories SET embedding = ?, embedding_model = ? WHERE id = ?",
        [(embedding, model, mem_id) for mem_id, embedding, model in rows])
    await db.commit()


async def touch_memories(mem_ids: list[str]) -> None:
    """Record useful recalls without changing the memory's durable content."""
    if not mem_ids:
        return
    db = await get_db()
    timestamp = now()
    await db.executemany(
        "UPDATE memories SET last_used_at = ?, use_count = use_count + 1 WHERE id = ?",
        [(timestamp, mem_id) for mem_id in mem_ids])
    await db.commit()


async def delete_memory(mem_id: str) -> bool:
    db = await get_db()
    cursor = await db.execute("DELETE FROM memories WHERE id = ?", (mem_id,))
    await db.commit()
    return cursor.rowcount > 0


async def clear_memories() -> int:
    db = await get_db()
    cursor = await db.execute("DELETE FROM memories")
    await db.commit()
    return cursor.rowcount


# --- episodic memory ---

_EPISODE_FIELDS = (
    "run_id", "conversation_id", "goal", "summary", "outcome", "worked", "failed",
    "lesson", "actions", "scope", "model", "steps", "tool_count", "duration_ms",
    "embedding", "embedding_model", "last_used_at", "use_count", "created_at",
)


def _public_episode(episode: dict, include_embedding: bool = False) -> dict:
    out = dict(episode)
    if not include_embedding:
        out.pop("embedding", None)
    actions = out.get("actions") or []
    if isinstance(actions, str):
        try:
            actions = json.loads(actions)
        except json.JSONDecodeError:
            actions = []
    out["actions"] = actions if isinstance(actions, list) else []
    return out


async def add_episode(fields: dict, cap: Optional[int] = None) -> dict:
    """Persist one distilled run; run_id makes retries idempotent."""
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT * FROM episodes WHERE run_id = ?", (fields["run_id"],))
    if rows:
        return _public_episode(dict(rows[0]))
    if cap is not None and await count_episodes() >= cap:
        raise ValueError(f"episode store is full ({cap} entries)")
    episode = {key: fields.get(key) for key in _EPISODE_FIELDS}
    episode.update({
        "id": new_id()[:8], "summary": fields.get("summary", ""),
        "worked": fields.get("worked", ""), "failed": fields.get("failed", ""),
        "lesson": fields.get("lesson", ""), "scope": fields.get("scope", "global"),
        "model": fields.get("model", ""), "steps": fields.get("steps", 0),
        "tool_count": fields.get("tool_count", 0),
        "duration_ms": fields.get("duration_ms", 0),
        "last_used_at": None, "use_count": 0, "created_at": now(),
    })
    if not isinstance(episode["actions"], str):
        episode["actions"] = json.dumps(episode["actions"] or [], ensure_ascii=False)
    columns = ",".join(("id", *_EPISODE_FIELDS))
    values = ",".join(f":{key}" for key in ("id", *_EPISODE_FIELDS))
    for _ in range(5):
        try:
            await db.execute(
                f"INSERT INTO episodes ({columns}) VALUES ({values})", episode)  # noqa: S608
            await db.commit()
            return _public_episode(episode)
        except sqlite3.IntegrityError:
            episode["id"] = new_id()[:8]
    raise RuntimeError("could not allocate a unique episode id")


async def list_episodes(include_embeddings: bool = False,
                        limit: Optional[int] = None) -> list[dict]:
    db = await get_db()
    sql = "SELECT * FROM episodes ORDER BY created_at DESC, rowid DESC"
    params: list[int] = []
    if limit is not None:
        sql += " LIMIT ?"
        params.append(max(1, min(int(limit), 1000)))
    rows = await db.execute_fetchall(sql, params)
    return [_public_episode(dict(r), include_embeddings) for r in rows]


async def get_episode(episode_id: str, include_embedding: bool = False) -> Optional[dict]:
    db = await get_db()
    rows = await db.execute_fetchall("SELECT * FROM episodes WHERE id = ?", (episode_id,))
    return _public_episode(dict(rows[0]), include_embedding) if rows else None


async def count_episodes() -> int:
    db = await get_db()
    rows = await db.execute_fetchall("SELECT COUNT(*) AS n FROM episodes")
    return rows[0]["n"]


async def set_episode_embeddings(rows: list[tuple[str, bytes, str]]) -> None:
    if not rows:
        return
    db = await get_db()
    await db.executemany(
        "UPDATE episodes SET embedding = ?, embedding_model = ? WHERE id = ?",
        [(embedding, model, episode_id) for episode_id, embedding, model in rows])
    await db.commit()


async def touch_episodes(episode_ids: list[str]) -> None:
    if not episode_ids:
        return
    db = await get_db()
    timestamp = now()
    await db.executemany(
        "UPDATE episodes SET last_used_at = ?, use_count = use_count + 1 WHERE id = ?",
        [(timestamp, episode_id) for episode_id in episode_ids])
    await db.commit()


async def delete_episode(episode_id: str) -> bool:
    db = await get_db()
    cursor = await db.execute("DELETE FROM episodes WHERE id = ?", (episode_id,))
    await db.commit()
    return cursor.rowcount > 0


async def clear_episodes() -> int:
    db = await get_db()
    cursor = await db.execute("DELETE FROM episodes")
    await db.commit()
    return cursor.rowcount


# --- procedural memory (versioned skills) ---

_SKILL_SELECT = """
    SELECT s.*, v.id AS version_id, v.trigger_text, v.procedure, v.verification,
           v.source_episode_ids, v.signature, v.embedding, v.embedding_model
    FROM skills s
    JOIN skill_versions v ON v.skill_id = s.id AND v.version = s.current_version
"""


def _json_list(value: Any) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            return []
    return []


def _public_skill(skill: dict, include_embedding: bool = False) -> dict:
    out = dict(skill)
    if not include_embedding:
        out.pop("embedding", None)
    for key in ("procedure", "verification", "source_episode_ids"):
        out[key] = _json_list(out.get(key))
    return out


async def create_skill(fields: dict) -> dict:
    db = await get_db()
    timestamp = now()
    skill = {
        "id": new_id()[:8], "slug": fields["slug"], "name": fields["name"],
        "scope": fields.get("scope", "global"), "status": "candidate",
        "current_version": 1, "use_count": 0, "last_used_at": None,
        "last_tested_at": None, "last_test_status": None, "last_test_report": None,
        "created_at": timestamp, "updated_at": timestamp,
    }
    version = {
        "id": new_id(), "skill_id": skill["id"], "version": 1,
        "trigger_text": fields["trigger_text"], "procedure": json.dumps(fields["procedure"]),
        "verification": json.dumps(fields["verification"]),
        "source_episode_ids": json.dumps(fields.get("source_episode_ids", [])),
        "signature": fields["signature"], "embedding": None, "embedding_model": None,
        "created_at": timestamp,
    }
    try:
        await db.execute(
            "INSERT INTO skills (id,slug,name,scope,status,current_version,use_count,"
            "last_used_at,last_tested_at,last_test_status,last_test_report,created_at,updated_at)"
            " VALUES (:id,:slug,:name,:scope,:status,:current_version,:use_count,"
            ":last_used_at,:last_tested_at,:last_test_status,:last_test_report,:created_at,:updated_at)",
            skill)
        await db.execute(
            "INSERT INTO skill_versions (id,skill_id,version,trigger_text,procedure,"
            "verification,source_episode_ids,signature,embedding,embedding_model,created_at)"
            " VALUES (:id,:skill_id,:version,:trigger_text,:procedure,:verification,"
            ":source_episode_ids,:signature,:embedding,:embedding_model,:created_at)", version)
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    return await get_skill(skill["id"])


async def find_skill_by_slug(slug: str) -> Optional[dict]:
    db = await get_db()
    rows = await db.execute_fetchall(_SKILL_SELECT + " WHERE s.slug = ?", (slug,))
    return _public_skill(dict(rows[0])) if rows else None


async def get_skill(skill_id: str, include_embedding: bool = False) -> Optional[dict]:
    db = await get_db()
    rows = await db.execute_fetchall(_SKILL_SELECT + " WHERE s.id = ?", (skill_id,))
    return _public_skill(dict(rows[0]), include_embedding) if rows else None


async def list_skills(status: Optional[str] = None,
                      include_embeddings: bool = False) -> list[dict]:
    db = await get_db()
    sql = _SKILL_SELECT
    params: list[str] = []
    if status:
        sql += " WHERE s.status = ?"
        params.append(status)
    sql += " ORDER BY s.updated_at DESC, s.name"
    rows = await db.execute_fetchall(sql, params)
    return [_public_skill(dict(r), include_embeddings) for r in rows]


async def list_skill_versions(skill_id: str) -> list[dict]:
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT * FROM skill_versions WHERE skill_id = ? ORDER BY version DESC", (skill_id,))
    return [_public_skill(dict(r)) for r in rows]


async def get_skill_version(skill_id: str, version: int) -> Optional[dict]:
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT * FROM skill_versions WHERE skill_id = ? AND version = ?",
        (skill_id, version))
    return _public_skill(dict(rows[0])) if rows else None


async def update_skill_state(skill_id: str, **fields: Any) -> None:
    allowed = {
        "status", "last_tested_at", "last_test_status", "last_test_report",
        "use_count", "last_used_at", "current_version", "success_count",
        "failure_count", "consecutive_failures", "last_outcome", "last_outcome_at",
    }
    fields = {key: value for key, value in fields.items() if key in allowed}
    if not fields:
        return
    fields["updated_at"] = now()
    db = await get_db()
    assignments = ", ".join(f"{key} = :{key}" for key in fields)
    await db.execute(
        f"UPDATE skills SET {assignments} WHERE id = :_id",  # noqa: S608
        {**fields, "_id": skill_id})
    await db.commit()


async def add_skill_version(skill_id: str, fields: dict) -> dict:
    """Append an immutable version and make it an untested candidate."""
    db = await get_db()
    try:
        rows = await db.execute_fetchall("SELECT * FROM skills WHERE id = ?", (skill_id,))
        if not rows:
            raise ValueError("skill not found")
        current = rows[0]["current_version"]
        version = {
            "id": new_id(), "skill_id": skill_id, "version": current + 1,
            "trigger_text": fields["trigger_text"], "procedure": json.dumps(fields["procedure"]),
            "verification": json.dumps(fields["verification"]),
            "source_episode_ids": json.dumps(fields.get("source_episode_ids", [])),
            "signature": fields["signature"], "embedding": None, "embedding_model": None,
            "created_at": now(),
        }
        await db.execute(
            "INSERT INTO skill_versions (id,skill_id,version,trigger_text,procedure,"
            "verification,source_episode_ids,signature,embedding,embedding_model,created_at)"
            " VALUES (:id,:skill_id,:version,:trigger_text,:procedure,:verification,"
            ":source_episode_ids,:signature,:embedding,:embedding_model,:created_at)", version)
        await db.execute(
            "UPDATE skills SET current_version = ?, status = 'candidate',"
            " last_tested_at = NULL, last_test_status = NULL, last_test_report = NULL,"
            " consecutive_failures = 0, last_outcome = NULL, last_outcome_at = NULL,"
            " updated_at = ? WHERE id = ?",
            (current + 1, now(), skill_id))
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    result = await get_skill(skill_id)
    if result is None:
        raise ValueError("skill not found")
    return result


async def set_skill_embeddings(rows: list[tuple[str, bytes, str]]) -> None:
    if not rows:
        return
    db = await get_db()
    await db.executemany(
        "UPDATE skill_versions SET embedding = ?, embedding_model = ? WHERE id = ?",
        [(embedding, model, version_id) for version_id, embedding, model in rows])
    await db.commit()


async def touch_skill(skill_id: str) -> None:
    db = await get_db()
    await db.execute(
        "UPDATE skills SET use_count = use_count + 1, last_used_at = ?, updated_at = ?"
        " WHERE id = ?", (now(), now(), skill_id))
    await db.commit()


async def _reconcile_skill_outcomes(conn: aiosqlite.Connection, skill_id: str) -> None:
    """Rebuild lifetime totals; only current-version outcomes affect retirement."""
    rows = await conn.execute_fetchall(
        "SELECT outcome, version, created_at FROM skill_outcomes WHERE skill_id = ?"
        " ORDER BY created_at DESC, rowid DESC", (skill_id,))
    skill_rows = await conn.execute_fetchall(
        "SELECT current_version FROM skills WHERE id = ?", (skill_id,))
    if not skill_rows:
        return
    current_version = skill_rows[0]["current_version"]
    current = [row for row in rows if row["version"] == current_version]
    success_count = sum(row["outcome"] == "success" for row in rows)
    failure_count = sum(row["outcome"] == "failure" for row in rows)
    consecutive = 0
    for row in current:
        if row["outcome"] != "failure":
            break
        consecutive += 1
    latest = current[0] if current else None
    # Consolidation never activates anything. Only an active skill can retire;
    # candidates, disabled skills, and already-retired skills keep their status.
    status_sql = (
        ", status = CASE WHEN status = 'active' THEN 'retired' ELSE status END"
        if consecutive >= 2 else "")
    await conn.execute(
        "UPDATE skills SET success_count = ?, failure_count = ?,"
        " consecutive_failures = ?, last_outcome = ?, last_outcome_at = ?,"
        f" updated_at = ?{status_sql} WHERE id = ?",  # noqa: S608
        (success_count, failure_count, consecutive,
         latest["outcome"] if latest else None, latest["created_at"] if latest else None,
         now(), skill_id))


async def record_skill_outcome(fields: dict) -> dict:
    db = await get_db()
    outcome = {
        "id": new_id(), "skill_id": fields["skill_id"], "version": fields["version"],
        "outcome": fields["outcome"], "note": fields.get("note", ""),
        "conversation_id": fields.get("conversation_id"), "run_id": fields.get("run_id"),
        "created_at": now(),
    }
    try:
        await db.execute(
            "INSERT INTO skill_outcomes (id,skill_id,version,outcome,note,conversation_id,"
            "run_id,created_at) VALUES (:id,:skill_id,:version,:outcome,:note,"
            ":conversation_id,:run_id,:created_at)", outcome)
        await _reconcile_skill_outcomes(db, fields["skill_id"])
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    result = await get_skill(fields["skill_id"])
    if result is None:
        raise ValueError("skill not found")
    return result


async def reconcile_skill_outcomes(skill_id: str) -> None:
    db = await get_db()
    await _reconcile_skill_outcomes(db, skill_id)
    await db.commit()


async def list_skill_outcomes(skill_id: str) -> list[dict]:
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT * FROM skill_outcomes WHERE skill_id = ? ORDER BY created_at DESC, rowid DESC",
        (skill_id,))
    return [dict(row) for row in rows]


async def delete_skill(skill_id: str) -> bool:
    db = await get_db()
    cursor = await db.execute("DELETE FROM skills WHERE id = ?", (skill_id,))
    await db.commit()
    return cursor.rowcount > 0


async def clear_skills() -> int:
    db = await get_db()
    cursor = await db.execute("DELETE FROM skills")
    await db.commit()
    return cursor.rowcount


# --- knowledge (local RAG) ---

async def replace_knowledge_source(path: str, kind: str, chars: int,
                                   chunks: list[tuple[str, bytes]]) -> dict:
    """Insert or reindex a source: old chunks are dropped (cascade), new ones
    written in one transaction so a failed reindex can't leave half a file."""
    db = await get_db()
    try:
        await db.execute("DELETE FROM knowledge_sources WHERE path = ?", (path,))
        src = {"id": new_id()[:8], "path": path, "kind": kind, "chars": chars,
               "chunk_count": len(chunks), "indexed_at": now()}
        await db.execute(
            "INSERT INTO knowledge_sources (id,path,kind,chars,chunk_count,indexed_at)"
            " VALUES (:id,:path,:kind,:chars,:chunk_count,:indexed_at)", src)
        await db.executemany(
            "INSERT INTO knowledge_chunks (id,source_id,seq,content,embedding)"
            " VALUES (?,?,?,?,?)",
            [(new_id(), src["id"], seq, content, embedding)
             for seq, (content, embedding) in enumerate(chunks)])
        await db.commit()
    except Exception:
        # the connection is shared: without rollback, the next unrelated
        # commit() would persist this half-applied replace
        await db.rollback()
        raise
    return src


async def list_knowledge_sources() -> list[dict]:
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT * FROM knowledge_sources ORDER BY indexed_at DESC, rowid DESC")
    return [dict(r) for r in rows]


async def count_knowledge_chunks() -> int:
    db = await get_db()
    rows = await db.execute_fetchall("SELECT COUNT(*) AS n FROM knowledge_chunks")
    return rows[0]["n"]


async def all_knowledge_chunks() -> list[dict]:
    """Every chunk with its source path, for brute-force similarity search."""
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT c.id, c.source_id, c.seq, c.content, c.embedding, s.path"
        " FROM knowledge_chunks c JOIN knowledge_sources s ON s.id = c.source_id")
    return [dict(r) for r in rows]


async def delete_knowledge_source(source_id: str) -> bool:
    db = await get_db()
    cursor = await db.execute("DELETE FROM knowledge_sources WHERE id = ?", (source_id,))
    await db.commit()
    return cursor.rowcount > 0


async def clear_knowledge() -> int:
    db = await get_db()
    cursor = await db.execute("DELETE FROM knowledge_sources")
    await db.execute("DELETE FROM knowledge_chunks")
    await db.commit()
    return cursor.rowcount


# --- arena (blind model comparison) ---

async def add_arena_result(model_a: str, model_b: str, winner: str) -> None:
    db = await get_db()
    await db.execute(
        "INSERT INTO arena_results (id,model_a,model_b,winner,created_at)"
        " VALUES (?,?,?,?,?)", (new_id(), model_a, model_b, winner, now()))
    await db.commit()


async def arena_leaderboard() -> list[dict]:
    """Aggregate per-model win/loss/tie tallies from the raw match log."""
    db = await get_db()
    rows = await db.execute_fetchall("SELECT model_a, model_b, winner FROM arena_results")
    stats: dict[str, dict] = {}

    def slot(name: str) -> dict:
        return stats.setdefault(
            name, {"model": name, "games": 0, "wins": 0, "losses": 0, "ties": 0})

    for r in rows:
        if r["model_a"] == r["model_b"]:
            continue  # a model vs itself carries no comparison signal
        a, b, w = slot(r["model_a"]), slot(r["model_b"]), r["winner"]
        a["games"] += 1
        b["games"] += 1
        if w == "a":
            a["wins"] += 1
            b["losses"] += 1
        elif w == "b":
            b["wins"] += 1
            a["losses"] += 1
        elif w == "tie":
            a["ties"] += 1
            b["ties"] += 1
        # 'both_bad' counts as a game for each but neither win nor loss

    out = list(stats.values())
    for s in out:
        s["win_rate"] = round(s["wins"] / s["games"], 3) if s["games"] else 0.0
    out.sort(key=lambda s: (s["win_rate"], s["wins"]), reverse=True)
    return out


async def clear_arena() -> int:
    db = await get_db()
    cursor = await db.execute("DELETE FROM arena_results")
    await db.commit()
    return cursor.rowcount


# --- documents (writing editor) ---

async def create_document(title: str = "Untitled", content: str = "") -> dict:
    db = await get_db()
    doc = {"id": new_id(), "title": title or "Untitled", "content": content,
           "created_at": now(), "updated_at": now()}
    await db.execute(
        "INSERT INTO documents (id,title,content,created_at,updated_at)"
        " VALUES (:id,:title,:content,:created_at,:updated_at)", doc)
    await db.commit()
    return doc


async def list_documents() -> list[dict]:
    """Lightweight list (no full content) for the document sidebar."""
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT id, title, LENGTH(content) AS chars, created_at, updated_at"
        " FROM documents ORDER BY updated_at DESC")
    return [dict(r) for r in rows]


async def get_document(doc_id: str) -> Optional[dict]:
    db = await get_db()
    rows = await db.execute_fetchall("SELECT * FROM documents WHERE id = ?", (doc_id,))
    return dict(rows[0]) if rows else None


async def update_document(doc_id: str, **fields: Any) -> Optional[dict]:
    allowed = {k: v for k, v in fields.items() if k in ("title", "content")}
    if not allowed:
        return await get_document(doc_id)
    allowed["updated_at"] = now()
    db = await get_db()
    sets = ", ".join(f"{k} = :{k}" for k in allowed)
    cursor = await db.execute(
        f"UPDATE documents SET {sets} WHERE id = :_id", {**allowed, "_id": doc_id})
    await db.commit()
    return await get_document(doc_id) if cursor.rowcount else None


async def delete_document(doc_id: str) -> bool:
    db = await get_db()
    cursor = await db.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
    await db.commit()
    return cursor.rowcount > 0


# --- settings ---

async def get_setting(key: str, default: str = "") -> str:
    db = await get_db()
    rows = await db.execute_fetchall("SELECT value FROM settings WHERE key = ?", (key,))
    return rows[0]["value"] if rows else default


async def set_setting(key: str, value: str) -> None:
    db = await get_db()
    await db.execute(
        "INSERT INTO settings (key,value) VALUES (?,?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
    await db.commit()


# --- swarm runs ---

async def create_swarm_run(title: str, task: str, workspace: str) -> dict:
    db = await get_db()
    run = {"id": new_id(), "title": title, "task": task, "workspace": workspace,
           "status": "running", "created_at": now(), "updated_at": now()}
    await db.execute(
        "INSERT INTO swarm_runs (id,title,task,workspace,status,created_at,updated_at)"
        " VALUES (:id,:title,:task,:workspace,:status,:created_at,:updated_at)", run)
    await db.commit()
    return run


async def append_swarm_event(run_id: str, line: str) -> None:
    """Append one NDJSON event line to the run's stored event log."""
    db = await get_db()
    await db.execute(
        "UPDATE swarm_runs SET events = events || ?, updated_at = ? WHERE id = ?",
        (line, now(), run_id))
    await db.commit()


async def finish_swarm_run(run_id: str, status: str, duration_s: Optional[float],
                           error_summary: str = "") -> None:
    db = await get_db()
    await db.execute(
        "UPDATE swarm_runs SET status = ?, duration_s = ?, error_summary = ?,"
        " updated_at = ? WHERE id = ?",
        (status, duration_s, error_summary or "", now(), run_id))
    await db.commit()


async def reconcile_running_swarm_runs(error: str) -> int:
    """Fail runs whose in-memory consumer died with the previous app process."""
    db = await get_db()
    cursor = await db.execute(
        "UPDATE swarm_runs SET status = 'failed', error_summary = ?, updated_at = ?"
        " WHERE status = 'running'", (error, now()))
    await db.commit()
    return cursor.rowcount or 0


async def list_swarm_runs() -> list[dict]:
    """Summaries for the sidebar; the event log stays in the detail call."""
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT id,title,task,workspace,status,duration_s,error_summary,"
        "created_at,updated_at"
        " FROM swarm_runs ORDER BY updated_at DESC")
    return [dict(r) for r in rows]


async def get_swarm_run(run_id: str) -> Optional[dict]:
    db = await get_db()
    rows = await db.execute_fetchall("SELECT * FROM swarm_runs WHERE id = ?", (run_id,))
    return dict(rows[0]) if rows else None


async def delete_swarm_run(run_id: str) -> bool:
    db = await get_db()
    cursor = await db.execute("DELETE FROM swarm_runs WHERE id = ?", (run_id,))
    await db.commit()
    return cursor.rowcount > 0


# --- top-level orchestrator sessions ---

def _orchestrator_row(row) -> dict:
    out = dict(row)
    for key, empty in (("plan", {}), ("run_ids", [])):
        try:
            out[key] = json.loads(out.get(key) or json.dumps(empty))
        except (TypeError, ValueError):
            out[key] = empty
    return out


async def create_orchestrator_run(goal: str, workspace: str, profile_id: str,
                                  plan: dict) -> dict:
    db = await get_db()
    row = {
        "id": new_id(), "goal": goal, "workspace": workspace,
        "profile_id": profile_id, "status": "running", "error": "",
        "plan": json.dumps(plan), "current_run_id": None,
        "run_ids": "[]", "attempts": 0,
        "created_at": now(), "updated_at": now(),
    }
    await db.execute(
        "INSERT INTO orchestrator_runs"
        " (id,goal,workspace,profile_id,status,error,plan,current_run_id,"
        "  run_ids,attempts,created_at,updated_at)"
        " VALUES (:id,:goal,:workspace,:profile_id,:status,:error,:plan,"
        "  :current_run_id,:run_ids,:attempts,:created_at,:updated_at)", row)
    await db.commit()
    return _orchestrator_row(row)


async def update_orchestrator_run(run_id: str, **fields) -> None:
    allowed = {"status", "error", "plan", "current_run_id", "run_ids",
               "attempts"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return
    for key in ("plan", "run_ids"):
        if key in updates:
            updates[key] = json.dumps(updates[key])
    updates["updated_at"] = now()
    sets = ", ".join(f"{k} = ?" for k in updates)
    db = await get_db()
    await db.execute(
        f"UPDATE orchestrator_runs SET {sets} WHERE id = ?",  # noqa: S608
        (*updates.values(), run_id))
    await db.commit()


async def get_orchestrator_run(run_id: str) -> Optional[dict]:
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT * FROM orchestrator_runs WHERE id = ?", (run_id,))
    return _orchestrator_row(rows[0]) if rows else None


async def list_orchestrator_runs() -> list[dict]:
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT * FROM orchestrator_runs ORDER BY updated_at DESC")
    return [_orchestrator_row(r) for r in rows]


async def prune_old_runs(days: int = 30) -> dict:
    """Delete terminal swarm runs and orchestrator sessions older than days."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, int(days)))
              ).isoformat()
    db = await get_db()
    cur1 = await db.execute(
        "DELETE FROM swarm_runs WHERE status != 'running' AND updated_at < ?",
        (cutoff,))
    cur2 = await db.execute(
        "DELETE FROM orchestrator_runs"
        " WHERE status NOT IN ('running', 'stopping') AND updated_at < ?",
        (cutoff,))
    await db.commit()
    return {"swarm_runs": cur1.rowcount or 0,
            "orchestrator_sessions": cur2.rowcount or 0,
            "cutoff": cutoff}


async def delete_orchestrator_run(run_id: str) -> bool:
    db = await get_db()
    cursor = await db.execute(
        "DELETE FROM orchestrator_runs WHERE id = ?", (run_id,))
    await db.commit()
    return cursor.rowcount > 0


async def reconcile_orchestrator_runs() -> int:
    """Fail sessions whose in-memory supervisor died with the previous app."""
    db = await get_db()
    cursor = await db.execute(
        "UPDATE orchestrator_runs SET status = 'failed', error = ?, updated_at = ?"
        " WHERE status IN ('running', 'stopping')",
        ("app restarted while orchestrating", now()))
    await db.commit()
    return cursor.rowcount or 0

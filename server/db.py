"""SQLite persistence: conversations, messages, provider instances, MCP servers, settings."""
from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import uuid
from datetime import datetime, timezone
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
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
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


async def _add_attachments_column(conn: aiosqlite.Connection) -> None:
    cols = {r["name"] for r in await conn.execute_fetchall("PRAGMA table_info(messages)")}
    if "attachments" not in cols:
        await conn.execute("ALTER TABLE messages ADD COLUMN attachments TEXT")


MIGRATIONS = [
    _add_token_columns,        # 0 -> 1: per-message token accounting
    _add_auto_approve_column,  # 1 -> 2: per-conversation auto-approve for agent runs
    _add_auto_approved_column,  # 2 -> 3: tool results remember they ran unreviewed
    _add_attachments_column,   # 3 -> 4: user messages can carry images/videos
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
    await db.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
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

async def add_memory(content: str, cap: Optional[int] = None) -> dict:
    """Insert a memory; exact-duplicate content returns the existing row.

    The duplicate lookup runs BEFORE the cap check so re-saving a known fact
    is a no-op even at capacity. Raises ValueError when the store is full."""
    db = await get_db()
    rows = await db.execute_fetchall("SELECT * FROM memories WHERE content = ?", (content,))
    if rows:
        return dict(rows[0])
    if cap is not None and await count_memories() >= cap:
        raise ValueError(f"memory is full ({cap} entries)")
    # short id: the model has to type it back for memory_delete; retry the
    # (vanishingly rare) id collision instead of surfacing an IntegrityError
    for _ in range(5):
        mem = {"id": new_id()[:8], "content": content, "created_at": now(), "updated_at": now()}
        try:
            await db.execute(
                "INSERT INTO memories (id,content,created_at,updated_at)"
                " VALUES (:id,:content,:created_at,:updated_at)", mem)
            break
        except sqlite3.IntegrityError:
            continue
    else:
        raise RuntimeError("could not allocate a unique memory id")
    await db.commit()
    return mem


async def list_memories() -> list[dict]:
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT * FROM memories ORDER BY created_at DESC, rowid DESC")
    return [dict(r) for r in rows]


async def count_memories() -> int:
    db = await get_db()
    rows = await db.execute_fetchall("SELECT COUNT(*) AS n FROM memories")
    return rows[0]["n"]


async def search_memories(query: str) -> list[dict]:
    db = await get_db()
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    rows = await db.execute_fetchall(
        "SELECT * FROM memories WHERE content LIKE ? ESCAPE '\\'"
        " ORDER BY created_at DESC, rowid DESC",
        (f"%{escaped}%",))
    return [dict(r) for r in rows]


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


async def finish_swarm_run(run_id: str, status: str, duration_s: Optional[float]) -> None:
    db = await get_db()
    await db.execute(
        "UPDATE swarm_runs SET status = ?, duration_s = ?, updated_at = ? WHERE id = ?",
        (status, duration_s, now(), run_id))
    await db.commit()


async def list_swarm_runs() -> list[dict]:
    """Summaries for the sidebar; the event log stays in the detail call."""
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT id,title,task,workspace,status,duration_s,created_at,updated_at"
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

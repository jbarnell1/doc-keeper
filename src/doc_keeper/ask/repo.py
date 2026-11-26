"""SQL for the Ask page (ADR-048): conversations, their messages, and changes awaiting a tap.

Every read and write of a conversation takes the person, so one household member never sees
another's conversations.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

KEEP_DAYS = 90


@dataclass(frozen=True)
class Conversation:
    id: int
    title: str
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class Message:
    id: int
    role: str
    content: str
    tool_calls: list[dict[str, Any]]
    tool_name: str | None
    meta: dict[str, Any]
    at: str


@dataclass(frozen=True)
class Action:
    id: int
    conversation_id: int
    tool: str
    args: dict[str, Any]
    summary: str
    status: str
    result: str | None


def _conversation(row: sqlite3.Row) -> Conversation:
    return Conversation(row["id"], row["title"], row["created_at"], row["updated_at"])


def create(conn: sqlite3.Connection, person: str, title: str) -> int:
    cur = conn.execute(
        "INSERT INTO ask_conversations (person, title) VALUES (?, ?)", (person, title)
    )
    return int(cur.lastrowid or 0)


def get(conn: sqlite3.Connection, person: str, conversation_id: int) -> Conversation | None:
    row = conn.execute(
        "SELECT * FROM ask_conversations WHERE id = ? AND person = ?", (conversation_id, person)
    ).fetchone()
    return _conversation(row) if row else None


def list_for(conn: sqlite3.Connection, person: str, limit: int = 100) -> list[Conversation]:
    rows = conn.execute(
        "SELECT * FROM ask_conversations WHERE person = ? ORDER BY updated_at DESC, id DESC"
        " LIMIT ?",
        (person, limit),
    ).fetchall()
    return [_conversation(r) for r in rows]


def delete(conn: sqlite3.Connection, person: str, conversation_id: int) -> bool:
    cur = conn.execute(
        "DELETE FROM ask_conversations WHERE id = ? AND person = ?", (conversation_id, person)
    )
    return cur.rowcount > 0


def purge_old(conn: sqlite3.Connection, days: int = KEEP_DAYS) -> int:
    """Delete conversations with no message in ``days`` days. Returns how many."""
    cur = conn.execute(
        "DELETE FROM ask_conversations WHERE updated_at < strftime('%Y-%m-%dT%H:%M:%fZ', 'now', ?)",
        (f"-{int(days)} days",),
    )
    return cur.rowcount


def add_message(
    conn: sqlite3.Connection,
    conversation_id: int,
    role: str,
    content: str,
    *,
    tool_calls: list[dict[str, Any]] | None = None,
    tool_name: str | None = None,
    meta: dict[str, Any] | None = None,
) -> int:
    cur = conn.execute(
        "INSERT INTO ask_messages (conversation_id, role, content, tool_calls, tool_name, meta)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (
            conversation_id,
            role,
            content,
            json.dumps(tool_calls) if tool_calls else None,
            tool_name,
            json.dumps(meta or {}),
        ),
    )
    conn.execute(
        "UPDATE ask_conversations SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')"
        " WHERE id = ?",
        (conversation_id,),
    )
    return int(cur.lastrowid or 0)


def messages(conn: sqlite3.Connection, conversation_id: int) -> list[Message]:
    rows = conn.execute(
        "SELECT * FROM ask_messages WHERE conversation_id = ? ORDER BY id", (conversation_id,)
    ).fetchall()
    return [
        Message(
            r["id"],
            r["role"],
            r["content"],
            json.loads(r["tool_calls"]) if r["tool_calls"] else [],
            r["tool_name"],
            json.loads(r["meta"] or "{}"),
            r["at"],
        )
        for r in rows
    ]


def _action(row: sqlite3.Row) -> Action:
    return Action(
        row["id"],
        row["conversation_id"],
        row["tool"],
        json.loads(row["args"]),
        row["summary"],
        row["status"],
        row["result"],
    )


def add_action(
    conn: sqlite3.Connection, conversation_id: int, tool: str, args: dict[str, Any], summary: str
) -> int:
    cur = conn.execute(
        "INSERT INTO ask_actions (conversation_id, tool, args, summary) VALUES (?, ?, ?, ?)",
        (conversation_id, tool, json.dumps(args), summary),
    )
    return int(cur.lastrowid or 0)


def get_action(conn: sqlite3.Connection, person: str, action_id: int) -> Action | None:
    row = conn.execute(
        "SELECT a.* FROM ask_actions a JOIN ask_conversations c ON c.id = a.conversation_id"
        " WHERE a.id = ? AND c.person = ?",
        (action_id, person),
    ).fetchone()
    return _action(row) if row else None


def actions_for(conn: sqlite3.Connection, conversation_id: int) -> list[Action]:
    rows = conn.execute(
        "SELECT * FROM ask_actions WHERE conversation_id = ? ORDER BY id", (conversation_id,)
    ).fetchall()
    return [_action(r) for r in rows]


def pending_actions(conn: sqlite3.Connection, conversation_id: int) -> list[Action]:
    return [a for a in actions_for(conn, conversation_id) if a.status == "pending"]


def finish_action(conn: sqlite3.Connection, action_id: int, status: str, result: str) -> bool:
    """Move a pending action to done, cancelled or failed. False if it was not pending."""
    cur = conn.execute(
        "UPDATE ask_actions SET status = ?, result = ? WHERE id = ? AND status = 'pending'",
        (status, result, action_id),
    )
    return cur.rowcount > 0

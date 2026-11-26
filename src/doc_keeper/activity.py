"""Home-screen activity feed: short, human-readable events ("Filed: Home Depot receipt")."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass


@dataclass(frozen=True)
class Event:
    id: int
    at: str
    kind: str
    message: str
    ref_kind: str | None
    ref_id: int | None


def add(
    conn: sqlite3.Connection,
    kind: str,
    message: str,
    ref_kind: str | None = None,
    ref_id: int | None = None,
) -> None:
    conn.execute(
        "INSERT INTO activity (kind, message, ref_kind, ref_id) VALUES (?, ?, ?, ?)",
        (kind, message, ref_kind, ref_id),
    )


def recent(conn: sqlite3.Connection, limit: int = 20) -> list[Event]:
    rows = conn.execute(
        "SELECT id, at, kind, message, ref_kind, ref_id FROM activity ORDER BY id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [Event(*row) for row in rows]

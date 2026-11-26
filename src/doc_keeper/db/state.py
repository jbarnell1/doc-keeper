"""Internal key/value state (sync cursors, last-run markers). Not owner-facing; see settings.py."""

from __future__ import annotations

import sqlite3

# Well-known keys, so writers and readers never disagree on spelling.
WORKER_HEARTBEAT = "worker.heartbeat"
ASK_BUSY_UNTIL = "ask.busy_until"  # an Ask answer is being written (ADR-048)


def get(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def put(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO state (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE"
        " SET value = excluded.value, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')",
        (key, value),
    )

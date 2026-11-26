"""SQL for captures and their files. The only module that writes these tables."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from doc_keeper.clock import iso_now


@dataclass(frozen=True)
class CaptureFile:
    seq: int
    path: Path
    mime: str
    size: int
    sha256: str
    original_name: str | None


@dataclass(frozen=True)
class Capture:
    id: int
    client_id: str
    source: str
    status: str
    hints: dict[str, Any]
    upload_sha256: str | None
    paperless_task_id: str | None
    paperless_id: int | None
    error: str | None
    created_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Capture:
        return cls(
            id=row["id"],
            client_id=row["client_id"],
            source=row["source"],
            status=row["status"],
            hints=json.loads(row["hints"]),
            upload_sha256=row["upload_sha256"],
            paperless_task_id=row["paperless_task_id"],
            paperless_id=row["paperless_id"],
            error=row["error"],
            created_at=row["created_at"],
        )


def insert(conn: sqlite3.Connection, client_id: str, source: str, hints: dict[str, Any]) -> int:
    cur = conn.execute(
        "INSERT INTO captures (client_id, source, hints) VALUES (?, ?, ?)",
        (client_id, source, json.dumps(hints)),
    )
    return int(cur.lastrowid or 0)


def insert_file(conn: sqlite3.Connection, capture_id: int, f: CaptureFile) -> None:
    conn.execute(
        "INSERT INTO capture_files (capture_id, seq, original_name, mime, size, sha256,"
        " staged_path) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (capture_id, f.seq, f.original_name, f.mime, f.size, f.sha256, str(f.path)),
    )


def get(conn: sqlite3.Connection, capture_id: int) -> Capture | None:
    row = conn.execute("SELECT * FROM captures WHERE id = ?", (capture_id,)).fetchone()
    return Capture.from_row(row) if row else None


def by_client_id(conn: sqlite3.Connection, client_id: str) -> Capture | None:
    row = conn.execute("SELECT * FROM captures WHERE client_id = ?", (client_id,)).fetchone()
    return Capture.from_row(row) if row else None


def files(conn: sqlite3.Connection, capture_id: int) -> list[CaptureFile]:
    rows = conn.execute(
        "SELECT * FROM capture_files WHERE capture_id = ? ORDER BY seq", (capture_id,)
    ).fetchall()
    return [
        CaptureFile(
            r["seq"], Path(r["staged_path"]), r["mime"], r["size"], r["sha256"], r["original_name"]
        )
        for r in rows
    ]


def recent(conn: sqlite3.Connection, limit: int = 20) -> list[Capture]:
    rows = conn.execute(
        "SELECT * FROM captures ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)
    ).fetchall()
    return [Capture.from_row(r) for r in rows]


def _update(conn: sqlite3.Connection, capture_id: int, **fields: Any) -> None:
    columns = ", ".join(f"{name} = ?" for name in fields)
    conn.execute(
        f"UPDATE captures SET {columns}, updated_at = ? WHERE id = ?",  # noqa: S608 - fixed names
        (*fields.values(), iso_now(), capture_id),
    )


def mark_uploaded(conn: sqlite3.Connection, capture_id: int, task_id: str, sha256: str) -> None:
    _update(
        conn,
        capture_id,
        status="consuming",
        paperless_task_id=task_id,
        upload_sha256=sha256,
        error=None,
    )


def mark_filed(conn: sqlite3.Connection, capture_id: int, paperless_id: int) -> None:
    _update(conn, capture_id, status="filed", paperless_id=paperless_id, error=None)


def mark_duplicate(conn: sqlite3.Connection, capture_id: int, paperless_id: int) -> None:
    _update(conn, capture_id, status="duplicate", paperless_id=paperless_id, error=None)


def mark_failed(conn: sqlite3.Connection, capture_id: int, error: str) -> None:
    _update(conn, capture_id, status="failed", error=error[:2000])


def reset_for_retry(conn: sqlite3.Connection, capture_id: int) -> None:
    _update(
        conn, capture_id, status="staged", paperless_task_id=None, upload_sha256=None, error=None
    )

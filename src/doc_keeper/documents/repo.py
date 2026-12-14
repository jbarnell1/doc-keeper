"""SQL for Keeper's mirror of Paperless documents and what Keeper learned about them."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from doc_keeper.clock import iso_now


@dataclass(frozen=True)
class DocumentRow:
    paperless_id: int
    title: str
    doc_type: str | None
    correspondent: str | None
    created_date: str | None
    modified_at: str | None
    summary: str | None
    issued_on: str | None
    expires_on: str | None
    amount_cents: int | None
    currency: str | None
    status: str
    review_reason: str | None
    enrich_version: int
    content_sha256: str | None
    keeper_written: dict[str, Any]
    owner_fields: frozenset[str] = frozenset()  # set on Keeper's Edit screen (ADR-036)

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> DocumentRow:
        return cls(
            paperless_id=row["paperless_id"],
            title=row["title"],
            doc_type=row["doc_type"],
            correspondent=row["correspondent"],
            created_date=row["created_date"],
            modified_at=row["modified_at"],
            summary=row["summary"],
            issued_on=row["issued_on"],
            expires_on=row["expires_on"],
            amount_cents=row["amount_cents"],
            currency=row["currency"],
            status=row["status"],
            review_reason=row["review_reason"],
            enrich_version=row["enrich_version"],
            content_sha256=row["content_sha256"],
            keeper_written=json.loads(row["keeper_written"] or "{}"),
            owner_fields=frozenset(json.loads(row["owner_fields"] or "[]")),
        )


@dataclass(frozen=True)
class MirrorFields:
    paperless_id: int
    title: str
    doc_type: str | None
    correspondent: str | None
    created_date: str | None
    added_at: str | None
    modified_at: str | None
    page_count: int | None
    mime: str | None
    content_sha256: str


def ensure(conn: sqlite3.Connection, paperless_id: int, title: str = "") -> bool:
    """Create a stub mirror row for a document Keeper just learned about. True if new."""
    cur = conn.execute(
        "INSERT INTO documents (paperless_id, title) VALUES (?, ?) ON CONFLICT DO NOTHING",
        (paperless_id, title),
    )
    return cur.rowcount == 1


def get(conn: sqlite3.Connection, paperless_id: int) -> DocumentRow | None:
    row = conn.execute("SELECT * FROM documents WHERE paperless_id = ?", (paperless_id,)).fetchone()
    return DocumentRow.from_row(row) if row else None


def upsert_mirror(conn: sqlite3.Connection, m: MirrorFields) -> tuple[bool, bool]:
    """Refresh vault-owned fields. Returns (is_new, content_changed)."""
    previous = conn.execute(
        "SELECT content_sha256 FROM documents WHERE paperless_id = ?", (m.paperless_id,)
    ).fetchone()
    conn.execute(
        "INSERT INTO documents (paperless_id, title, doc_type, correspondent, created_date,"
        " added_at, modified_at, page_count, mime, content_sha256, synced_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (paperless_id) DO UPDATE SET title = excluded.title,"
        " doc_type = excluded.doc_type, correspondent = excluded.correspondent,"
        " created_date = excluded.created_date, added_at = excluded.added_at,"
        " modified_at = excluded.modified_at, page_count = excluded.page_count,"
        " mime = COALESCE(excluded.mime, documents.mime),"
        " content_sha256 = excluded.content_sha256, synced_at = excluded.synced_at,"
        " status = CASE WHEN documents.status = 'deleted' THEN 'new' ELSE documents.status END",
        (
            m.paperless_id,
            m.title,
            m.doc_type,
            m.correspondent,
            m.created_date,
            m.added_at,
            m.modified_at,
            m.page_count,
            m.mime,
            m.content_sha256,
            iso_now(),
        ),
    )
    if previous is None:
        return True, True
    return False, previous[0] != m.content_sha256


def live_ids(conn: sqlite3.Connection) -> set[int]:
    rows = conn.execute("SELECT paperless_id FROM documents WHERE status != 'deleted'")
    return {r[0] for r in rows}


def mark_deleted(conn: sqlite3.Connection, ids: Iterable[int]) -> int:
    ids = list(ids)
    if not ids:
        return 0
    cur = conn.executemany(
        "UPDATE documents SET status = 'deleted' WHERE paperless_id = ?", [(i,) for i in ids]
    )
    return cur.rowcount


def set_status(
    conn: sqlite3.Connection, paperless_id: int, status: str, reason: str | None = None
) -> None:
    conn.execute(
        "UPDATE documents SET status = ?, review_reason = ? WHERE paperless_id = ?",
        (status, reason, paperless_id),
    )


def mark_unreadable(
    conn: sqlite3.Connection, paperless_id: int, reason: str, enrich_version: int
) -> None:
    """This pipeline version gave up: ask the owner, and don't queue it again until the next one."""
    conn.execute(
        "UPDATE documents SET status = 'needs_review', review_reason = ?, enrich_version = ?"
        " WHERE paperless_id = ?",
        (reason, enrich_version, paperless_id),
    )


def save_enrichment(
    conn: sqlite3.Connection,
    paperless_id: int,
    *,
    doc_type: str,
    title: str,
    summary: str,
    issued_on: str | None,
    expires_on: str | None,
    amount_cents: int | None,
    currency: str | None,
    status: str,
    review_reason: str | None,
    enrich_version: int,
    keeper_written: dict[str, Any],
) -> None:
    conn.execute(
        "UPDATE documents SET doc_type = ?, title = ?, summary = ?, issued_on = ?, expires_on = ?,"
        " amount_cents = ?, currency = ?, status = ?, review_reason = ?, enrich_version = ?,"
        " keeper_written = ?, enriched_at = ? WHERE paperless_id = ?",
        (
            doc_type,
            title,
            summary,
            issued_on,
            expires_on,
            amount_cents,
            currency,
            status,
            review_reason,
            enrich_version,
            json.dumps(keeper_written),
            iso_now(),
            paperless_id,
        ),
    )


def add_extraction(
    conn: sqlite3.Connection,
    paperless_id: int,
    *,
    pipeline_version: int,
    model: str,
    prompt_version: str,
    raw: str,
    parsed: dict[str, Any] | None,
    confidence: float | None,
    duration_ms: int,
) -> None:
    conn.execute(
        "INSERT INTO extractions (paperless_id, pipeline_version, model, prompt_version, raw,"
        " parsed, confidence, duration_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            paperless_id,
            pipeline_version,
            model,
            prompt_version,
            raw,
            json.dumps(parsed) if parsed is not None else None,
            confidence,
            duration_ms,
        ),
    )


def latest_extraction(conn: sqlite3.Connection, paperless_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT parsed FROM extractions WHERE paperless_id = ? AND parsed IS NOT NULL"
        " ORDER BY id DESC LIMIT 1",
        (paperless_id,),
    ).fetchone()
    return json.loads(row[0]) if row else None


def replace_model_fields(
    conn: sqlite3.Connection, paperless_id: int, facts: Sequence[tuple[str, str, str, str, float]]
) -> None:
    """Replace machine-derived facts (key, value, value_type, source, confidence); facts the
    owner entered or verified are kept."""
    conn.execute(
        "DELETE FROM doc_fields WHERE paperless_id = ? AND source != 'user' AND verified = 0",
        (paperless_id,),
    )
    conn.executemany(
        "INSERT INTO doc_fields (paperless_id, key, value, value_type, source, confidence)"
        " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (paperless_id, key) DO NOTHING",
        [(paperless_id, *fact) for fact in facts],
    )


# Columns the owner may change from Keeper's Edit screen.
EDITABLE_COLUMNS = (
    "title",
    "doc_type",
    "correspondent",
    "created_date",
    "issued_on",
    "expires_on",
    "amount_cents",
    "currency",
)


def save_owner_edit(
    conn: sqlite3.Connection,
    paperless_id: int,
    columns: dict[str, Any],
    owner_fields: Iterable[str],
) -> None:
    """Store the owner's values, remember which fields they own, and clear "needs a look"."""
    unknown = set(columns) - set(EDITABLE_COLUMNS)
    if unknown:
        raise ValueError(f"not editable: {sorted(unknown)}")
    assignments = "".join(f"{name} = ?, " for name in columns)
    conn.execute(
        f"UPDATE documents SET {assignments}owner_fields = ?,"  # noqa: S608 (names whitelisted)
        " status = CASE WHEN status = 'needs_review' THEN 'ready' ELSE status END,"
        " review_reason = CASE WHEN status = 'needs_review' THEN NULL ELSE review_reason END"
        " WHERE paperless_id = ?",
        (*columns.values(), json.dumps(sorted(set(owner_fields))), paperless_id),
    )


def set_owner_fact(
    conn: sqlite3.Connection, paperless_id: int, key: str, value: str, value_type: str
) -> None:
    """A fact the owner typed: kept over anything a later re-read finds."""
    conn.execute(
        "INSERT INTO doc_fields (paperless_id, key, value, value_type, source, confidence,"
        " verified) VALUES (?, ?, ?, ?, 'user', 1.0, 1)"
        " ON CONFLICT (paperless_id, key) DO UPDATE SET value = excluded.value,"
        " value_type = excluded.value_type, source = 'user', confidence = 1.0, verified = 1,"
        " updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')",
        (paperless_id, key, value, value_type),
    )


def delete_fact(conn: sqlite3.Connection, paperless_id: int, key: str) -> None:
    conn.execute("DELETE FROM doc_fields WHERE paperless_id = ? AND key = ?", (paperless_id, key))


def correspondents(conn: sqlite3.Connection) -> list[str]:
    """Names already used, for the Edit screen's suggestions."""
    rows = conn.execute(
        "SELECT DISTINCT correspondent FROM documents WHERE correspondent IS NOT NULL"
        " AND correspondent != '' AND status != 'deleted' ORDER BY correspondent COLLATE NOCASE"
    )
    return [r[0] for r in rows]


def fields(conn: sqlite3.Connection, paperless_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT key, value, value_type, source, confidence, verified FROM doc_fields"
        " WHERE paperless_id = ? ORDER BY key",
        (paperless_id,),
    ).fetchall()


def needing_review(conn: sqlite3.Connection, limit: int = 20) -> list[DocumentRow]:
    rows = conn.execute(
        "SELECT * FROM documents WHERE status = 'needs_review' ORDER BY enriched_at DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [DocumentRow.from_row(r) for r in rows]


def count_by_status(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute("SELECT status, COUNT(*) FROM documents GROUP BY status").fetchall()
    return {row[0]: row[1] for row in rows}

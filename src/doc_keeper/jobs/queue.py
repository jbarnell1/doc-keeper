"""Durable job queue in SQLite.

Why not Celery/RQ: one worker process, a few jobs a minute, and the queue must survive reboots
alongside the rest of Keeper's state. A table with a claim-by-UPDATE is enough and adds no service.

Semantics:
- ``dedupe_key``: at most one *live* (pending or running) job per key, so "enrich document 12"
  queued twice runs once.
- ``claim`` is atomic (single ``UPDATE ... RETURNING``) and counts an attempt.
- ``fail`` retries with exponential backoff until ``max_attempts``; ``defer`` postpones without
  spending an attempt (used when the GPU is busy).
- ``recover_stale`` returns jobs whose worker died mid-run to the queue.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from doc_keeper.clock import iso_in, iso_now
from doc_keeper.db.connection import transaction

MAX_BACKOFF_S = 6 * 3600


@dataclass(frozen=True)
class Job:
    id: int
    kind: str
    payload: dict[str, Any]
    attempts: int
    max_attempts: int
    dedupe_key: str | None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Job:
        return cls(
            id=row["id"],
            kind=row["kind"],
            payload=json.loads(row["payload"]),
            attempts=row["attempts"],
            max_attempts=row["max_attempts"],
            dedupe_key=row["dedupe_key"],
        )


def backoff_seconds(attempts: int) -> int:
    return min(30 * 2 ** max(attempts - 1, 0), MAX_BACKOFF_S)


def enqueue(
    conn: sqlite3.Connection,
    kind: str,
    payload: dict[str, Any] | None = None,
    *,
    dedupe_key: str | None = None,
    priority: int = 100,
    delay_s: float = 0,
    max_attempts: int = 5,
) -> int:
    """Queue a job and return its id. If a live job has the same dedupe_key, return that one."""
    try:
        cur = conn.execute(
            "INSERT INTO jobs (kind, dedupe_key, payload, priority, run_after, max_attempts)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (kind, dedupe_key, json.dumps(payload or {}), priority, iso_in(delay_s), max_attempts),
        )
    except sqlite3.IntegrityError:
        row = conn.execute(
            "SELECT id FROM jobs WHERE dedupe_key = ? AND status IN ('pending','running')",
            (dedupe_key,),
        ).fetchone()
        if row is None:  # the live job finished between our insert and this lookup
            return enqueue(
                conn,
                kind,
                payload,
                dedupe_key=dedupe_key,
                priority=priority,
                delay_s=delay_s,
                max_attempts=max_attempts,
            )
        return int(row[0])
    return int(cur.lastrowid or 0)


def claim(
    conn: sqlite3.Connection, worker_id: str, kinds: Iterable[str] | None = None
) -> Job | None:
    """Atomically take the next ready job (lowest priority number first)."""
    kind_list = list(kinds) if kinds is not None else None
    if kind_list == []:
        return None
    kind_filter = ""
    params: list[Any] = [worker_id, iso_now(), iso_now(), iso_now()]
    if kind_list is not None:
        kind_filter = f" AND kind IN ({','.join('?' * len(kind_list))})"
        params.extend(kind_list)
    # kind_filter holds only "?" placeholders; values are bound below.
    sql = (
        "UPDATE jobs SET status = 'running', locked_by = ?, locked_at = ?,"  # noqa: S608
        " attempts = attempts + 1, updated_at = ?"
        " WHERE id = (SELECT id FROM jobs WHERE status = 'pending' AND run_after <= ?"
        f"{kind_filter} ORDER BY priority, run_after, id LIMIT 1)"
        " RETURNING *"
    )
    with transaction(conn):
        row = conn.execute(sql, params).fetchone()
    return Job.from_row(row) if row else None


def complete(conn: sqlite3.Connection, job_id: int) -> None:
    now = iso_now()
    conn.execute(
        "UPDATE jobs SET status = 'done', finished_at = ?, updated_at = ?, last_error = NULL,"
        " locked_by = NULL WHERE id = ?",
        (now, now, job_id),
    )


def fail(conn: sqlite3.Connection, job: Job, error: str, *, permanent: bool = False) -> str:
    """Record a failure. Returns the new status ('pending' for a retry, else 'failed')."""
    now = iso_now()
    if permanent or job.attempts >= job.max_attempts:
        conn.execute(
            "UPDATE jobs SET status = 'failed', last_error = ?, finished_at = ?, updated_at = ?,"
            " locked_by = NULL WHERE id = ?",
            (error[:4000], now, now, job.id),
        )
        status = "failed"
    else:
        conn.execute(
            "UPDATE jobs SET status = 'pending', last_error = ?, run_after = ?, updated_at = ?,"
            " locked_by = NULL WHERE id = ?",
            (error[:4000], iso_in(backoff_seconds(job.attempts)), now, job.id),
        )
        status = "pending"
    return status


def defer(conn: sqlite3.Connection, job: Job, seconds: float, reason: str = "") -> None:
    """Put a claimed job back without spending an attempt."""
    conn.execute(
        "UPDATE jobs SET status = 'pending', attempts = MAX(attempts - 1, 0), run_after = ?,"
        " last_error = ?, updated_at = ?, locked_by = NULL WHERE id = ?",
        (iso_in(seconds), reason or None, iso_now(), job.id),
    )


def recover_stale(conn: sqlite3.Connection, older_than_s: float) -> int:
    """Return 'running' jobs whose lock is older than ``older_than_s`` to 'pending'."""
    cur = conn.execute(
        "UPDATE jobs SET status = 'pending', locked_by = NULL, updated_at = ?,"
        " last_error = 'worker stopped while running; retried'"
        " WHERE status = 'running' AND locked_at < ?",
        (iso_now(), iso_in(-older_than_s)),
    )
    return cur.rowcount


def cancel(conn: sqlite3.Connection, job_id: int) -> None:
    conn.execute(
        "UPDATE jobs SET status = 'cancelled', updated_at = ?, finished_at = ?"
        " WHERE id = ? AND status = 'pending'",
        (iso_now(), iso_now(), job_id),
    )


def counts(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status").fetchall()
    return {row[0]: row[1] for row in rows}


def prune_finished(conn: sqlite3.Connection, older_than_days: int = 30) -> int:
    cur = conn.execute(
        "DELETE FROM jobs WHERE status IN ('done','cancelled') AND finished_at < ?",
        (iso_in(-older_than_days * 86400),),
    )
    return cur.rowcount

from __future__ import annotations

import sqlite3

from doc_keeper.clock import iso_in
from doc_keeper.jobs import queue


def _status(conn: sqlite3.Connection, job_id: int) -> str:
    return conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()[0]


def test_dedupe_returns_live_job(conn: sqlite3.Connection) -> None:
    a = queue.enqueue(conn, "enrich", {"id": 1}, dedupe_key="enrich:1")
    b = queue.enqueue(conn, "enrich", {"id": 1}, dedupe_key="enrich:1")
    assert a == b
    job = queue.claim(conn, "w")
    assert job is not None
    queue.complete(conn, job.id)
    c = queue.enqueue(conn, "enrich", {"id": 1}, dedupe_key="enrich:1")
    assert c != a  # a finished job no longer blocks a new one


def test_claim_respects_priority_delay_and_kinds(conn: sqlite3.Connection) -> None:
    low = queue.enqueue(conn, "index", priority=200)
    high = queue.enqueue(conn, "upload", priority=10)
    queue.enqueue(conn, "upload", delay_s=3600)
    assert queue.claim(conn, "w", ["index"]).id == low
    assert queue.claim(conn, "w").id == high
    assert queue.claim(conn, "w") is None  # the delayed job is not ready
    assert queue.claim(conn, "w", []) is None


def test_claim_counts_attempt_and_payload_roundtrips(conn: sqlite3.Connection) -> None:
    queue.enqueue(conn, "upload", {"capture": 7, "pages": [1, 2]})
    job = queue.claim(conn, "w")
    assert job.attempts == 1
    assert job.payload == {"capture": 7, "pages": [1, 2]}


def test_fail_retries_with_backoff_then_gives_up(conn: sqlite3.Connection) -> None:
    job_id = queue.enqueue(conn, "upload", max_attempts=2)
    job = queue.claim(conn, "w")
    assert queue.fail(conn, job, "boom") == "pending"
    run_after = conn.execute("SELECT run_after FROM jobs WHERE id=?", (job_id,)).fetchone()[0]
    assert run_after > iso_in(20)
    conn.execute("UPDATE jobs SET run_after = ? WHERE id = ?", (iso_in(-1), job_id))
    job = queue.claim(conn, "w")
    assert job.attempts == 2
    assert queue.fail(conn, job, "boom again") == "failed"
    assert _status(conn, job_id) == "failed"


def test_permanent_failure_skips_retries(conn: sqlite3.Connection) -> None:
    job_id = queue.enqueue(conn, "upload")
    queue.fail(conn, queue.claim(conn, "w"), "bad input", permanent=True)
    assert _status(conn, job_id) == "failed"


def test_defer_does_not_spend_an_attempt(conn: sqlite3.Connection) -> None:
    job_id = queue.enqueue(conn, "enrich")
    queue.defer(conn, queue.claim(conn, "w"), 0, "gpu busy")
    attempts = conn.execute("SELECT attempts FROM jobs WHERE id=?", (job_id,)).fetchone()[0]
    assert attempts == 0
    assert _status(conn, job_id) == "pending"


def test_recover_stale_requeues_dead_workers_jobs(conn: sqlite3.Connection) -> None:
    job_id = queue.enqueue(conn, "enrich")
    queue.claim(conn, "w")
    conn.execute("UPDATE jobs SET locked_at = ? WHERE id = ?", (iso_in(-7200), job_id))
    assert queue.recover_stale(conn, 1800) == 1
    assert _status(conn, job_id) == "pending"


def test_backoff_is_capped() -> None:
    assert queue.backoff_seconds(1) == 30
    assert queue.backoff_seconds(3) == 120
    assert queue.backoff_seconds(50) == queue.MAX_BACKOFF_S

from __future__ import annotations

import sqlite3

from doc_keeper.jobs import queue
from doc_keeper.jobs.runner import GateStatus, PermanentError, Registry, RetryLater, Runner


def _row(conn: sqlite3.Connection, job_id: int) -> sqlite3.Row:
    return conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def _runner(conn: sqlite3.Connection, registry: Registry, gate=None) -> Runner:
    return Runner(registry, conn, context={"seen": []}, gpu_gate=gate)


def test_success_marks_done_and_passes_context(conn: sqlite3.Connection) -> None:
    reg: Registry = Registry()

    @reg.register("echo")
    def echo(ctx, job):
        ctx["seen"].append(job.payload["n"])

    runner = _runner(conn, reg)
    job_id = queue.enqueue(conn, "echo", {"n": 5})
    assert runner.run_once() is True
    assert runner.context["seen"] == [5]
    assert _row(conn, job_id)["status"] == "done"
    assert runner.run_once() is False


def test_retry_later_and_permanent_and_crash(conn: sqlite3.Connection) -> None:
    reg: Registry = Registry()

    @reg.register("later")
    def later(ctx, job):
        raise RetryLater(120, "paperless still consuming")

    @reg.register("never")
    def never(ctx, job):
        raise PermanentError("file is not a document")

    @reg.register("crash")
    def crash(ctx, job):
        raise ValueError("unexpected")

    runner = _runner(conn, reg)
    a = queue.enqueue(conn, "later", priority=1)
    b = queue.enqueue(conn, "never", priority=2)
    c = queue.enqueue(conn, "crash", priority=3)
    for _ in range(3):
        runner.run_once()
    assert (_row(conn, a)["status"], _row(conn, a)["attempts"]) == ("pending", 0)
    assert _row(conn, b)["status"] == "failed"
    assert _row(conn, c)["status"] == "pending"
    assert "ValueError" in _row(conn, c)["last_error"]


def test_gpu_jobs_wait_for_the_gate(conn: sqlite3.Connection) -> None:
    reg: Registry = Registry()
    ran = []

    @reg.register("enrich", needs_gpu=True)
    def enrich(ctx, job):
        ran.append(job.id)

    busy = _runner(conn, reg, gate=lambda: GateStatus(False, "util 90%"))
    job_id = queue.enqueue(conn, "enrich")
    busy.run_once()
    row = _row(conn, job_id)
    assert ran == [] and row["status"] == "pending" and row["attempts"] == 0
    assert "util 90%" in row["last_error"]

    conn.execute("UPDATE jobs SET run_after = '2000-01-01T00:00:00.000Z'")
    _runner(conn, reg, gate=lambda: GateStatus(True)).run_once()
    assert ran == [job_id]


def test_duplicate_registration_is_rejected() -> None:
    reg: Registry = Registry()
    reg.register("x")(lambda c, j: None)
    try:
        reg.register("x")(lambda c, j: None)
    except ValueError:
        pass
    else:
        raise AssertionError("duplicate handler accepted")

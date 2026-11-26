"""Capture operations used by the web UI (and later the agent): status wording and retry."""

from __future__ import annotations

import sqlite3

from doc_keeper.capture import repo
from doc_keeper.db.connection import transaction
from doc_keeper.jobs import queue

# Owner-facing wording for each capture status: (label, tone) where tone picks the chip color.
STATUS_LABELS: dict[str, tuple[str, str]] = {
    "staged": ("Received", "info"),
    "uploading": ("Sending to vault", "info"),
    "consuming": ("Filing", "info"),
    "filed": ("Filed", "good"),
    "duplicate": ("Already archived", "muted"),
    "failed": ("Needs attention", "bad"),
}
IN_PROGRESS = frozenset({"staged", "uploading", "consuming"})


def retry(conn: sqlite3.Connection, capture_id: int) -> bool:
    """Send a failed capture again. Returns False if it is not in a retryable state."""
    capture = repo.get(conn, capture_id)
    if capture is None or capture.status != "failed":
        return False
    with transaction(conn):
        repo.reset_for_retry(conn, capture_id)
        queue.enqueue(
            conn,
            "upload",
            {"capture_id": capture_id},
            dedupe_key=f"upload:{capture_id}",
            priority=10,
            max_attempts=8,
        )
    return True


def any_in_progress(captures: list[repo.Capture]) -> bool:
    return any(c.status in IN_PROGRESS for c in captures)

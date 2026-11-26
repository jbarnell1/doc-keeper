"""System status: is the vault reachable, is the worker alive, what is queued."""

from __future__ import annotations

import json
import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from doc_keeper.backup import jobs as backup_jobs
from doc_keeper.clock import parse_iso, utcnow
from doc_keeper.db import state
from doc_keeper.jobs import queue
from doc_keeper.paperless.client import PaperlessClient
from doc_keeper.web.deps import get_conn, get_paperless
from doc_keeper.web.render import page

router = APIRouter()
WORKER_STALE_S = 30


def worker_health(conn: sqlite3.Connection) -> dict[str, Any]:
    raw = state.get(conn, state.WORKER_HEARTBEAT)
    if not raw:
        return {"alive": False, "detail": "never started"}
    beat = json.loads(raw)
    age = (utcnow() - parse_iso(beat["at"])).total_seconds()
    alive = age < WORKER_STALE_S
    detail = f"working on {beat['current']}" if beat.get("current") else "idle"
    return {"alive": alive, "detail": detail if alive else f"no heartbeat for {int(age)}s"}


@router.get("/status", response_class=HTMLResponse)
def status_page(
    request: Request,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    paperless: Annotated[PaperlessClient, Depends(get_paperless)],
) -> HTMLResponse:
    supervisor = request.app.state.supervisor
    failed = conn.execute(
        "SELECT id, kind, last_error, updated_at FROM jobs WHERE status = 'failed'"
        " ORDER BY updated_at DESC LIMIT 10"
    ).fetchall()
    return page(
        request,
        "status.html",
        active="settings",
        vault_ok=paperless.ping(),
        worker=worker_health(conn),
        jobs=queue.counts(conn),
        failed_jobs=failed,
        children=supervisor.status() if supervisor else [],
        vault_url=request.app.state.settings.paperless_public_url,
        backup=backup_jobs.last(conn, backup_jobs.LAST_BACKUP),
        maintenance=backup_jobs.last(conn, backup_jobs.LAST_MAINTENANCE),
        readback=backup_jobs.last(conn, backup_jobs.LAST_CHECK),
        b2=bool(request.app.state.settings.restic_b2_repo),
    )

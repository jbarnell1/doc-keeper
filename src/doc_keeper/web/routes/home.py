"""Home screen: capture shortcut, recent captures with live status, activity."""

from __future__ import annotations

import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from doc_keeper import reminders
from doc_keeper.capture import repo, service
from doc_keeper.documents import repo as documents
from doc_keeper.inventory import suggestions
from doc_keeper.web.deps import get_conn
from doc_keeper.web.render import page, partial

router = APIRouter()


def _captures_context(conn: sqlite3.Connection) -> dict[str, object]:
    captures = repo.recent(conn, 15)
    return {
        "captures": captures,
        "labels": service.STATUS_LABELS,
        "polling": service.any_in_progress(captures),
    }


@router.get("/", response_class=HTMLResponse)
def home(request: Request, conn: Annotated[sqlite3.Connection, Depends(get_conn)]) -> HTMLResponse:
    return page(
        request,
        "home.html",
        active="home",
        review=documents.needing_review(conn, 10),
        upcoming=reminders.upcoming(conn)[:6],
        suggestions=suggestions.pending(conn, limit=5),
        next_url="/",
        **_captures_context(conn),
    )


@router.get("/partials/captures", response_class=HTMLResponse)
def captures_partial(
    request: Request, conn: Annotated[sqlite3.Connection, Depends(get_conn)]
) -> HTMLResponse:
    return partial(request, "partials/captures.html", **_captures_context(conn))

"""Documents tab: browse with filters, or search (words, numbers and meaning)."""

from __future__ import annotations

import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from doc_keeper import vocab
from doc_keeper.config import Settings
from doc_keeper.llm.ollama import OllamaClient
from doc_keeper.search import hybrid
from doc_keeper.web.deps import get_conn, get_settings
from doc_keeper.web.render import page, partial

router = APIRouter()
PAGE_SIZE = 30
EXPIRING_DAYS = 90
GROUPS = sorted(
    {t.group for t in vocab.DOC_TYPES}, key=lambda g: [t.group for t in vocab.DOC_TYPES].index(g)
)


def _filters(group: str | None, expiring: bool, year: int | None) -> hybrid.Filters:
    return hybrid.Filters(
        group=group if group in GROUPS else None,
        expiring_days=EXPIRING_DAYS if expiring else None,
        year=year,
    )


def _embedder(request: Request, settings: Settings) -> hybrid.Embedder:
    client: OllamaClient = request.app.state.ollama

    def embed(text: str) -> list[float]:
        return client.embed(settings.embed_model, [text], dimensions=settings.embed_dims)[0]

    return embed


def _results(
    request: Request,
    conn: sqlite3.Connection,
    settings: Settings,
    q: str,
    group: str | None,
    expiring: bool,
    year: int | None,
    offset: int,
) -> dict[str, Any]:
    filters = _filters(group, expiring, year)
    if q.strip():
        hits = hybrid.search(
            conn, q, embed=_embedder(request, settings), filters=filters, limit=PAGE_SIZE
        )
        return {"mode": "search", "hits": hits, "rows": [], "more": False}
    rows = hybrid.browse(conn, filters, limit=PAGE_SIZE + 1, offset=offset)
    return {
        "mode": "browse",
        "hits": [],
        "rows": rows[:PAGE_SIZE],
        "more": len(rows) > PAGE_SIZE,
        "next_offset": offset + PAGE_SIZE,
    }


def _context(q: str, group: str | None, expiring: bool, year: int | None) -> dict[str, Any]:
    return {
        "q": q,
        "group": group,
        "expiring": expiring,
        "year": year,
        "groups": GROUPS,
        "type_label": lambda slug: vocab.doc_type_for(slug).label if slug else "Not read yet",
    }


@router.get("/documents", response_class=HTMLResponse)
def documents_page(
    request: Request,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    settings: Annotated[Settings, Depends(get_settings)],
    q: str = "",
    group: str | None = None,
    expiring: bool = False,
    year: int | None = None,
) -> HTMLResponse:
    return page(
        request,
        "documents.html",
        active="documents",
        **_context(q, group, expiring, year),
        **_results(request, conn, settings, q, group, expiring, year, 0),
    )


@router.get("/partials/documents", response_class=HTMLResponse)
def documents_partial(
    request: Request,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    settings: Annotated[Settings, Depends(get_settings)],
    q: str = "",
    group: str | None = None,
    expiring: bool = False,
    year: int | None = None,
    offset: int = 0,
) -> HTMLResponse:
    return partial(
        request,
        "partials/documents.html",
        **_context(q, group, expiring, year),
        **_results(request, conn, settings, q, group, expiring, year, offset),
    )

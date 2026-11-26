"""Keeper web app (FastAPI). Served by uvicorn with ``--root-path /docs`` behind tailscale serve.

    uvicorn doc_keeper.web.app:create_app --factory --host 127.0.0.1 --port 8021 --root-path /docs

Tailscale strips ``/docs`` before forwarding, so routes live at the root and ``root_path`` is used
only to build URLs (ADR-002). The app supervises the worker and MCP processes (ADR-010) unless
``DK_NO_CHILDREN=1`` (tests, one-off runs).
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.staticfiles import StaticFiles

from doc_keeper import log
from doc_keeper.config import Settings, get_settings
from doc_keeper.db.connection import session
from doc_keeper.db.migrate import migrate
from doc_keeper.llm.ollama import OllamaClient
from doc_keeper.paperless.client import PaperlessClient
from doc_keeper.paperless.taxonomy import Taxonomy
from doc_keeper.supervisor import Child, Supervisor
from doc_keeper.web.render import STATIC_DIR
from doc_keeper.web.routes import (
    ask,
    browse,
    capture,
    documents,
    home,
    plans,
    pwa,
    status,
    things,
)
from doc_keeper.web.routes import settings as settings_routes


def _children(settings: Settings) -> list[Child]:
    log_dir = settings.state_dir / "logs"
    return [
        Child.python_module("worker", "doc_keeper.worker", log_dir),
        Child.python_module("mcp", "doc_keeper.agent.mcp_server", log_dir),
    ]


def create_app(
    settings: Settings | None = None,
    *,
    paperless: PaperlessClient | None = None,
    ollama: OllamaClient | None = None,
    start_children: bool | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    if start_children is None:
        start_children = os.environ.get("DK_NO_CHILDREN") != "1"

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        log.setup("web")
        with session(settings.db_path) as conn:
            migrate(conn)
        supervisor = Supervisor(_children(settings)) if start_children else None
        if supervisor:
            supervisor.start()
        app.state.supervisor = supervisor
        try:
            yield
        finally:
            if supervisor:
                supervisor.stop()
            app.state.paperless.close()
            app.state.ollama.close()

    app = FastAPI(
        title="Doc Keeper", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.state.settings = settings
    app.state.paperless = paperless or PaperlessClient(
        settings.paperless_url, settings.paperless_token.get_secret_value()
    )
    app.state.taxonomy = Taxonomy(app.state.paperless)
    # Short timeout: a search must not hang on a cold model; it falls back to text search.
    app.state.ollama = ollama or OllamaClient(settings.ollama_url, timeout=20, keep_alive="10m")
    app.state.supervisor = None

    @app.middleware("http")
    async def prefix_redirects(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Relative redirects ("/capture") must carry the mount prefix ("/docs/capture")."""
        response = await call_next(request)
        base = str(request.scope.get("root_path", "")).rstrip("/")
        location = response.headers.get("location")
        if (
            base
            and 300 <= response.status_code < 400
            and location
            and location.startswith("/")
            and not location.startswith("//")
            and not location.startswith(base + "/")
            and location != base
        ):
            response.headers["location"] = base + location
        return response

    @app.middleware("http")
    async def cache_policy(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Static assets are versioned (?v=) so they can be cached; pages never are."""
        response = await call_next(request)
        if request.url.path.endswith(("/sw.js", "/manifest.webmanifest")):
            response.headers["Cache-Control"] = "no-cache"
        elif "/static/" in request.url.path:
            response.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
        else:
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    app.mount("/static", StaticFiles(directory=Path(STATIC_DIR)), name="static")
    for router in (
        pwa.router,
        home.router,
        capture.router,
        browse.router,
        documents.router,
        plans.router,
        things.router,
        settings_routes.router,
        ask.router,
        status.router,
    ):
        app.include_router(router)
    return app

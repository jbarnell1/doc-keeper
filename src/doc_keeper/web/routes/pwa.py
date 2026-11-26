"""Installable-app plumbing: manifest, service worker, health check, share-target fallback."""

from __future__ import annotations

import sqlite3
import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

# request.form() yields Starlette's UploadFile; FastAPI's is a subclass, so isinstance fails.
from starlette.datastructures import UploadFile

from doc_keeper import filetypes
from doc_keeper.capture.staging import CaptureRejected, IncomingFile, stage_capture
from doc_keeper.config import Settings
from doc_keeper.web.deps import get_conn, get_settings
from doc_keeper.web.render import STATIC_DIR, base_path

router = APIRouter()

SHARE_ACCEPT = list(filetypes.ACCEPT)  # photos, PDFs, Office and email files (ADR-041)


@router.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/manifest.webmanifest")
def manifest(request: Request) -> JSONResponse:
    base = base_path(request)
    icons = f"{base}/static/icons"
    return JSONResponse(
        {
            # A distinct id + scope keeps Android treating this as its own app on a shared host.
            "id": "doc-keeper",
            "name": "Doc Keeper",
            "short_name": "Doc Keeper",
            "description": "Private archive for the household's documents and things.",
            "start_url": f"{base}/?source=pwa",
            "scope": f"{base}/",
            "display": "standalone",
            "orientation": "portrait-primary",
            "background_color": "#0c0f13",
            "theme_color": "#0c0f13",
            "categories": ["productivity", "utilities"],
            "icons": [
                {"src": f"{icons}/icon-192.png", "sizes": "192x192", "type": "image/png"},
                {"src": f"{icons}/icon-512.png", "sizes": "512x512", "type": "image/png"},
                {
                    "src": f"{icons}/icon-maskable-512.png",
                    "sizes": "512x512",
                    "type": "image/png",
                    "purpose": "maskable",
                },
                {"src": f"{icons}/icon.svg", "sizes": "any", "type": "image/svg+xml"},
            ],
            # Android's Share menu: photos and PDFs from any app land in the capture screen.
            "share_target": {
                "action": f"{base}/share-target",
                "method": "POST",
                "enctype": "multipart/form-data",
                "params": {
                    "title": "title",
                    "text": "text",
                    "files": [{"name": "files", "accept": SHARE_ACCEPT}],
                },
            },
            "shortcuts": [
                {
                    "name": "Capture a document",
                    "short_name": "Capture",
                    "url": f"{base}/capture",
                    "icons": [{"src": f"{icons}/icon-192.png", "sizes": "192x192"}],
                },
            ],
        },
        media_type="application/manifest+json",
    )


@router.get("/sw.js")
def service_worker(request: Request) -> FileResponse:
    return FileResponse(
        STATIC_DIR / "sw.js",
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": f"{base_path(request)}/"},
    )


@router.post("/share-target")
async def share_target_fallback(
    request: Request,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> RedirectResponse:
    """Used only when the service worker is not running (normally it intercepts the share and
    shows the capture screen first). Files are staged as-is so nothing shared is ever lost."""
    form = await request.form()
    uploads = [f for f in form.getlist("files") if isinstance(f, UploadFile)]
    if not uploads:
        return RedirectResponse("/capture?shared=none", status_code=303)
    title = str(form.get("title") or "").strip()
    try:
        result = stage_capture(
            conn,
            settings.staging_dir,
            client_id=str(uuid.uuid4()),
            source="share",
            hints={"title": title} if title else {},
            files=[IncomingFile(u.filename, u.file) for u in uploads],
            max_bytes=settings.upload_max_bytes,
        )
    except CaptureRejected as exc:
        return RedirectResponse(f"/capture?error={quote(str(exc))}", status_code=303)
    return RedirectResponse(f"/?shared={result.capture_id}", status_code=303)

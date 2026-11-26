"""Capture screen and the phone's upload API."""

from __future__ import annotations

import json
import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

# request.form() yields Starlette's UploadFile; FastAPI's is a subclass, so isinstance fails.
from starlette.datastructures import UploadFile

from doc_keeper import filetypes, vocab
from doc_keeper.capture import repo, service
from doc_keeper.capture.staging import MAX_FILES, CaptureRejected, IncomingFile, stage_capture
from doc_keeper.config import Settings
from doc_keeper.inventory import items, people
from doc_keeper.web.deps import get_conn, get_settings
from doc_keeper.web.render import page

router = APIRouter()

_HINT_KEYS = {"doc_type", "title", "note", "person_id", "item_id"}


def _clean_hints(raw: str | None) -> dict[str, Any]:
    """Keep only known hint keys with short string values; ignore anything else."""
    try:
        data = json.loads(raw or "{}")
    except json.JSONDecodeError:
        raise CaptureRejected("details were not valid JSON") from None
    if not isinstance(data, dict):
        raise CaptureRejected("details must be an object")
    hints = {k: str(v).strip()[:2000] for k, v in data.items() if k in _HINT_KEYS and v}
    if "doc_type" in hints and hints["doc_type"] not in vocab.DOC_TYPE_BY_SLUG:
        hints.pop("doc_type")
    for key in ("person_id", "item_id"):
        if key in hints and not hints[key].isdigit():
            hints.pop(key)
    return hints


@router.get("/capture", response_class=HTMLResponse)
def capture_page(
    request: Request, conn: Annotated[sqlite3.Connection, Depends(get_conn)]
) -> HTMLResponse:
    return page(
        request,
        "capture.html",
        active="capture",
        people=people.all_people(conn),
        things=items.list_items(conn),
        max_pages=MAX_FILES,
        accept=",".join(filetypes.ACCEPT),
        whole=",".join([*filetypes.WHOLE_FILE_MIMES, *filetypes.WHOLE_FILE_MIMES.values()]),
    )


@router.post("/api/captures")
async def create_capture(
    request: Request,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> JSONResponse:
    form = await request.form(max_files=60, max_fields=200)
    uploads = [f for f in form.getlist("files") if isinstance(f, UploadFile)]
    checksums = [str(s) for s in form.getlist("sha256")]
    try:
        if checksums and len(checksums) != len(uploads):
            raise CaptureRejected("one checksum per file is required")
        result = stage_capture(
            conn,
            settings.staging_dir,
            client_id=str(form.get("client_id") or ""),
            source=str(form.get("source") or "camera"),
            hints=_clean_hints(str(form.get("hints") or "{}")),
            files=[
                IncomingFile(u.filename, u.file, checksums[i] if checksums else None)
                for i, u in enumerate(uploads)
            ],
            max_bytes=settings.upload_max_bytes,
        )
    except CaptureRejected as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    finally:
        await form.close()
    return JSONResponse(
        {"client_id": result.client_id, "capture_id": result.capture_id, "status": result.status},
        status_code=201 if result.created else 200,
    )


@router.get("/api/captures/{client_id}")
def capture_status(
    client_id: str, conn: Annotated[sqlite3.Connection, Depends(get_conn)]
) -> JSONResponse:
    capture = repo.by_client_id(conn, client_id)
    if capture is None:
        return JSONResponse({"error": "unknown capture"}, status_code=404)
    label, tone = service.STATUS_LABELS[capture.status]
    return JSONResponse(
        {
            "client_id": client_id,
            "status": capture.status,
            "label": label,
            "tone": tone,
            "paperless_id": capture.paperless_id,
            "error": capture.error,
        }
    )


@router.post("/captures/{capture_id}/retry")
def retry_capture(
    capture_id: int, request: Request, conn: Annotated[sqlite3.Connection, Depends(get_conn)]
) -> Response:
    service.retry(conn, capture_id)
    if request.headers.get("hx-request"):
        return Response(status_code=204, headers={"HX-Trigger": "captures-changed"})
    return Response(status_code=303, headers={"Location": "/"})

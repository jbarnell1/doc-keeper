"""Document pages: preview, what Keeper read, review actions, original download."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import ValidationError
from starlette.background import BackgroundTask

from doc_keeper import vocab
from doc_keeper.config import Settings
from doc_keeper.documents import edit, links, page_images, repo, service
from doc_keeper.inventory import items, locations, people, subscriptions, suggestions
from doc_keeper.paperless.client import PaperlessClient, PaperlessError, PaperlessUnavailable
from doc_keeper.paperless.taxonomy import Taxonomy
from doc_keeper.web.deps import get_conn, get_paperless, get_settings, get_taxonomy
from doc_keeper.web.render import page, partial

router = APIRouter()


@router.get("/d/{paperless_id}", response_class=HTMLResponse)
def document_page(
    paperless_id: int,
    request: Request,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> HTMLResponse:
    view = service.detail(conn, paperless_id)
    if view is None:
        raise HTTPException(404, "Keeper does not know this document yet")
    return page(
        request,
        "document.html",
        active="documents",
        doc=view,
        vault_link=f"{settings.paperless_public_url}/documents/{paperless_id}/details",
        doc_people=people.for_document(conn, paperless_id),
        household=people.all_people(conn),
        things=items.for_document(conn, paperless_id),
        plans=subscriptions.for_document(conn, paperless_id),
        suggestions=suggestions.pending(conn, paperless_id),
        next_url=f"/d/{paperless_id}",
        roles=items.ROLES,
        saved=request.query_params.get("saved") == "1",
    )


@router.post("/d/{paperless_id}/people")
async def add_person(
    paperless_id: int,
    request: Request,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    paperless: Annotated[PaperlessClient, Depends(get_paperless)],
    taxonomy: Annotated[Taxonomy, Depends(get_taxonomy)],
) -> Response:
    form = await request.form()
    person = str(form.get("person_id") or "")
    if person.isdigit():
        links.link_person(conn, paperless, taxonomy, paperless_id, int(person))
    return Response(status_code=303, headers={"Location": f"/d/{paperless_id}"})


@router.post("/d/{paperless_id}/people/{person_id}/remove")
def remove_person(
    paperless_id: int,
    person_id: int,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    paperless: Annotated[PaperlessClient, Depends(get_paperless)],
    taxonomy: Annotated[Taxonomy, Depends(get_taxonomy)],
) -> Response:
    links.unlink_person(conn, paperless, taxonomy, paperless_id, person_id)
    return Response(status_code=303, headers={"Location": f"/d/{paperless_id}"})


@router.get("/d/{paperless_id}/new-thing", response_class=HTMLResponse)
def new_thing_from_document(
    paperless_id: int, request: Request, conn: Annotated[sqlite3.Connection, Depends(get_conn)]
) -> HTMLResponse:
    row = service.detail(conn, paperless_id)
    if row is None:
        raise HTTPException(404)
    return page(
        request,
        "thing_form.html",
        active="things",
        item=service.thing_draft(conn, paperless_id),
        item_id=None,
        link_document=paperless_id,
        link_role=links.role_for(row.row.doc_type),
        people=people.all_people(conn),
        places=locations.all_locations(conn),
        kinds=items.KINDS,
        statuses=items.STATUSES,
        roles=items.ROLES,
    )


@router.get("/d/{paperless_id}/thing-picker", response_class=HTMLResponse)
def thing_picker(
    paperless_id: int,
    request: Request,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    q: str = "",
) -> HTMLResponse:
    row = repo.get(conn, paperless_id)
    found = items.link_candidates(conn, paperless_id, q or None)
    return partial(
        request,
        "partials/thing_picker.html",
        paperless_id=paperless_id,
        things=found,
        roles=items.ROLES,
        default_role=links.role_for(row.doc_type if row else None),
    )


@router.get("/d/{paperless_id}/thumb")
def thumbnail(
    paperless_id: int, paperless: Annotated[PaperlessClient, Depends(get_paperless)]
) -> Response:
    try:
        content, media_type = paperless.thumbnail(paperless_id)
    except PaperlessError as exc:
        raise HTTPException(404) from exc
    return Response(
        content, media_type=media_type, headers={"Cache-Control": "private, max-age=86400"}
    )


@router.get("/d/{paperless_id}/pages")
def page_list(
    paperless_id: int,
    paperless: Annotated[PaperlessClient, Depends(get_paperless)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> JSONResponse:
    """What the full-screen viewer needs to lay a document out: the size of each page picture,
    and how many pages Keeper draws at most (ADR-049)."""
    try:
        sizes = page_images.page_sizes(paperless, settings, paperless_id)
    except PaperlessUnavailable as exc:
        raise HTTPException(503, "The vault is not answering") from exc
    except (LookupError, PaperlessError) as exc:
        raise HTTPException(404, "No pictures of this document") from exc
    return JSONResponse(
        {"pages": [{"w": w, "h": h} for w, h in sizes], "limit": page_images.MAX_PAGES}
    )


@router.get("/d/{paperless_id}/page/{page}")
def page_image(
    paperless_id: int,
    page: int,
    paperless: Annotated[PaperlessClient, Depends(get_paperless)],
    settings: Annotated[Settings, Depends(get_settings)],
    thumb: bool = False,
    sharp: bool = False,
) -> Response:
    """One page of the original as a picture (ADR-038), or a sharp copy for zooming (ADR-049)."""
    try:
        content = page_images.page_jpeg(
            paperless, settings, paperless_id, page, thumb=thumb, sharp=sharp
        )
    except (LookupError, PaperlessError) as exc:
        raise HTTPException(404, "No such page") from exc
    return Response(
        content, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=604800"}
    )


@router.get("/d/{paperless_id}/original")
def original(
    paperless_id: int, paperless: Annotated[PaperlessClient, Depends(get_paperless)]
) -> FileResponse:
    """The untouched original, streamed through Keeper so the phone needs no vault login."""
    work = Path(tempfile.mkdtemp(prefix="dk-dl-"))
    try:
        doc = paperless.document(paperless_id)
        meta = paperless.metadata(paperless_id)
        name = doc.original_file_name or f"document-{paperless_id}"
        path = paperless.download(paperless_id, work / "original")
    except PaperlessError as exc:
        shutil.rmtree(work, ignore_errors=True)
        raise HTTPException(404) from exc
    return FileResponse(
        path,
        media_type=meta.original_mime_type or "application/octet-stream",
        filename=name,
        background=BackgroundTask(shutil.rmtree, work, True),
    )


def _edit_input(form: Mapping[str, Any]) -> edit.DocumentEdit:
    data: dict[str, Any] = {
        k: v for k, v in form.items() if not k.startswith(("fact__", "new_fact"))
    }
    facts = {k.removeprefix("fact__"): str(v) for k, v in form.items() if k.startswith("fact__")}
    new_key, new_value = str(form.get("new_fact_key") or ""), str(form.get("new_fact_value") or "")
    if new_key and new_value.strip():
        facts[new_key] = new_value
    data["facts"] = facts
    return edit.DocumentEdit.model_validate(data)


def _edit_page(
    request: Request, conn: sqlite3.Connection, paperless_id: int, **extra: Any
) -> HTMLResponse:
    form = service.edit_form(conn, paperless_id)
    if form is None:
        raise HTTPException(404, "Keeper does not know this document yet")
    return page(
        request,
        "document_edit.html",
        active="documents",
        paperless_id=paperless_id,
        form=form,
        values={**form.values, **extra.pop("values", {})},
        doc_types=vocab.DOC_TYPES,
        **extra,
    )


@router.get("/d/{paperless_id}/edit", response_class=HTMLResponse)
def edit_document(
    paperless_id: int, request: Request, conn: Annotated[sqlite3.Connection, Depends(get_conn)]
) -> HTMLResponse:
    return _edit_page(request, conn, paperless_id)


@router.post("/d/{paperless_id}/edit", response_model=None)
async def save_document(
    paperless_id: int,
    request: Request,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    paperless: Annotated[PaperlessClient, Depends(get_paperless)],
    taxonomy: Annotated[Taxonomy, Depends(get_taxonomy)],
) -> Response | HTMLResponse:
    form = await request.form()
    try:
        data = _edit_input(form)
        edit.save(conn, paperless, taxonomy, paperless_id, data)
    except ValidationError as exc:
        error = "; ".join(str(e["msg"]).removeprefix("Value error, ") for e in exc.errors())
        return _edit_page(request, conn, paperless_id, values=dict(form), error=error)
    except LookupError as exc:
        raise HTTPException(404, "Keeper does not know this document yet") from exc
    except PaperlessError:
        return _edit_page(
            request,
            conn,
            paperless_id,
            values=dict(form),
            error="The vault could not be reached, so nothing was changed. Try again in a minute.",
        )
    return Response(status_code=303, headers={"Location": f"/d/{paperless_id}?saved=1"})


@router.post("/d/{paperless_id}/reviewed")
def reviewed(
    paperless_id: int,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
    paperless: Annotated[PaperlessClient, Depends(get_paperless)],
    taxonomy: Annotated[Taxonomy, Depends(get_taxonomy)],
) -> Response:
    service.mark_reviewed(conn, paperless, taxonomy, paperless_id)
    return Response(status_code=303, headers={"Location": f"/d/{paperless_id}"})


@router.post("/d/{paperless_id}/reread")
def reread(paperless_id: int, conn: Annotated[sqlite3.Connection, Depends(get_conn)]) -> Response:
    service.reread(conn, paperless_id)
    return Response(status_code=303, headers={"Location": f"/d/{paperless_id}"})

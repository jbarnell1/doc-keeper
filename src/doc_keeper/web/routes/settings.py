"""Settings: household members, places, owner knobs, and a link to system status."""

from __future__ import annotations

import sqlite3
from itertools import groupby
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response

from doc_keeper.db import settings as tunables
from doc_keeper.inventory import locations, people
from doc_keeper.paperless.client import PaperlessClient
from doc_keeper.web.deps import get_conn, get_paperless
from doc_keeper.web.render import page
from doc_keeper.web.routes.status import worker_health

router = APIRouter()
Conn = Annotated[sqlite3.Connection, Depends(get_conn)]


def _back(anchor: str, error: str | None = None) -> Response:
    from urllib.parse import quote

    query = f"?error={quote(error)}" if error else ""
    return Response(status_code=303, headers={"Location": f"/settings{query}#{anchor}"})


@router.get("/settings", response_class=HTMLResponse)
def settings_page(
    request: Request,
    conn: Conn,
    paperless: Annotated[PaperlessClient, Depends(get_paperless)],
    error: str | None = None,
) -> HTMLResponse:
    values = tunables.snapshot(conn)
    groups = [
        (name, list(specs))
        for name, specs in groupby(tunables.REGISTRY.values(), key=lambda t: t.group)
    ]
    return page(
        request,
        "settings.html",
        active="settings",
        people=people.all_people(conn),
        relationships=people.RELATIONSHIPS,
        places=locations.all_locations(conn),
        groups=groups,
        values=values,
        error=error,
        vault_ok=paperless.ping(),
        worker=worker_health(conn),
        vault_url=request.app.state.settings.paperless_public_url,
    )


@router.post("/settings/people")
async def add_person(request: Request, conn: Conn) -> Response:
    form = await request.form()
    try:
        people.create(
            conn,
            str(form.get("name") or ""),
            str(form.get("relationship") or "") or None,
            is_self=form.get("is_self") == "1",
        )
    except (ValueError, sqlite3.IntegrityError):
        return _back("people", "That name is empty or already in the household.")
    return _back("people")


@router.post("/settings/people/{person_id}")
async def update_person(person_id: int, request: Request, conn: Conn) -> Response:
    form = await request.form()
    try:
        people.update(
            conn,
            person_id,
            name=str(form.get("name") or ""),
            relationship=str(form.get("relationship") or "") or None,
            is_self=form.get("is_self") == "1",
            birth_date=str(form.get("birth_date") or "") or None,
            notes=str(form.get("notes") or "") or None,
        )
    except sqlite3.IntegrityError:
        return _back("people", "Another person already has that name.")
    return _back("people")


@router.post("/settings/people/{person_id}/delete")
def delete_person(person_id: int, conn: Conn) -> Response:
    people.delete(conn, person_id)
    return _back("people")


@router.post("/settings/places")
async def add_place(request: Request, conn: Conn) -> Response:
    form = await request.form()
    parent = str(form.get("parent_id") or "")
    try:
        locations.create(
            conn, str(form.get("name") or ""), int(parent) if parent.isdigit() else None
        )
    except ValueError as exc:
        return _back("places", str(exc))
    return _back("places")


@router.post("/settings/places/{location_id}/delete")
def delete_place(location_id: int, conn: Conn) -> Response:
    locations.delete(conn, location_id)
    return _back("places")


@router.post("/settings/email-test")
def email_test(request: Request, conn: Conn) -> Response:
    from doc_keeper.notify import alerts, mailer
    from doc_keeper.services import Services

    svc = Services(
        settings=request.app.state.settings,
        conn=conn,
        paperless=request.app.state.paperless,
        ollama=request.app.state.ollama,
    )
    try:
        alerts.send_test(svc)
    except (mailer.MailNotConfigured, OSError) as exc:
        return _back("knobs", f"Email failed: {exc}")
    return _back("knobs", "Test email sent")


@router.post("/settings/knobs")
async def save_knobs(request: Request, conn: Conn) -> Response:
    form = await request.form()
    for key, spec in tunables.REGISTRY.items():
        if isinstance(spec.default, bool):
            tunables.set_value(conn, key, form.get(key) == "1")
        elif key in form:
            try:
                tunables.set_value(conn, key, form[key])
            except (ValueError, TypeError):
                return _back("knobs", f"{spec.label}: not a valid value")
    return _back("knobs")

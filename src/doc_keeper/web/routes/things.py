"""Things tab: things, vehicles and property, their documents and their upkeep."""

from __future__ import annotations

import sqlite3
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import ValidationError

from doc_keeper import money, vocab
from doc_keeper.clock import local_today
from doc_keeper.documents import links
from doc_keeper.extract.schema import normalize_date
from doc_keeper.index.indexer import request_item_index
from doc_keeper.inventory import items, locations, maintenance, people
from doc_keeper.search import hybrid
from doc_keeper.web.deps import get_conn
from doc_keeper.web.render import page, partial

router = APIRouter()
Conn = Annotated[sqlite3.Connection, Depends(get_conn)]
TABS = (("thing", "Things"), ("vehicle", "Vehicles"), ("property", "Home"))


def _redirect(path: str) -> Response:
    return Response(status_code=303, headers={"Location": path})


def _choices(conn: sqlite3.Connection) -> dict[str, Any]:
    return {
        "people": people.all_people(conn),
        "places": locations.all_locations(conn),
        "kinds": items.KINDS,
        "statuses": items.STATUSES,
        "roles": items.ROLES,
    }


def _item_input(form: Any, kind: str) -> items.ItemInput:
    data = {k: v for k, v in form.items() if not k.startswith("attr_")}
    data["attrs"] = {k[5:]: v for k, v in form.items() if k.startswith("attr_")}
    data["kind"] = data.get("kind") or kind
    for key in ("location_id", "owner_person_id", "quantity"):
        if not str(data.get(key) or "").strip():
            data.pop(key, None)
    return items.ItemInput.model_validate(data)


def _error_text(exc: ValidationError) -> str:
    return "; ".join(str(e["msg"]).removeprefix("Value error, ") for e in exc.errors())


@router.get("/things", response_class=HTMLResponse)
def things_page(
    request: Request, conn: Conn, kind: str = "thing", q: str = "", status: str = "active"
) -> HTMLResponse:
    kind = kind if kind in items.KINDS else "thing"
    found = items.list_items(conn, kind=kind, status=status or None, text=q or None)
    paths = {loc.id: loc.path for loc in locations.all_locations(conn)}
    return page(
        request,
        "things.html",
        active="things",
        tabs=TABS,
        kind=kind,
        q=q,
        status=status,
        things=found,
        paths=paths,
        counts=items.counts_by_kind(conn),
        fmt=money.fmt,
    )


@router.get("/things/new", response_class=HTMLResponse)
def new_thing(request: Request, conn: Conn, kind: str = "thing") -> HTMLResponse:
    blank = {
        "kind": kind if kind in items.KINDS else "thing",
        "attrs": {},
        "quantity": 1,
        "status": "active",
    }
    return page(
        request, "thing_form.html", active="things", item=blank, item_id=None, **_choices(conn)
    )


@router.post("/things/new", response_model=None)
async def create_thing(request: Request, conn: Conn) -> Response | HTMLResponse:
    form = await request.form()
    try:
        data = _item_input(form, str(form.get("kind") or "thing"))
    except ValidationError as exc:
        return page(
            request,
            "thing_form.html",
            active="things",
            item=dict(form),
            item_id=None,
            error=_error_text(exc),
            **_choices(conn),
        )
    item_id = items.create(conn, data)
    request_item_index(conn, item_id)
    if doc := form.get("link_document"):
        links.link_item(conn, int(str(doc)), item_id, str(form.get("link_role") or "other"))
    return _redirect(f"/things/{item_id}")


def _get_item(conn: sqlite3.Connection, item_id: int) -> items.Item:
    item = items.get(conn, item_id)
    if item is None:
        raise HTTPException(404, "No such thing")
    return item


@router.get("/things/{item_id}", response_class=HTMLResponse)
def thing_page(item_id: int, request: Request, conn: Conn) -> HTMLResponse:
    item = _get_item(conn, item_id)
    owner = people.get(conn, item.owner_person_id) if item.owner_person_id else None
    return page(
        request,
        "thing.html",
        active="things",
        item=item,
        owner=owner,
        place=locations.path_of(conn, item.location_id),
        documents=items.documents_for(conn, item_id),
        plans=maintenance.plans_for(conn, item_id),
        log=maintenance.log_for(conn, item_id),
        fmt=money.fmt,
        roles=items.ROLES,
        today=local_today().isoformat(),
        type_label=vocab.type_label,
    )


@router.get("/things/{item_id}/edit", response_class=HTMLResponse)
def edit_thing(item_id: int, request: Request, conn: Conn) -> HTMLResponse:
    item = _get_item(conn, item_id)
    values = item.as_input()
    for key in ("purchase_price_cents", "value_cents", "sold_price_cents"):
        values[key] = f"{values[key] / 100:.2f}" if values[key] is not None else ""
    return page(
        request, "thing_form.html", active="things", item=values, item_id=item_id, **_choices(conn)
    )


@router.post("/things/{item_id}/edit", response_model=None)
async def update_thing(item_id: int, request: Request, conn: Conn) -> Response | HTMLResponse:
    current = _get_item(conn, item_id)
    form = await request.form()
    try:
        data = _item_input(form, current.kind)
    except ValidationError as exc:
        return page(
            request,
            "thing_form.html",
            active="things",
            item=dict(form),
            item_id=item_id,
            error=_error_text(exc),
            **_choices(conn),
        )
    items.update(conn, item_id, data)
    request_item_index(conn, item_id)
    return _redirect(f"/things/{item_id}")


@router.post("/things/{item_id}/delete")
def delete_thing(item_id: int, conn: Conn) -> Response:
    kind = _get_item(conn, item_id).kind
    items.delete(conn, item_id)
    request_item_index(conn, item_id)  # removes its search chunks
    return _redirect(f"/things?kind={kind}")


@router.post("/things/{item_id}/documents")
async def link_document(item_id: int, request: Request, conn: Conn) -> Response:
    form = await request.form()
    _get_item(conn, item_id)
    links.link_item(conn, int(str(form["paperless_id"])), item_id, str(form.get("role") or "other"))
    return _redirect(str(form.get("next") or f"/things/{item_id}"))


@router.post("/things/{item_id}/documents/{paperless_id}/remove")
async def unlink_document(
    item_id: int, paperless_id: int, request: Request, conn: Conn
) -> Response:
    form = await request.form()
    links.unlink_item(conn, paperless_id, item_id, str(form.get("role") or "other"))
    return _redirect(str(form.get("next") or f"/things/{item_id}"))


@router.get("/things/{item_id}/doc-picker", response_class=HTMLResponse)
def doc_picker(item_id: int, request: Request, conn: Conn, q: str = "") -> HTMLResponse:
    _get_item(conn, item_id)
    linked = {d["paperless_id"] for d in items.documents_for(conn, item_id)}
    return partial(
        request,
        "partials/doc_picker.html",
        item_id=item_id,
        rows=hybrid.pick_list(conn, q, exclude=linked),
        roles=items.ROLES,
        role_for=links.role_for,
        type_label=vocab.type_label,
    )


@router.post("/things/{item_id}/plans")
async def add_plan(item_id: int, request: Request, conn: Conn) -> Response:
    form = await request.form()
    every = int(str(form.get("every") or 0) or 0)
    unit_days = {"days": 1, "weeks": 7, "months": 30, "years": 365}.get(str(form.get("unit")), 0)
    miles = str(form.get("miles") or "").replace(",", "")
    try:
        maintenance.add_plan(
            conn,
            item_id,
            str(form.get("name") or ""),
            interval_days=every * unit_days or None,
            interval_miles=int(miles) if miles.isdigit() else None,
            last_done_on=normalize_date(form.get("last_done_on")),
        )
    except ValueError as exc:
        return _redirect(f"/things/{item_id}?error={quote(str(exc))}#upkeep")
    return _redirect(f"/things/{item_id}#upkeep")


@router.post("/things/{item_id}/plans/{plan_id}/remove")
def remove_plan(item_id: int, plan_id: int, conn: Conn) -> Response:
    maintenance.delete_plan(conn, plan_id)
    return _redirect(f"/things/{item_id}#upkeep")


@router.post("/things/{item_id}/log")
async def log_work(item_id: int, request: Request, conn: Conn) -> Response:
    form = await request.form()
    odometer = str(form.get("odometer") or "").replace(",", "")
    plan = str(form.get("plan_id") or "")
    try:
        maintenance.log_work(
            conn,
            item_id,
            performed_on=normalize_date(form.get("performed_on")) or local_today().isoformat(),
            title=str(form.get("title") or ""),
            cost_cents=money.parse_cents(form.get("cost")),
            odometer=int(odometer) if odometer.isdigit() else None,
            notes=str(form.get("notes") or "") or None,
            plan_id=int(plan) if plan.isdigit() else None,
        )
    except ValueError as exc:
        return _redirect(f"/things/{item_id}?error={quote(str(exc))}#upkeep")
    request_item_index(conn, item_id)
    return _redirect(f"/things/{item_id}#upkeep")

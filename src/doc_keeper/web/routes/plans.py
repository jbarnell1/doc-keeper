"""Plans (policies, subscriptions, memberships...), suggestions, coming up, and the value report."""

from __future__ import annotations

import sqlite3
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import ValidationError

from doc_keeper import money, reminders, vocab
from doc_keeper.inventory import items, people, reports, subscriptions, suggestions
from doc_keeper.search import hybrid
from doc_keeper.web.deps import get_conn
from doc_keeper.web.render import page, partial

router = APIRouter()
Conn = Annotated[sqlite3.Connection, Depends(get_conn)]


def _redirect(path: str) -> Response:
    return Response(status_code=303, headers={"Location": path})


def _choices(conn: sqlite3.Connection) -> dict[str, Any]:
    return {
        "kinds": subscriptions.KINDS,
        "periods": subscriptions.PERIODS,
        "people": people.all_people(conn),
        "things": items.list_items(conn),
    }


def _plan_input(form: Any) -> subscriptions.PlanInput:
    data = dict(form)
    for key in ("item_id", "person_id"):
        if not str(data.get(key) or "").strip():
            data.pop(key, None)
    data["auto_renew"] = data.get("auto_renew") or "0"
    return subscriptions.PlanInput.model_validate(data)


def _errors(exc: ValidationError) -> str:
    return "; ".join(str(e["msg"]).removeprefix("Value error, ") for e in exc.errors())


# -- plans ----------------------------------------------------------------------------------------


@router.get("/plans", response_class=HTMLResponse)
def plans_page(request: Request, conn: Conn, status: str = "active") -> HTMLResponse:
    subscriptions.roll_forward(conn)
    found = subscriptions.list_plans(conn, status=status or None)
    return page(
        request,
        "plans.html",
        active="things",
        plans=found,
        status=status,
        yearly=subscriptions.yearly_total(found),
        kinds=subscriptions.KINDS,
        periods=subscriptions.PERIODS,
        fmt=money.fmt,
    )


@router.get("/plans/new", response_class=HTMLResponse)
def new_plan(request: Request, conn: Conn, kind: str = "subscription") -> HTMLResponse:
    return page(
        request,
        "plan_form.html",
        active="things",
        plan={"kind": kind, "period": "monthly", "auto_renew": True, "status": "active"},
        plan_id=None,
        **_choices(conn),
    )


@router.post("/plans/new", response_model=None)
async def create_plan(request: Request, conn: Conn) -> Response | HTMLResponse:
    form = await request.form()
    try:
        plan_id = subscriptions.create(conn, _plan_input(form))
    except ValidationError as exc:
        return page(
            request,
            "plan_form.html",
            active="things",
            plan=dict(form),
            plan_id=None,
            error=_errors(exc),
            **_choices(conn),
        )
    if doc := form.get("link_document"):
        subscriptions.link_document(conn, plan_id, int(str(doc)), "policy")
    return _redirect(f"/plans/{plan_id}")


def _get(conn: sqlite3.Connection, plan_id: int) -> subscriptions.Plan:
    plan = subscriptions.get(conn, plan_id)
    if plan is None:
        raise HTTPException(404, "No such plan")
    return plan


@router.get("/plans/{plan_id}", response_class=HTMLResponse)
def plan_page(plan_id: int, request: Request, conn: Conn) -> HTMLResponse:
    plan = _get(conn, plan_id)
    thing = items.get(conn, plan.item_id) if plan.item_id else None
    person = people.get(conn, plan.person_id) if plan.person_id else None
    return page(
        request,
        "plan.html",
        active="things",
        plan=plan,
        thing=thing,
        person=person,
        documents=subscriptions.documents_for(conn, plan_id),
        fmt=money.fmt,
        kinds=subscriptions.KINDS,
        periods=subscriptions.PERIODS,
        roles=subscriptions.ROLES,
        type_label=vocab.type_label,
    )


@router.get("/plans/{plan_id}/edit", response_class=HTMLResponse)
def edit_plan(plan_id: int, request: Request, conn: Conn) -> HTMLResponse:
    values = _get(conn, plan_id).as_input()
    if values["cost_cents"] is not None:
        values["cost_cents"] = f"{values['cost_cents'] / 100:.2f}"
    return page(
        request, "plan_form.html", active="things", plan=values, plan_id=plan_id, **_choices(conn)
    )


@router.post("/plans/{plan_id}/edit", response_model=None)
async def update_plan(plan_id: int, request: Request, conn: Conn) -> Response | HTMLResponse:
    _get(conn, plan_id)
    form = await request.form()
    try:
        subscriptions.update(conn, plan_id, _plan_input(form))
    except ValidationError as exc:
        return page(
            request,
            "plan_form.html",
            active="things",
            plan=dict(form),
            plan_id=plan_id,
            error=_errors(exc),
            **_choices(conn),
        )
    return _redirect(f"/plans/{plan_id}")


@router.post("/plans/{plan_id}/delete")
def delete_plan(plan_id: int, conn: Conn) -> Response:
    subscriptions.delete(conn, plan_id)
    return _redirect("/plans")


@router.post("/plans/{plan_id}/documents")
async def link_plan_document(plan_id: int, request: Request, conn: Conn) -> Response:
    form = await request.form()
    subscriptions.link_document(
        conn, plan_id, int(str(form["paperless_id"])), str(form.get("role") or "policy")
    )
    return _redirect(str(form.get("next") or f"/plans/{plan_id}"))


@router.post("/plans/{plan_id}/documents/{paperless_id}/remove")
async def unlink_plan_document(
    plan_id: int, paperless_id: int, request: Request, conn: Conn
) -> Response:
    form = await request.form()
    subscriptions.unlink_document(conn, plan_id, paperless_id, str(form.get("role") or "policy"))
    return _redirect(f"/plans/{plan_id}")


@router.get("/plans/{plan_id}/doc-picker", response_class=HTMLResponse)
def plan_doc_picker(plan_id: int, request: Request, conn: Conn, q: str = "") -> HTMLResponse:
    linked = {d["paperless_id"] for d in subscriptions.documents_for(conn, plan_id)}
    return partial(
        request,
        "partials/plan_doc_picker.html",
        plan_id=plan_id,
        rows=hybrid.pick_list(conn, q, exclude=linked, filters=hybrid.Filters(group="Insurance")),
        roles=subscriptions.ROLES,
        type_label=vocab.type_label,
    )


# -- suggestions ----------------------------------------------------------------------------------


@router.post("/suggestions/{suggestion_id}/accept")
async def accept_suggestion(suggestion_id: int, request: Request, conn: Conn) -> Response:
    try:
        kind, record_id = suggestions.accept(conn, suggestion_id)
    except (ValueError, ValidationError) as exc:
        return _redirect(f"/?error={quote(str(exc)[:200])}")
    return _redirect(f"/things/{record_id}" if kind == "item" else f"/plans/{record_id}")


@router.post("/suggestions/{suggestion_id}/dismiss")
async def dismiss_suggestion(suggestion_id: int, request: Request, conn: Conn) -> Response:
    form = await request.form()
    suggestions.dismiss(conn, suggestion_id)
    return _redirect(str(form.get("next") or "/"))


@router.get("/suggestions/{suggestion_id}/edit", response_class=HTMLResponse)
def edit_suggestion(suggestion_id: int, request: Request, conn: Conn) -> HTMLResponse:
    """Open the suggestion as a pre-filled form instead of accepting it as is."""
    s = suggestions.get(conn, suggestion_id)
    if s is None or s.kind not in ("new_item", "new_vehicle", "new_subscription"):
        raise HTTPException(404)
    suggestions.dismiss(conn, suggestion_id)  # the form replaces the suggestion
    p = dict(s.payload)
    if s.kind == "new_subscription":
        if p.get("cost_cents"):
            p["cost_cents"] = f"{p['cost_cents'] / 100:.2f}"
        return page(
            request,
            "plan_form.html",
            active="things",
            plan=p,
            plan_id=None,
            link_document=s.paperless_id,
            **_choices(conn),
        )
    if p.get("purchase_price_cents"):
        p["purchase_price_cents"] = f"{p['purchase_price_cents'] / 100:.2f}"
    p["kind"] = "vehicle" if s.kind == "new_vehicle" else "thing"
    p.setdefault("attrs", {})
    from doc_keeper.inventory import locations

    return page(
        request,
        "thing_form.html",
        active="things",
        item=p,
        item_id=None,
        link_document=s.paperless_id,
        link_role=p.get("role", "other"),
        people=people.all_people(conn),
        places=locations.all_locations(conn),
        kinds=items.KINDS,
        statuses=items.STATUSES,
        roles=items.ROLES,
    )


# -- coming up ------------------------------------------------------------------------------------


@router.get("/reminders", response_class=HTMLResponse)
def reminders_page(request: Request, conn: Conn, days: int = 365) -> HTMLResponse:
    return page(
        request,
        "reminders.html",
        active="home",
        upcoming=reminders.upcoming(conn, within_days=min(max(days, 7), 3650)),
        days=days,
    )


@router.post("/reminders/{source}/{source_id}/{due_on}/{action}")
async def reminder_action(
    source: str, source_id: int, due_on: str, action: str, request: Request, conn: Conn
) -> Response:
    form = await request.form()
    if action == "done":
        reminders.mark_done(conn, source, source_id, due_on)
    elif action == "snooze":
        reminders.snooze(conn, source, source_id, due_on, int(str(form.get("days") or 7)))
    else:
        raise HTTPException(404)
    return _redirect(str(form.get("next") or "/reminders"))


# -- value report ---------------------------------------------------------------------------------


@router.get("/things/report", response_class=HTMLResponse)
def value_report(request: Request, conn: Conn) -> HTMLResponse:
    return page(request, "report.html", active="things", report=reports.build(conn), fmt=money.fmt)


@router.get("/things/report.csv")
def value_report_csv(conn: Conn) -> Response:
    return Response(
        reports.to_csv(reports.build(conn)),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="household-inventory.csv"'},
    )

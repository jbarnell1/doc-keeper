"""Keeper's MCP tools (ADR-016, ADR-032): few, typed, built on the same services as the web UI.

Each tool opens its own database connection (the MCP server is its own process), returns plain
JSON, and masks Social Security and long account numbers in any text it returns. Docstrings are
the tool descriptions the model reads, so they say when to use each tool.
"""

from __future__ import annotations

import re
from typing import Any

from doc_keeper import reminders, vocab
from doc_keeper.config import get_settings
from doc_keeper.db.connection import session
from doc_keeper.documents import links
from doc_keeper.documents import service as documents
from doc_keeper.extract.schema import normalize_date
from doc_keeper.inventory import items, locations, maintenance, people, subscriptions
from doc_keeper.llm.ollama import OllamaClient
from doc_keeper.money import fmt, parse_cents
from doc_keeper.search import hybrid

_SSN = re.compile(r"\b\d{3}-\d{2}-(\d{4})\b")
_LONG_NUMBER = re.compile(r"\b\d{12,19}\b")
TEXT_LIMIT = 2500
PASSAGE_LIMIT = 4200  # leaves room for the rest of get_document within the loop's result cap


def mask(text: str | None) -> str:
    text = _SSN.sub(r"***-**-\1", text or "")
    return _LONG_NUMBER.sub(lambda m: "••••" + m.group(0)[-4:], text)


def _link(path: str) -> str:
    return get_settings().public_url.rstrip("/") + path


def _embedder() -> hybrid.Embedder:
    settings = get_settings()
    client = OllamaClient(settings.ollama_url, timeout=20, keep_alive="10m")

    def embed(text: str) -> list[float]:
        return client.embed(settings.embed_model, [text], dimensions=settings.embed_dims)[0]

    return embed


def _resolve_thing(
    conn: Any, thing: str, *, by_meaning: bool = False
) -> tuple[items.Item | None, list[dict[str, Any]]]:
    """A thing by id, name, or the words of its name, brand, model or serial; reads may also go
    by meaning ("coffee maker"). Returns (item, []) or (None, candidates with ids).

    Writes (log_upkeep, link_document_to_thing) pass by_meaning=False: they only act on a thing
    the owner's words clearly name.
    """
    if thing.strip().isdigit():
        return items.get(conn, int(thing)), []
    found = items.list_items(conn, status=None, text=thing)
    exact = [i for i in found if i.name.casefold() == thing.strip().casefold()]
    if len(exact) == 1 or len(found) == 1:
        return (exact or found)[0], []
    scored = items.match(conn, thing)
    if scored and (len(scored) == 1 or scored[0][0] > scored[1][0]):
        return scored[0][1], []
    candidates = [i for _, i in scored] or found
    if not candidates and by_meaning:
        _, hits = hybrid.search_all(conn, thing, embed=_embedder(), limit=5)
        if len(hits) == 1:
            return items.get(conn, hits[0].item_id), []
        candidates = [i for h in hits if (i := items.get(conn, h.item_id))]
    return None, [{"id": i.id, "name": i.name, "details": i.subtitle} for i in candidates[:8]]


def _no_match(thing: str, candidates: list[dict[str, Any]]) -> dict[str, Any]:
    hint = (
        "Call get_thing again with the id of the right candidate."
        if candidates
        else "Nothing matched those words. Try search with other words before saying it is missing."
    )
    return {"error": f"no single thing matches {thing!r}", "candidates": candidates, "next": hint}


def search(query: str, limit: int = 8) -> dict[str, Any]:
    """Find documents and things by words, numbers (serial, policy, license numbers) and meaning.
    Use this first for any question about the household's papers or possessions."""
    with session() as conn:
        docs, things = hybrid.search_all(conn, query, embed=_embedder(), limit=min(limit, 15))
    return {
        "documents": [
            {
                "id": d.paperless_id,
                "title": d.title,
                "type": vocab.doc_type_for(d.doc_type).label if d.doc_type else None,
                "from": d.correspondent,
                "date": d.created_date,
                "expires": d.expires_on,
                "excerpt": mask("".join(text for text, _ in d.snippet)),
            }
            for d in docs
        ],
        "things": [
            {"id": t.item_id, "name": t.name, "kind": t.kind, "details": t.subtitle} for t in things
        ],
    }


def get_document(document_id: int, about: str = "") -> dict[str, Any]:
    """Everything known about one document: type, dates, amount, numbers, people, the things and
    plans it belongs to, and its text. Use after search when you need details to answer. Set
    `about` to what you need from a long document (for example "cleaning steps", "descaling",
    "deductible") to get the passages about it from anywhere in the document instead of only
    its beginning."""
    with session() as conn:
        view = documents.detail(conn, document_id)
        if view is None:
            return {"error": f"no document {document_id}"}
        row = view.row
        found = (
            hybrid.passages(conn, document_id, about, embed=_embedder()) if about.strip() else []
        )
        if found:
            parts = (
                f"[page {page}] {chunk}" if page else f"[part {seq}] {chunk}"
                for seq, page, chunk in sorted(found)  # reading order
            )
            text = "\n\n".join(parts)[:PASSAGE_LIMIT]
        else:
            text = conn.execute(
                "SELECT group_concat(text, ' ') FROM (SELECT text FROM chunks WHERE owner_kind ="
                " 'document' AND owner_id = ? AND seq > 0 ORDER BY seq LIMIT 3)",
                (document_id,),
            ).fetchone()[0]
            text = (text or "")[:TEXT_LIMIT]
        return {
            "id": document_id,
            "title": row.title,
            "type": view.type_label,
            "from": row.correspondent,
            "date": row.created_date,
            "issued": row.issued_on,
            "expires": row.expires_on,
            "amount": view.amount,
            "summary": row.summary,
            "facts": {f.label: mask(f.value) for f in view.facts},
            "people": [p.name for p in people.for_document(conn, document_id)],
            "things": [
                {"id": t["id"], "name": t["name"], "role": t["role"]}
                for t in items.for_document(conn, document_id)
            ],
            "plans": [p["name"] for p in subscriptions.for_document(conn, document_id)],
            "text": mask(text),
            "text_is": f"the parts about {about!r}" if found else "the beginning",
            "pages": list(dict.fromkeys(page for _, page, _ in found if page)),  # best first
            "link": _link(f"/d/{document_id}"),
        }


def find_documents(
    doc_type: str = "",
    group: str = "",
    person: str = "",
    year: int = 0,
    expiring_within_days: int = 0,
    limit: int = 20,
    sort_by_amount: bool = False,
) -> dict[str, Any]:
    """List documents by type (receipt, passport, drivers_license, warranty, insurance_policy,
    tax_form, ...), group (Identity, Taxes, Insurance, Purchases, Vehicles, Home, Health, Finance,
    Legal), person name, year, or expiring within N days, with amounts. For questions like "all my
    2025 tax forms", "which IDs expire this year", or (sort_by_amount) "my biggest purchase"."""
    if (
        doc_type
        and doc_type.strip().lower() not in vocab.DOC_TYPE_BY_SLUG
        and (doc_type.strip().lower() not in vocab.DOC_TYPE_BY_LABEL)
    ):
        return {
            "error": f"unknown document type {doc_type!r}",
            "valid_types": [t.slug for t in vocab.DOC_TYPES],
        }
    with session() as conn:
        person_id = None
        if person.strip():
            match = people.find_by_name(conn, person) or next(
                (p for p in people.all_people(conn) if person.casefold() in p.name.casefold()), None
            )
            if match is None:
                return {
                    "error": f"no household member named {person}",
                    "household": [p.name for p in people.all_people(conn)],
                }
            person_id = match.id
        filters = hybrid.Filters(
            doc_type=vocab.doc_type_for(doc_type).slug if doc_type else None,
            group=group or None,
            year=year or None,
            person_id=person_id,
            expiring_days=expiring_within_days or None,
        )
        rows = hybrid.browse(
            conn, filters, limit=min(limit, 50), order="amount" if sort_by_amount else None
        )
    return {
        "documents": [
            {
                "id": r["paperless_id"],
                "title": r["title"],
                "type": vocab.doc_type_for(r["doc_type"]).label if r["doc_type"] else None,
                "from": r["correspondent"],
                "date": r["created_date"],
                "expires": r["expires_on"],
                "amount": fmt(r["amount_cents"]) or None,
            }
            for r in rows
        ]
    }


def coming_up(days: int = 90) -> dict[str, Any]:
    """Dates coming up and recently missed: document expiries (licenses, passports, policies),
    warranty ends, plan renewals and upkeep due."""
    with session() as conn:
        found = reminders.upcoming(conn, within_days=max(1, min(days, 3650)))
    return {
        "items": [
            {
                "what": r.title,
                "kind": r.detail,
                "due": r.due_on,
                "when": r.when,
                "link": _link(r.link),
            }
            for r in found[:30]
        ]
    }


def get_thing(thing: str) -> dict[str, Any]:
    """Details for one thing, vehicle or property by id, name, brand or model ("Breville Bambino
    Plus", "espresso machine", "the Odyssey"): purchase, warranty, serial, place, owner, its
    documents (manuals, receipts, warranties: read them with get_document), upkeep plans and
    history, and plans that cover it."""
    with session() as conn:
        item, candidates = _resolve_thing(conn, thing, by_meaning=True)
        if item is None:
            return _no_match(thing, candidates)
        owner = people.get(conn, item.owner_person_id) if item.owner_person_id else None
        covering = [p for p in subscriptions.list_plans(conn) if p.item_id == item.id]
        return {
            "id": item.id,
            "name": item.name,
            "kind": item.kind,
            "status": item.status,
            "brand": item.manufacturer,
            "model": item.model_number,
            "serial": item.serial_number,
            "details": item.attrs,
            "place": locations.path_of(conn, item.location_id),
            "owner": owner.name if owner else None,
            "bought": item.purchase_date,
            "bought_from": item.purchase_from,
            "paid": fmt(item.purchase_price_cents) or None,
            "worth": fmt(item.value_cents) or None,
            "warranty": "lifetime" if item.lifetime_warranty else item.warranty_expires,
            "warranty_details": item.warranty_details,
            "insured": item.insured,
            "documents": [
                {"id": d["paperless_id"], "title": d["title"], "role": d["role"]}
                for d in items.documents_for(conn, item.id)
            ],
            "upkeep": [
                {
                    "task": p.name,
                    "every": p.every,
                    "last": p.last_done_on,
                    "next_due": p.next_due_on,
                }
                for p in maintenance.plans_for(conn, item.id)
            ],
            "history": [
                {
                    "date": e["performed_on"],
                    "what": e["title"],
                    "cost": fmt(e["cost_cents"]) or None,
                    "odometer": e["odometer"],
                }
                for e in maintenance.log_for(conn, item.id, limit=10)
            ],
            "covered_by": [p.name for p in covering],
            "link": _link(f"/things/{item.id}"),
        }


def list_things(kind: str = "", text: str = "") -> dict[str, Any]:
    """Things the household owns, optionally only one kind (thing, vehicle, property) or matching
    text (name, brand, model, serial)."""
    with session() as conn:
        found = items.list_items(
            conn, kind=kind if kind in items.KINDS else None, text=text or None
        )
        paths = {loc.id: loc.path for loc in locations.all_locations(conn)}
    return {
        "things": [
            {
                "id": i.id,
                "name": i.name,
                "kind": i.kind,
                "details": i.subtitle,
                "place": paths.get(i.location_id),
                "warranty": i.warranty_expires,
            }
            for i in found[:50]
        ]
    }


def list_plans() -> dict[str, Any]:
    """Insurance policies, subscriptions, memberships, utilities and loans: cost, how often,
    next renewal, and the yearly total."""
    with session() as conn:
        plans = subscriptions.list_plans(conn)
    return {
        "plans": [
            {
                "id": p.id,
                "name": p.name,
                "kind": p.kind,
                "company": p.provider,
                "number": p.account_hint,
                "cost": fmt(p.cost_cents) or None,
                "period": p.period,
                "renews": p.renews_on,
            }
            for p in plans
        ],
        "yearly_total": fmt(subscriptions.yearly_total(plans)),
    }


def log_upkeep(
    thing: str, what: str, date: str = "", cost: str = "", odometer: int = 0
) -> dict[str, Any]:
    """Record maintenance that was done on a thing (oil change, filter replaced). Only use when
    the owner says the work was done. Date is YYYY-MM-DD, default today."""
    from doc_keeper.clock import local_today

    with session() as conn:
        item, candidates = _resolve_thing(conn, thing)
        if item is None:
            return _no_match(thing, candidates)
        plan = next(
            (
                p
                for p in maintenance.plans_for(conn, item.id)
                if p.name.casefold() in what.casefold() or what.casefold() in p.name.casefold()
            ),
            None,
        )
        when = normalize_date(date) or local_today().isoformat()
        maintenance.log_work(
            conn,
            item.id,
            performed_on=when,
            title=what,
            cost_cents=parse_cents(cost),
            odometer=odometer or None,
            plan_id=plan.id if plan else None,
        )
    return {
        "ok": True,
        "message": f"Logged '{what}' on {item.name} for {when}"
        + (f"; next '{plan.name}' is now scheduled" if plan else ""),
    }


def link_document_to_thing(document_id: int, thing: str, role: str = "") -> dict[str, Any]:
    """Attach a document to a thing as its receipt, manual, warranty, insurance, registration,
    title, service record, photo or other. Only use when the owner asks."""
    with session() as conn:
        item, candidates = _resolve_thing(conn, thing)
        if item is None:
            return _no_match(thing, candidates)
        row = documents.detail(conn, document_id)
        if row is None:
            return {"error": f"no document {document_id}"}
        role = role if role in items.ROLES else links.role_for(row.row.doc_type)
        links.link_item(conn, document_id, item.id, role)
    return {"ok": True, "message": f"Linked '{row.row.title}' to {item.name} as {role}"}


TOOLS = (
    search,
    get_document,
    find_documents,
    coming_up,
    get_thing,
    list_things,
    list_plans,
    log_upkeep,
    link_document_to_thing,
)

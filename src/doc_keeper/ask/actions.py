"""Changes the Ask page can make, only after the person taps Confirm (ADR-048).

When the model calls a write tool, :func:`describe` checks the request against the archive and
says in plain words what would happen, with the exact arguments to use (a thing named in words
becomes its id). Nothing changes until :func:`run` is called from the Confirm button; code runs
the write and writes the "Done" line, not the model.

``add_thing`` and ``set_document_expiry`` are Ask-only tools: Open WebUI has no Confirm step, so
they are not on the MCP server.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from doc_keeper import activity, money
from doc_keeper.agent import tools
from doc_keeper.clock import local_today
from doc_keeper.config import get_settings
from doc_keeper.db.connection import session
from doc_keeper.documents import edit, links
from doc_keeper.documents import service as documents
from doc_keeper.extract.schema import normalize_date
from doc_keeper.index.indexer import request_item_index
from doc_keeper.inventory import items, locations
from doc_keeper.paperless.client import PaperlessClient
from doc_keeper.paperless.taxonomy import Taxonomy

Proposal = tuple[str, dict[str, Any]]  # (what would happen, exact arguments)


def _vault() -> tuple[PaperlessClient, Taxonomy]:
    """The vault client for an expiry change (tests replace this with a fake)."""
    settings = get_settings()
    client = PaperlessClient(settings.paperless_url, settings.paperless_token.get_secret_value())
    return client, Taxonomy(client)


def _place(conn: Any, place: str) -> locations.Location | str | dict[str, Any] | None:
    """The place by name or path; a name nobody uses yet comes back as text (a new place, made
    on Confirm); a name that fits several places is an error for the model to fix."""
    name = " ".join(place.split())[:80]
    if not name:
        return None
    wanted = name.casefold()
    known = locations.all_locations(conn)
    found = [loc for loc in known if wanted in (loc.name.casefold(), loc.path.casefold())]
    if len(found) == 1:
        return found[0]
    if found:
        return {"error": f"several places are named {place!r}", "places": [x.path for x in found]}
    return name


def add_thing(
    name: str,
    kind: str = "thing",
    brand: str = "",
    model: str = "",
    serial: str = "",
    bought: str = "",
    bought_from: str = "",
    price: str = "",
    warranty_until: str = "",
    place: str = "",
) -> dict[str, Any]:
    """Add something the household owns to the inventory: kind is thing, vehicle or property.
    Only use when the owner asks to add it. Dates are YYYY-MM-DD, price like 649.99, place is a
    room or spot ("Kitchen", "Garage / Shelf 2"); a new name becomes a new place."""
    with session() as conn:
        spot = _place(conn, place)
        if isinstance(spot, dict):
            return spot
        if isinstance(spot, str):
            new_id = locations.create(conn, spot)
            spot = next(loc for loc in locations.all_locations(conn) if loc.id == new_id)
        data = items.ItemInput(
            kind=kind,
            name=name.strip(),
            manufacturer=brand,
            model_number=model,
            serial_number=serial,
            purchase_date=bought,
            purchase_from=bought_from,
            purchase_price_cents=price or None,
            warranty_expires=warranty_until,
            location_id=spot.id if spot else None,
        )
        item_id = items.create(conn, data)
        request_item_index(conn, item_id)
        activity.add(conn, "added", f"Added from Ask: {data.name}", "item", item_id)
    return {"ok": True, "message": f"Added {data.name} to Things", "id": item_id}


def set_document_expiry(document_id: int, expires: str) -> dict[str, Any]:
    """Set or change the date a document expires (passport, license, policy, warranty), as
    YYYY-MM-DD. Only use when the owner asks. The change is saved to the vault too."""
    when = normalize_date(expires)
    if when is None:
        return {"error": f"{expires!r} is not a date"}
    client, taxonomy = _vault()
    try:
        with session() as conn:
            form = documents.edit_form(conn, document_id)
            if form is None:
                return {"error": f"no document {document_id}"}
            change = edit.DocumentEdit.model_validate(
                {**form.values, "expires_on": when, "facts": {}}
            )
            edit.save(conn, client, taxonomy, document_id, change)
    finally:
        client.close()
    return {"ok": True, "message": f"'{form.values['title']}' now expires on {when}"}


def _describe_log_upkeep(conn: Any, args: dict[str, Any]) -> Proposal | dict[str, Any]:
    item, candidates = tools._resolve_thing(conn, str(args.get("thing") or ""))
    if item is None:
        return tools._no_match(str(args.get("thing") or ""), candidates)
    what = str(args.get("what") or "").strip()
    if not what:
        return {"error": "say what work was done"}
    when = normalize_date(args.get("date")) or local_today().isoformat()
    cost = money.parse_cents(str(args.get("cost") or ""))
    odometer = int(args.get("odometer") or 0)
    text = f"Log '{what}' on {item.name} for {when}"
    if cost is not None:
        text += f", cost {money.fmt(cost)}"
    if odometer:
        text += f", odometer {odometer:,}"
    exact = {"thing": str(item.id), "what": what, "date": when, "cost": money.fmt(cost) or ""}
    return text, {**exact, "odometer": odometer}


def _describe_link(conn: Any, args: dict[str, Any]) -> Proposal | dict[str, Any]:
    item, candidates = tools._resolve_thing(conn, str(args.get("thing") or ""))
    if item is None:
        return tools._no_match(str(args.get("thing") or ""), candidates)
    document_id = int(args.get("document_id") or 0)
    view = documents.detail(conn, document_id)
    if view is None:
        return {"error": f"no document {document_id}"}
    role = str(args.get("role") or "")
    role = role if role in items.ROLES else links.role_for(view.row.doc_type)
    text = f"Link '{view.row.title}' to {item.name} as its {items.ROLES[role].lower()}"
    return text, {"document_id": document_id, "thing": str(item.id), "role": role}


def _describe_add_thing(conn: Any, args: dict[str, Any]) -> Proposal | dict[str, Any]:
    name = str(args.get("name") or "").strip()
    kind = str(args.get("kind") or "thing")
    if not name:
        return {"error": "a name is required"}
    if kind not in items.KINDS:
        return {"error": f"kind must be one of {', '.join(items.KINDS)}"}
    spot = _place(conn, str(args.get("place") or ""))
    if isinstance(spot, dict):
        return spot
    exact = {k: str(args.get(k) or "").strip() for k in ("brand", "model", "serial", "bought_from")}
    bought = normalize_date(args.get("bought")) or ""
    warranty = normalize_date(args.get("warranty_until")) or ""
    price = money.parse_cents(str(args.get("price") or ""))
    details = [items.KINDS[kind].lower()]
    if exact["brand"] or exact["model"]:
        details.append(" ".join(v for v in (exact["brand"], exact["model"]) if v))
    if exact["serial"]:
        details.append(f"serial {exact['serial']}")
    bought_text = " ".join(
        part
        for part in (
            f"on {bought}" if bought else "",
            f"from {exact['bought_from']}" if exact["bought_from"] else "",
            f"for {money.fmt(price)}" if price is not None else "",
        )
        if part
    )
    if bought_text:
        details.append(f"bought {bought_text}")
    if warranty:
        details.append(f"warranty until {warranty}")
    if isinstance(spot, str):
        details.append(f"in {spot}, a new place")
    elif spot:
        details.append(f"in {spot.path}")
    text = f"Add {name} to Things ({'; '.join(details)})"
    return text, {
        "name": name,
        "kind": kind,
        **exact,
        "bought": bought,
        "price": f"{price / 100:.2f}" if price is not None else "",
        "warranty_until": warranty,
        "place": spot if isinstance(spot, str) else spot.path if spot else "",
    }


def _describe_expiry(conn: Any, args: dict[str, Any]) -> Proposal | dict[str, Any]:
    document_id = int(args.get("document_id") or 0)
    view = documents.detail(conn, document_id)
    if view is None:
        return {"error": f"no document {document_id}"}
    when = normalize_date(args.get("expires"))
    if when is None:
        return {"error": f"{args.get('expires')!r} is not a date; use YYYY-MM-DD"}
    now = view.row.expires_on
    text = f"Set '{view.row.title}' to expire on {when}" + (
        f" (now {now})" if now else " (no date yet)"
    )
    return text, {"document_id": document_id, "expires": when}


_DESCRIBE: dict[str, Callable[[Any, dict[str, Any]], Proposal | dict[str, Any]]] = {
    "log_upkeep": _describe_log_upkeep,
    "link_document_to_thing": _describe_link,
    "add_thing": _describe_add_thing,
    "set_document_expiry": _describe_expiry,
}
WRITE_TOOLS = frozenset(_DESCRIBE)
_RUN: dict[str, Callable[..., dict[str, Any]]] = {
    "log_upkeep": tools.log_upkeep,
    "link_document_to_thing": tools.link_document_to_thing,
    "add_thing": add_thing,
    "set_document_expiry": set_document_expiry,
}
ASK_ONLY_TOOLS = (add_thing, set_document_expiry)


def describe(tool: str, args: dict[str, Any]) -> Proposal | dict[str, Any]:
    """What ``tool`` would do with ``args``, or an error for the model to fix. Changes nothing."""
    try:
        with session() as conn:
            return _DESCRIBE[tool](conn, args)
    except (TypeError, ValueError) as exc:
        return {"error": f"{tool}: {exc}"[:300]}


def run(tool: str, args: dict[str, Any]) -> tuple[bool, str]:
    """Make the confirmed change. Returns (worked, the line to show)."""
    try:
        result = _RUN[tool](**args)
    except Exception as exc:  # shown to the person; the change did not happen
        return False, f"That did not work: {exc}"[:300]
    if result.get("ok"):
        return True, str(result.get("message") or "Done.")
    return False, f"That did not work: {result.get('error', 'unknown error')}"[:300]

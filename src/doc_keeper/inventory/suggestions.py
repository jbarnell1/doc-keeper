"""Suggestions: after a reading, propose links and new records for the owner to accept.

Nothing is created or linked without a tap. Each suggestion has a fingerprint, so re-reading a
document never repeats a suggestion the owner already accepted or dismissed.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from doc_keeper import activity
from doc_keeper.db.connection import transaction
from doc_keeper.documents import repo as documents
from doc_keeper.inventory import items, subscriptions

PRODUCT_DOC_TYPES = {"receipt", "invoice", "warranty", "manual"}
VEHICLE_DOC_TYPES = {"vehicle_title", "vehicle_registration"}
POLICY_DOC_TYPES = {"insurance_policy", "insurance_card"}
MIN_PRICE_CENTS = 5000  # a $3 grocery line is not a "thing"; a $50 purchase may be
MAX_PRODUCTS = 3


@dataclass(frozen=True)
class Suggestion:
    id: int
    paperless_id: int | None
    kind: str
    payload: dict[str, Any]
    created_at: str

    @property
    def headline(self) -> str:
        p = self.payload
        if self.kind == "link_item":
            return f"Link to {p['item_name']}"
        if self.kind == "new_item":
            return f"Add {p['name']} to your things"
        if self.kind == "new_vehicle":
            return f"Add the {p['name']} to your vehicles"
        if self.kind == "new_subscription":
            return f"Track {p['name']}"
        if self.kind == "link_subscription":
            return f"File under {p['plan_name']}"
        return "Suggestion"


def _add(
    conn: sqlite3.Connection,
    paperless_id: int,
    kind: str,
    fingerprint: str,
    payload: dict[str, Any],
) -> bool:
    cur = conn.execute(
        "INSERT INTO suggestions (paperless_id, kind, fingerprint, payload) VALUES (?, ?, ?, ?)"
        " ON CONFLICT (kind, fingerprint) DO NOTHING",
        (paperless_id, kind, fingerprint, json.dumps(payload)),
    )
    return cur.rowcount == 1


def _product_suggestions(
    conn: sqlite3.Connection, pid: int, doc_type: str, reading: dict[str, Any], issuer: str | None
) -> int:
    added = 0
    role = items.ROLE_FOR_DOC_TYPE.get(doc_type, "other")
    products = sorted(
        reading.get("products") or [], key=lambda p: p.get("price") or 0, reverse=True
    )
    for product in products[:MAX_PRODUCTS]:
        name = (product.get("name") or "").strip()
        price = round((product.get("price") or 0) * 100)
        if not name or not (
            product.get("serial") or product.get("model") or price >= MIN_PRICE_CENTS
        ):
            continue
        match = items.find_matches(conn, serial=product.get("serial"), model=product.get("model"))
        if len(match) == 1:
            item = match[0]
            added += _add(
                conn,
                pid,
                "link_item",
                f"{pid}:{item.id}:{role}",
                {"item_id": item.id, "item_name": item.name, "role": role},
            )
            continue
        warranty = reading.get("warranty") or {}
        added += _add(
            conn,
            pid,
            "new_item",
            f"{pid}:{name.lower()}",
            {
                "name": name,
                "manufacturer": product.get("brand"),
                "model_number": product.get("model"),
                "serial_number": product.get("serial"),
                "purchase_price_cents": price or None,
                "purchase_date": reading.get("document_date"),
                "purchase_from": issuer,
                "warranty_expires": warranty.get("until"),
                "warranty_details": warranty.get("details"),
                "role": role,
            },
        )
    return added


def _vehicle_suggestion(
    conn: sqlite3.Connection, pid: int, doc_type: str, reading: dict[str, Any]
) -> int:
    vehicle = reading.get("vehicle") or {}
    vin = (vehicle.get("vin") or "").replace(" ", "").upper()
    role = items.ROLE_FOR_DOC_TYPE.get(doc_type, "other")
    if vin:
        match = items.find_matches(conn, vin=vin)
        if match:
            return int(
                _add(
                    conn,
                    pid,
                    "link_item",
                    f"{pid}:{match[0].id}:{role}",
                    {"item_id": match[0].id, "item_name": match[0].name, "role": role},
                )
            )
    name = " ".join(str(vehicle[k]) for k in ("year", "make", "model") if vehicle.get(k))
    if not (vin or name):
        return 0
    return int(
        _add(
            conn,
            pid,
            "new_vehicle",
            f"{pid}:{vin or name.lower()}",
            {
                "name": name or "Vehicle",
                "role": role,
                "attrs": {k: v for k, v in vehicle.items() if v},
            },
        )
    )


def _policy_suggestion(
    conn: sqlite3.Connection, pid: int, doc_type: str, reading: dict[str, Any], issuer: str | None
) -> int:
    existing = subscriptions.find(conn, provider=issuer, kind="insurance")
    if existing:
        return int(
            _add(
                conn,
                pid,
                "link_subscription",
                f"{pid}:{existing.id}",
                {"plan_id": existing.id, "plan_name": existing.name, "role": "policy"},
            )
        )
    renewal = reading.get("renewal") or {}
    ids = {i.get("kind"): i.get("value") for i in reading.get("identifiers") or []}
    name = renewal.get("name") or (f"{issuer} insurance" if issuer else "Insurance policy")
    return int(
        _add(
            conn,
            pid,
            "new_subscription",
            f"{pid}:{name.lower()}",
            {
                "name": name,
                "kind": "insurance",
                "provider": issuer,
                "account_hint": ids.get("policy_number") or ids.get("member_id"),
                "cost_cents": round(renewal["cost"] * 100) if renewal.get("cost") else None,
                "period": renewal.get("period")
                if renewal.get("period") in subscriptions.PERIODS
                else "yearly",
                "renews_on": renewal.get("renews_on") or reading.get("expires_on"),
                "role": "policy",
            },
        )
    )


def suggest_for_document(conn: sqlite3.Connection, paperless_id: int) -> int:
    """Create suggestions for one document from its latest reading. Returns how many are new."""
    row = documents.get(conn, paperless_id)
    reading = documents.latest_extraction(conn, paperless_id)
    if row is None or reading is None or row.status == "deleted":
        return 0
    doc_type = row.doc_type or reading.get("doc_type") or "other"
    issuer = row.correspondent or reading.get("issuer")
    already_linked = bool(
        items.for_document(conn, paperless_id) or subscriptions.for_document(conn, paperless_id)
    )
    if already_linked:
        return 0
    if doc_type in VEHICLE_DOC_TYPES or (reading.get("vehicle") or {}).get("vin"):
        return _vehicle_suggestion(conn, paperless_id, doc_type, reading)
    if doc_type in POLICY_DOC_TYPES:
        return _policy_suggestion(conn, paperless_id, doc_type, reading, issuer)
    if doc_type in PRODUCT_DOC_TYPES:
        return _product_suggestions(conn, paperless_id, doc_type, reading, issuer)
    return 0


def pending(
    conn: sqlite3.Connection, paperless_id: int | None = None, limit: int = 20
) -> list[Suggestion]:
    rows = conn.execute(
        "SELECT s.id, s.paperless_id, s.kind, s.payload, s.created_at FROM suggestions s"
        " LEFT JOIN documents d ON d.paperless_id = s.paperless_id"
        " WHERE s.status = 'pending' AND (? IS NULL OR s.paperless_id = ?)"
        " AND COALESCE(d.status, '') != 'deleted' ORDER BY s.id DESC LIMIT ?",
        (paperless_id, paperless_id, limit),
    ).fetchall()
    return [Suggestion(r[0], r[1], r[2], json.loads(r[3]), r[4]) for r in rows]


def get(conn: sqlite3.Connection, suggestion_id: int) -> Suggestion | None:
    row = conn.execute(
        "SELECT id, paperless_id, kind, payload, created_at FROM suggestions WHERE id = ?",
        (suggestion_id,),
    ).fetchone()
    return Suggestion(row[0], row[1], row[2], json.loads(row[3]), row[4]) if row else None


def _resolve(conn: sqlite3.Connection, suggestion_id: int, status: str) -> None:
    conn.execute(
        "UPDATE suggestions SET status = ?, resolved_at = strftime('%Y-%m-%dT%H:%M:%fZ',"
        " 'now') WHERE id = ?",
        (status, suggestion_id),
    )


def dismiss(conn: sqlite3.Connection, suggestion_id: int) -> None:
    _resolve(conn, suggestion_id, "dismissed")


def accept(conn: sqlite3.Connection, suggestion_id: int) -> tuple[str, int]:
    """Carry out a suggestion. Returns ("item" | "plan", id) of what was created or linked."""
    from doc_keeper.documents import links  # local import: links imports the index package

    s = get(conn, suggestion_id)
    if s is None or s.paperless_id is None:
        raise ValueError("unknown suggestion")
    p = s.payload
    with transaction(conn):
        if s.kind == "link_item":
            result = ("item", int(p["item_id"]))
        elif s.kind in ("new_item", "new_vehicle"):
            fields = {k: v for k, v in p.items() if k != "role"}
            fields["kind"] = "vehicle" if s.kind == "new_vehicle" else "thing"
            result = ("item", items.create(conn, items.ItemInput.model_validate(fields)))
        elif s.kind == "new_subscription":
            fields = {k: v for k, v in p.items() if k != "role"}
            result = (
                "plan",
                subscriptions.create(conn, subscriptions.PlanInput.model_validate(fields)),
            )
        elif s.kind == "link_subscription":
            result = ("plan", int(p["plan_id"]))
        else:
            raise ValueError(f"cannot accept a {s.kind} suggestion")
        if result[0] == "item":
            links.link_item(conn, s.paperless_id, result[1], p.get("role", "other"))
        else:
            subscriptions.link_document(conn, result[1], s.paperless_id, p.get("role", "policy"))
        _resolve(conn, suggestion_id, "accepted")
        activity.add(conn, "suggestion", s.headline, result[0], result[1])
    return result

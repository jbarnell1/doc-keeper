"""Document operations shared by the web UI and (later) the assistant's tools."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any

from doc_keeper import activity, vocab
from doc_keeper.documents import repo
from doc_keeper.documents.edit import DATE_FACTS, HEADLINE_FACTS
from doc_keeper.documents.repo import DocumentRow
from doc_keeper.paperless.client import PaperlessClient
from doc_keeper.paperless.sync import request_reread
from doc_keeper.paperless.taxonomy import Taxonomy

SOURCE_LABELS = {
    "barcode": "From the barcode",
    "mrz": "From the passport code",
    "model": "Read by AI",
    "user": "Entered by you",
    "paperless": "From the vault",
}
FIELD_LABELS = {
    "expires_on": "Expires",
    "issued_on": "Issued",
    "document_date": "Date",
    "total": "Total",
    "license_number": "License number",
    "passport_number": "Passport number",
    "policy_number": "Policy number",
    "member_id": "Member ID",
    "account_last4": "Account (last 4)",
    "vin": "VIN",
    "serial_number": "Serial number",
    "model_number": "Model number",
    "order_number": "Order number",
    "holder_name": "Name",
    "birth_date": "Date of birth",
    "issuing_state": "Issued by",
    "nationality": "Nationality",
    "other": "Reference",
    "warranty_until": "Warranty until",
}


@dataclass(frozen=True)
class Fact:
    label: str
    value: str
    source: str
    confidence: float | None
    verified: bool


@dataclass(frozen=True)
class DocumentView:
    row: DocumentRow
    type_label: str
    facts: list[Fact]
    reading: dict[str, Any] | None

    @property
    def amount(self) -> str | None:
        if self.row.amount_cents is None:
            return None
        return f"{self.row.currency or 'USD'} {self.row.amount_cents / 100:,.2f}"


def detail(conn: sqlite3.Connection, paperless_id: int) -> DocumentView | None:
    row = repo.get(conn, paperless_id)
    if row is None:
        return None
    facts = [
        Fact(
            FIELD_LABELS.get(f["key"], f["key"].replace("_", " ").capitalize()),
            f["value"],
            SOURCE_LABELS.get(f["source"], f["source"]),
            f["confidence"],
            bool(f["verified"]),
        )
        for f in repo.fields(conn, paperless_id)
        if f["key"] not in ("total", "document_date")  # shown in the header instead
    ]
    label = vocab.doc_type_for(row.doc_type).label if row.doc_type else "Not read yet"
    return DocumentView(row, label, facts, repo.latest_extraction(conn, paperless_id))


def thing_draft(conn: sqlite3.Connection, paperless_id: int) -> dict[str, Any]:
    """Pre-fill for "Make this a thing" from the latest reading of a receipt, manual or title."""
    row = repo.get(conn, paperless_id)
    reading = repo.latest_extraction(conn, paperless_id) or {}
    draft: dict[str, Any] = {
        "kind": "thing",
        "attrs": {},
        "quantity": 1,
        "status": "active",
        "purchase_date": reading.get("document_date"),
        "purchase_from": (row.correspondent if row else None) or reading.get("issuer"),
    }
    vehicle = reading.get("vehicle") or {}
    if vehicle.get("vin") or vehicle.get("make"):
        draft["kind"] = "vehicle"
        draft["name"] = " ".join(
            str(vehicle[k]) for k in ("year", "make", "model") if vehicle.get(k)
        )
        draft["attrs"] = {k: v for k, v in vehicle.items() if v}
        return draft
    products = reading.get("products") or []
    if products:
        product = max(products, key=lambda p: p.get("price") or 0)
        draft.update(
            name=product.get("name"),
            manufacturer=product.get("brand"),
            model_number=product.get("model"),
            serial_number=product.get("serial"),
            purchase_price_cents=f"{product['price']:.2f}" if product.get("price") else None,
        )
    identifiers = {i.get("kind"): i.get("value") for i in reading.get("identifiers") or []}
    draft["serial_number"] = draft.get("serial_number") or identifiers.get("serial_number")
    draft["model_number"] = draft.get("model_number") or identifiers.get("model_number")
    warranty = reading.get("warranty") or {}
    draft["warranty_expires"] = warranty.get("until")
    draft["warranty_details"] = warranty.get("details")
    return draft


def mark_reviewed(
    conn: sqlite3.Connection, paperless: PaperlessClient, taxonomy: Taxonomy, paperless_id: int
) -> None:
    """The owner checked the reading: clear the review flag here and in the vault."""
    review_tag = taxonomy.tag(vocab.TAG_NEEDS_REVIEW)
    doc = paperless.document(paperless_id)
    if review_tag in doc.tags:
        paperless.update_document(paperless_id, {"tags": [t for t in doc.tags if t != review_tag]})
    repo.set_status(conn, paperless_id, "ready")
    conn.execute("UPDATE doc_fields SET verified = 1 WHERE paperless_id = ?", (paperless_id,))
    activity.add(conn, "reviewed", "Checked a document", "document", paperless_id)


def reread(conn: sqlite3.Connection, paperless_id: int) -> None:
    request_reread(conn, [paperless_id])
    repo.set_status(conn, paperless_id, "enriching")


@dataclass(frozen=True)
class EditFact:
    key: str
    label: str
    value: str
    source: str
    is_date: bool


@dataclass(frozen=True)
class EditForm:
    """What the Edit screen shows: current values as form strings, the numbers Keeper knows, the
    details that can be added, and names used before (for the From suggestions)."""

    values: dict[str, str]
    facts: list[EditFact]
    addable: list[tuple[str, str]]
    correspondents: list[str]


def _label(key: str) -> str:
    return FIELD_LABELS.get(key, key.replace("_", " ").capitalize())


def edit_form(conn: sqlite3.Connection, paperless_id: int) -> EditForm | None:
    row = repo.get(conn, paperless_id)
    if row is None:
        return None
    hidden = {*HEADLINE_FACTS.values(), "total"}
    facts = [
        EditFact(
            f["key"],
            _label(f["key"]),
            f["value"],
            SOURCE_LABELS.get(f["source"], f["source"]),
            f["key"] in DATE_FACTS,
        )
        for f in repo.fields(conn, paperless_id)
        if f["key"] not in hidden
    ]
    present = {f.key for f in facts}
    values = {
        "title": row.title or "",
        "doc_type": row.doc_type or "other",
        "correspondent": row.correspondent or "",
        "created_date": row.created_date or "",
        "issued_on": row.issued_on or "",
        "expires_on": row.expires_on or "",
        "amount": f"{row.amount_cents / 100:.2f}" if row.amount_cents is not None else "",
        "currency": row.currency or "USD",
    }
    addable = [(k, v) for k, v in FIELD_LABELS.items() if k not in hidden | present]
    return EditForm(values, facts, addable, repo.correspondents(conn))

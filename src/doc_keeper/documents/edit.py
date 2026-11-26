"""Owner edits to a document, made on Keeper's Edit screen (ADR-036).

The vault stays the record: an edit is written to Paperless first and only then to Keeper's
mirror, so a vault that cannot be reached changes nothing. Every field the owner sets joins
``documents.owner_fields``, and the reading pipeline keeps those values (:func:`owner_wins` here,
``owner_fields`` in ``extract.writeback.plan``).
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from doc_keeper import activity, money, vocab
from doc_keeper.db.connection import transaction
from doc_keeper.documents import repo
from doc_keeper.documents.repo import DocumentRow
from doc_keeper.jobs import queue
from doc_keeper.paperless.client import PaperlessClient
from doc_keeper.paperless.models import Document
from doc_keeper.paperless.taxonomy import Taxonomy

# Facts that belong to the document's headline (dates and amount): edited with those fields and
# mirrored into doc_fields so the reading and the details always agree.
HEADLINE_FACTS = {
    "created_date": "document_date",
    "issued_on": "issued_on",
    "expires_on": "expires_on",
}
DATE_FACTS = frozenset({"birth_date", "warranty_until"})
_FACT_KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")

# Owner field name -> Keeper columns it covers (``amount`` is the cents and the currency).
OWNER_COLUMNS: dict[str, tuple[str, ...]] = {
    "title": ("title",),
    "doc_type": ("doc_type",),
    "correspondent": ("correspondent",),
    "created_date": ("created_date",),
    "issued_on": ("issued_on",),
    "expires_on": ("expires_on",),
    "amount": ("amount_cents", "currency"),
}


def fact_owner_key(key: str) -> str:
    """Owner field name for a fact the owner set or removed, so a re-read does not bring it back."""
    return f"fact:{key}"


class DocumentEdit(BaseModel):
    """What the Edit screen submits. Blank optional fields mean "none"."""

    model_config = ConfigDict(str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=128)
    doc_type: str
    correspondent: str = Field("", max_length=128)
    created_date: date | None = None
    issued_on: date | None = None
    expires_on: date | None = None
    amount: str = ""
    currency: str = "USD"
    facts: dict[str, str] = Field(default_factory=dict)

    @field_validator("created_date", "issued_on", "expires_on", mode="before")
    @classmethod
    def _blank_date(cls, value: object) -> object:
        return None if value in ("", None) else value

    @field_validator("doc_type")
    @classmethod
    def _known_type(cls, value: str) -> str:
        if value not in vocab.DOC_TYPE_BY_SLUG:
            raise ValueError("choose a document type")
        return value

    @field_validator("amount")
    @classmethod
    def _amount(cls, value: str) -> str:
        if value and money.parse_cents(value) is None:
            raise ValueError("the amount is not a number")
        return value

    @field_validator("currency")
    @classmethod
    def _currency(cls, value: str) -> str:
        code = (value or "USD").upper()
        if not re.fullmatch(r"[A-Z]{3}", code):
            raise ValueError("currency is a three-letter code, like USD")
        return code

    @field_validator("facts")
    @classmethod
    def _facts(cls, value: dict[str, str]) -> dict[str, str]:
        clean = {}
        for key, text in value.items():
            if not _FACT_KEY.match(key):
                raise ValueError(f"unknown detail: {key}")
            clean[key] = str(text).strip()[:200]
        return clean

    @property
    def amount_cents(self) -> int | None:
        return money.parse_cents(self.amount) if self.amount else None


@dataclass(frozen=True)
class Changes:
    columns: dict[str, Any] = field(default_factory=dict)
    owner: frozenset[str] = frozenset()
    facts_set: dict[str, str] = field(default_factory=dict)
    facts_removed: frozenset[str] = frozenset()

    @property
    def empty(self) -> bool:
        return not (self.columns or self.facts_set or self.facts_removed)


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value else None


def diff(row: DocumentRow, facts_now: Mapping[str, str], edit: DocumentEdit) -> Changes:
    """Only what actually changed, so ``owner_fields`` grows by the fields the owner touched."""
    wanted: dict[str, Any] = {
        "title": edit.title,
        "doc_type": edit.doc_type,
        "correspondent": edit.correspondent or None,
        "issued_on": _iso(edit.issued_on),
        "expires_on": _iso(edit.expires_on),
    }
    if edit.created_date:  # the vault always has a date; clearing it is not possible
        wanted["created_date"] = _iso(edit.created_date)
    columns = {k: v for k, v in wanted.items() if v != getattr(row, k)}
    owner = set(columns)

    cents = edit.amount_cents
    currency = edit.currency if cents is not None else None
    if cents != row.amount_cents or (cents is not None and currency != (row.currency or "USD")):
        columns.update(amount_cents=cents, currency=currency)
        owner.add("amount")

    shown = {k: v for k, v in facts_now.items() if k not in HEADLINE_FACTS.values()}
    shown.pop("total", None)
    facts_set = {k: v for k, v in edit.facts.items() if v and shown.get(k) != v}
    removed = frozenset(k for k, v in edit.facts.items() if not v and k in shown)
    owner |= {fact_owner_key(k) for k in (*facts_set, *removed)}
    if any(k in vocab.IDENTIFIER_PRIORITY for k in (*facts_set, *removed)):
        owner.add("doc_number")
    return Changes(columns, frozenset(owner), facts_set, removed)


def headline_number(facts: Mapping[str, str]) -> str | None:
    return next((facts[k] for k in vocab.IDENTIFIER_PRIORITY if facts.get(k)), None)


def vault_update(
    doc: Document,
    taxonomy: Taxonomy,
    changes: Changes,
    facts_after: Mapping[str, str],
    review_tag: int,
) -> dict[str, Any]:
    """The Paperless PATCH for an edit. Custom fields Keeper does not manage are kept."""
    c = changes.columns
    update: dict[str, Any] = {}
    if "title" in c:
        update["title"] = c["title"]
    if "doc_type" in c:
        update["document_type"] = taxonomy.document_type(c["doc_type"])
    if "correspondent" in c:
        update["correspondent"] = (
            taxonomy.correspondent(c["correspondent"]) if c["correspondent"] else None
        )
    if "created_date" in c:
        update["created"] = c["created_date"]

    values = {cf.field: cf.value for cf in doc.custom_fields}
    ours: dict[str, Any] = {}
    for key in ("issued_on", "expires_on"):
        if key in c:
            ours[key] = c[key]
    if "amount_cents" in c:
        cents = c["amount_cents"]
        ours["amount"] = f"{c['currency']}{cents / 100:.2f}" if cents is not None else None
    if "doc_number" in changes.owner:
        ours["doc_number"] = headline_number(facts_after)
    for key, value in ours.items():
        field_id = taxonomy.custom_field(key)
        if value is None:
            values.pop(field_id, None)
        else:
            values[field_id] = value
    if values != {cf.field: cf.value for cf in doc.custom_fields}:
        update["custom_fields"] = [{"field": f, "value": v} for f, v in sorted(values.items())]
    if review_tag in doc.tags:
        update["tags"] = [t for t in doc.tags if t != review_tag]
    return update


def _value_type(key: str) -> str:
    if key in vocab.IDENTIFIER_PRIORITY or key == "other":
        return "id"
    return "date" if key in DATE_FACTS else "text"


def save(
    conn: sqlite3.Connection,
    paperless: PaperlessClient,
    taxonomy: Taxonomy,
    paperless_id: int,
    edit: DocumentEdit,
) -> Changes:
    """Write the owner's edit to the vault, then to Keeper. Saving also counts as checked."""
    row = repo.get(conn, paperless_id)
    if row is None:
        raise LookupError(f"document {paperless_id} is not in Keeper")
    facts_now = {f["key"]: f["value"] for f in repo.fields(conn, paperless_id)}
    changes = diff(row, facts_now, edit)
    if changes.empty and row.status != "needs_review":
        return changes
    facts_after = {
        **{k: v for k, v in facts_now.items() if k not in changes.facts_removed},
        **changes.facts_set,
    }

    doc = paperless.document(paperless_id)
    update = vault_update(doc, taxonomy, changes, facts_after, taxonomy.tag(vocab.TAG_NEEDS_REVIEW))
    if update:
        paperless.update_document(paperless_id, update)  # vault first (ADR-036)

    with transaction(conn):
        repo.save_owner_edit(conn, paperless_id, changes.columns, row.owner_fields | changes.owner)
        for key, value in changes.facts_set.items():
            repo.set_owner_fact(conn, paperless_id, key, value, _value_type(key))
        for key in changes.facts_removed:
            repo.delete_fact(conn, paperless_id, key)
        for column, fact in HEADLINE_FACTS.items():
            if column in changes.columns:
                value = changes.columns[column]
                if value:
                    repo.set_owner_fact(conn, paperless_id, fact, value, "date")
                else:
                    repo.delete_fact(conn, paperless_id, fact)
        if "amount_cents" in changes.columns:
            cents = changes.columns["amount_cents"]
            if cents is None:
                repo.delete_fact(conn, paperless_id, "total")
            else:
                total = f"{cents / 100:.2f} {changes.columns['currency']}"
                repo.set_owner_fact(conn, paperless_id, "total", total, "money")
        activity.add(
            conn,
            "edited",
            f"Edited: {changes.columns.get('title', row.title)}",
            "document",
            paperless_id,
        )
        queue.enqueue(
            conn,
            "index",
            {"paperless_id": paperless_id},
            dedupe_key=f"index:{paperless_id}",
            priority=80,
        )
    return changes


def owner_wins(row: DocumentRow | None, proposed: dict[str, Any]) -> dict[str, Any]:
    """A re-read's values for Keeper's columns, with the owner's own values kept."""
    if row is None or not row.owner_fields:
        return proposed
    kept = dict(proposed)
    for name, columns in OWNER_COLUMNS.items():
        if name in row.owner_fields:
            for column in columns:
                if column in kept:
                    kept[column] = getattr(row, column)
    return kept


def kept_by_owner(row: DocumentRow | None, fact_key: str) -> bool:
    """The owner set or removed this fact; a re-read must not bring back its own value."""
    return bool(row) and fact_owner_key(fact_key) in row.owner_fields

"""Things, vehicles and property (one table, ``kind`` + typed extra attributes; ADR-014).

Field names follow Homebox so a later export or migration is direct. Forms and the assistant both
go through ``ItemInput``, which parses money and dates and validates kind-specific attributes.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from doc_keeper import money
from doc_keeper.clock import iso_now, local_today
from doc_keeper.extract.schema import normalize_date
from doc_keeper.search.query import terms

KINDS = {"thing": "Thing", "vehicle": "Vehicle", "property": "Property"}
STATUSES = {
    "active": "Have it",
    "sold": "Sold",
    "disposed": "Got rid of it",
    "lost": "Lost",
    "gifted": "Gave it away",
}
ROLES = {
    "receipt": "Receipt",
    "manual": "Manual",
    "warranty": "Warranty",
    "insurance": "Insurance",
    "registration": "Registration",
    "title": "Title",
    "service": "Service record",
    "photo": "Photo",
    "appraisal": "Appraisal",
    "other": "Other",
}
# A sensible link role for a document of a given type.
ROLE_FOR_DOC_TYPE = {
    "receipt": "receipt",
    "invoice": "receipt",
    "manual": "manual",
    "warranty": "warranty",
    "insurance_policy": "insurance",
    "insurance_card": "insurance",
    "vehicle_registration": "registration",
    "vehicle_title": "title",
    "deed": "title",
    "mortgage": "other",
}


class VehicleAttrs(BaseModel):
    model_config = ConfigDict(extra="ignore")
    vin: str | None = None
    year: int | None = None
    make: str | None = None
    model: str | None = None
    trim: str | None = None
    plate: str | None = None
    plate_state: str | None = None
    color: str | None = None
    odometer: int | None = None

    @field_validator("vin", mode="after")
    @classmethod
    def _vin(cls, value: str | None) -> str | None:
        return value.replace(" ", "").upper() if value else None


class PropertyAttrs(BaseModel):
    model_config = ConfigDict(extra="ignore")
    address: str | None = None
    parcel_id: str | None = None
    year_built: int | None = None
    square_feet: int | None = None


_ATTRS = {"vehicle": VehicleAttrs, "property": PropertyAttrs}


def _blank(value: Any) -> Any:
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


class ItemInput(BaseModel):
    model_config = ConfigDict(extra="ignore")
    kind: str = "thing"
    name: str
    category: str | None = None
    manufacturer: str | None = None
    model_number: str | None = None
    serial_number: str | None = None
    asset_tag: str | None = None
    quantity: int = 1
    location_id: int | None = None
    owner_person_id: int | None = None
    purchase_date: str | None = None
    purchase_from: str | None = None
    purchase_price_cents: int | None = None
    warranty_expires: str | None = None
    lifetime_warranty: bool = False
    warranty_details: str | None = None
    insured: bool = False
    value_cents: int | None = None
    status: str = "active"
    sold_date: str | None = None
    sold_to: str | None = None
    sold_price_cents: int | None = None
    attrs: dict[str, Any] = Field(default_factory=dict)
    notes: str | None = None

    @field_validator("*", mode="before")
    @classmethod
    def _blanks(cls, value: Any) -> Any:
        return _blank(value)

    @field_validator("purchase_price_cents", "value_cents", "sold_price_cents", mode="before")
    @classmethod
    def _money(cls, value: Any) -> int | None:
        return money.to_cents(value)

    @field_validator("purchase_date", "warranty_expires", "sold_date", mode="after")
    @classmethod
    def _dates(cls, value: str | None) -> str | None:
        return normalize_date(value)

    @field_validator("lifetime_warranty", "insured", mode="before")
    @classmethod
    def _flags(cls, value: Any) -> bool:
        return str(value).lower() in ("1", "true", "on", "yes") if value is not None else False

    @model_validator(mode="after")
    def _check(self) -> ItemInput:
        if self.kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        if self.status not in STATUSES:
            raise ValueError(f"status must be one of {', '.join(STATUSES)}")
        if not self.name:
            raise ValueError("a name is required")
        attrs_model = _ATTRS.get(self.kind)
        self.attrs = (
            attrs_model.model_validate({k: _blank(v) for k, v in self.attrs.items()}).model_dump(
                exclude_none=True
            )
            if attrs_model
            else {}
        )
        self.quantity = max(self.quantity, 0)
        return self


@dataclass(frozen=True)
class Item:
    id: int
    kind: str
    name: str
    category: str | None
    manufacturer: str | None
    model_number: str | None
    serial_number: str | None
    asset_tag: str | None
    quantity: int
    location_id: int | None
    owner_person_id: int | None
    purchase_date: str | None
    purchase_from: str | None
    purchase_price_cents: int | None
    warranty_expires: str | None
    lifetime_warranty: bool
    warranty_details: str | None
    insured: bool
    value_cents: int | None
    status: str
    sold_date: str | None
    sold_to: str | None
    sold_price_cents: int | None
    attrs: dict[str, Any]
    notes: str | None
    updated_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Item:
        data = dict(row)
        data["attrs"] = json.loads(data.pop("attrs") or "{}")
        data["lifetime_warranty"] = bool(data["lifetime_warranty"])
        data["insured"] = bool(data["insured"])
        data.pop("created_at", None)
        return cls(**data)

    @property
    def subtitle(self) -> str:
        if self.kind == "vehicle":
            a = self.attrs
            return " ".join(str(v) for v in (a.get("year"), a.get("make"), a.get("model")) if v)
        if self.kind == "property":
            return self.attrs.get("address") or ""
        return " ".join(v for v in (self.manufacturer, self.model_number) if v)

    @property
    def warranty_state(self) -> str | None:
        if self.lifetime_warranty:
            return "lifetime"
        if not self.warranty_expires:
            return None
        return "active" if self.warranty_expires >= local_today().isoformat() else "expired"

    def as_input(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if k not in ("id", "updated_at")}


_COLUMNS = (
    "kind",
    "name",
    "category",
    "manufacturer",
    "model_number",
    "serial_number",
    "asset_tag",
    "quantity",
    "location_id",
    "owner_person_id",
    "purchase_date",
    "purchase_from",
    "purchase_price_cents",
    "warranty_expires",
    "lifetime_warranty",
    "warranty_details",
    "insured",
    "value_cents",
    "status",
    "sold_date",
    "sold_to",
    "sold_price_cents",
    "attrs",
    "notes",
)


def _values(data: ItemInput) -> list[Any]:
    raw = data.model_dump()
    raw["attrs"] = json.dumps(raw["attrs"])
    return [raw[c] for c in _COLUMNS]


def create(conn: sqlite3.Connection, data: ItemInput) -> int:
    marks = ", ".join("?" * len(_COLUMNS))
    cur = conn.execute(
        f"INSERT INTO items ({', '.join(_COLUMNS)}) VALUES ({marks})",  # noqa: S608 - fixed names
        _values(data),
    )
    return int(cur.lastrowid or 0)


def update(conn: sqlite3.Connection, item_id: int, data: ItemInput) -> None:
    assignments = ", ".join(f"{c} = ?" for c in _COLUMNS)
    conn.execute(
        f"UPDATE items SET {assignments}, updated_at = ? WHERE id = ?",  # noqa: S608 - fixed names
        (*_values(data), iso_now(), item_id),
    )


def get(conn: sqlite3.Connection, item_id: int) -> Item | None:
    row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    return Item.from_row(row) if row else None


def delete(conn: sqlite3.Connection, item_id: int) -> None:
    conn.execute("DELETE FROM items WHERE id = ?", (item_id,))


def list_items(
    conn: sqlite3.Connection,
    *,
    kind: str | None = None,
    status: str | None = "active",
    location_id: int | None = None,
    text: str | None = None,
) -> list[Item]:
    clauses, params = [], []
    if kind:
        clauses.append("kind = ?")
        params.append(kind)
    if status:
        clauses.append("status = ?")
        params.append(status)
    if location_id:
        clauses.append("location_id = ?")
        params.append(location_id)
    if text:
        like = f"%{text.strip()}%"
        clauses.append(
            "(name LIKE ? OR manufacturer LIKE ? OR model_number LIKE ?"
            " OR serial_number LIKE ? OR category LIKE ? OR attrs LIKE ?)"
        )
        params += [like] * 6
    where = " AND ".join(clauses) or "1"
    rows = conn.execute(
        f"SELECT * FROM items WHERE {where} ORDER BY name COLLATE NOCASE",  # noqa: S608
        params,
    ).fetchall()
    return [Item.from_row(r) for r in rows]


def counts_by_kind(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute("SELECT kind, COUNT(*) FROM items WHERE status = 'active' GROUP BY kind")
    return {r[0]: r[1] for r in rows}


# -- documents ----------------------------------------------------------------------------------


def link_document(conn: sqlite3.Connection, item_id: int, paperless_id: int, role: str) -> None:
    if role not in ROLES:
        raise ValueError(f"unknown role {role!r}")
    conn.execute(
        "INSERT INTO documents (paperless_id) VALUES (?) ON CONFLICT DO NOTHING", (paperless_id,)
    )
    conn.execute(
        "INSERT INTO item_documents (item_id, paperless_id, role) VALUES (?, ?, ?)"
        " ON CONFLICT DO NOTHING",
        (item_id, paperless_id, role),
    )


def unlink_document(conn: sqlite3.Connection, item_id: int, paperless_id: int, role: str) -> None:
    conn.execute(
        "DELETE FROM item_documents WHERE item_id = ? AND paperless_id = ? AND role = ?",
        (item_id, paperless_id, role),
    )


def documents_for(conn: sqlite3.Connection, item_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT d.paperless_id, d.title, d.doc_type, d.created_date, d.expires_on, l.role"
        " FROM item_documents l JOIN documents d ON d.paperless_id = l.paperless_id"
        " WHERE l.item_id = ? AND d.status != 'deleted'"
        " ORDER BY l.role, d.created_date DESC",
        (item_id,),
    ).fetchall()


def for_document(conn: sqlite3.Connection, paperless_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT i.id, i.name, i.kind, l.role FROM item_documents l JOIN items i ON i.id = l.item_id"
        " WHERE l.paperless_id = ? ORDER BY i.name",
        (paperless_id,),
    ).fetchall()


def match(conn: sqlite3.Connection, text: str) -> list[tuple[int, Item]]:
    """Things whose name, brand, model, serial or details contain words of ``text``, as
    (words matched, item), most words first. "Breville Bambino Plus" finds the "Espresso Machine"
    whose brand and model those are; "espresso maker" finds it by one word of two."""
    words = terms(text)
    if not words:
        return []
    scored = []
    for item in list_items(conn, status=None):
        fields = (item.name, item.manufacturer, item.model_number, item.serial_number)
        haystack = " ".join(str(v) for v in (*fields, *item.attrs.values()) if v).casefold()
        found = sum(1 for word in words if word in haystack)
        if found:
            scored.append((found, item))
    return sorted(scored, key=lambda pair: -pair[0])  # stable: equal scores keep name order


def link_candidates(
    conn: sqlite3.Connection, paperless_id: int, text: str | None = None, limit: int = 8
) -> list[Item]:
    """Active things a document could be linked to: matching ``text``, minus those it already is."""
    linked = {r["id"] for r in for_document(conn, paperless_id)}
    return [i for i in list_items(conn, text=text) if i.id not in linked][:limit]


def find_matches(
    conn: sqlite3.Connection,
    *,
    serial: str | None = None,
    vin: str | None = None,
    model: str | None = None,
) -> list[Item]:
    """Existing items that are clearly the same object (exact serial, VIN or model number)."""
    if serial:
        rows = conn.execute(
            "SELECT * FROM items WHERE serial_number = ? COLLATE NOCASE", (serial.strip(),)
        ).fetchall()
        if rows:
            return [Item.from_row(r) for r in rows]
    if vin:
        rows = conn.execute(
            "SELECT * FROM items WHERE kind = 'vehicle' AND json_extract(attrs, '$.vin') = ?",
            (vin.replace(" ", "").upper(),),
        )
        found = [Item.from_row(r) for r in rows]
        if found:
            return found
    if model:
        rows = conn.execute(
            "SELECT * FROM items WHERE model_number = ? COLLATE NOCASE AND status = 'active'",
            (model.strip(),),
        ).fetchall()
        return [Item.from_row(r) for r in rows]
    return []

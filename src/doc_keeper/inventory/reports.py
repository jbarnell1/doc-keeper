"""Value / insurance report: what the household owns, what it is worth, and the proof.

The CSV uses Homebox's ``HB.*`` import columns (checked against Homebox v0.26.2
``reporting/io_row.go``) so the same file can be handed to an insurer or imported into Homebox.
"""

from __future__ import annotations

import csv
import io
import sqlite3
from dataclasses import dataclass

from doc_keeper import money
from doc_keeper.inventory import items, locations, people

HB_COLUMNS = (
    "HB.import_ref",
    "HB.location",
    "HB.labels",
    "HB.quantity",
    "HB.name",
    "HB.description",
    "HB.insured",
    "HB.serial_number",
    "HB.model_number",
    "HB.manufacturer",
    "HB.notes",
    "HB.purchase_from",
    "HB.purchase_price",
    "HB.purchase_date",
    "HB.lifetime_warranty",
    "HB.warranty_expires",
    "HB.warranty_details",
    "HB.field.Value",
    "HB.field.Owner",
    "HB.field.Documents",
)


@dataclass(frozen=True)
class ReportRow:
    item: items.Item
    location: str
    owner: str
    value_cents: int | None
    proof: list[str]  # linked document titles (receipts first)

    @property
    def has_receipt(self) -> bool:
        return any(p.startswith("Receipt:") for p in self.proof)


@dataclass(frozen=True)
class Report:
    rows: list[ReportRow]
    total_cents: int
    insured_cents: int
    missing_receipts: int
    unvalued: int


def build(conn: sqlite3.Connection) -> Report:
    paths = {loc.id: loc.path for loc in locations.all_locations(conn)}
    owners = {p.id: p.name for p in people.all_people(conn)}
    rows = []
    for item in items.list_items(conn):
        value = item.value_cents or item.purchase_price_cents
        proof = [
            f"{items.ROLES.get(d['role'], d['role'])}: {d['title']}"
            for d in items.documents_for(conn, item.id)
        ]
        proof.sort(key=lambda p: not p.startswith("Receipt:"))
        rows.append(
            ReportRow(
                item,
                paths.get(item.location_id, "Not set"),
                owners.get(item.owner_person_id, "Household"),
                value * max(item.quantity, 1) if value else None,
                proof,
            )
        )
    rows.sort(key=lambda r: (r.location.casefold(), r.item.name.casefold()))
    return Report(
        rows=rows,
        total_cents=sum(r.value_cents or 0 for r in rows),
        insured_cents=sum(r.value_cents or 0 for r in rows if r.item.insured),
        missing_receipts=sum(1 for r in rows if r.item.kind == "thing" and not r.has_receipt),
        unvalued=sum(1 for r in rows if r.value_cents is None),
    )


def to_csv(report: Report) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(HB_COLUMNS)
    for row in report.rows:
        i = row.item
        description = i.subtitle if i.kind != "thing" else (i.category or "")
        writer.writerow(
            [
                f"keeper-{i.id}",
                row.location.replace(" / ", "/"),
                i.kind,
                i.quantity,
                i.name,
                description,
                str(i.insured).lower(),
                i.serial_number or "",
                i.model_number or "",
                i.manufacturer or "",
                i.notes or "",
                i.purchase_from or "",
                f"{i.purchase_price_cents / 100:.2f}" if i.purchase_price_cents else "",
                i.purchase_date or "",
                str(i.lifetime_warranty).lower(),
                i.warranty_expires or "",
                i.warranty_details or "",
                money.fmt(row.value_cents),
                row.owner,
                "; ".join(row.proof),
            ]
        )
    return out.getvalue()

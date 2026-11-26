"""Combine the model's reading with exact sources and produce typed facts.

Barcode (AAMVA) and MRZ values are exact and check-digit verified, so they replace the model's
values for the same fields. Every fact keeps its source so the UI can show where it came from.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date

from doc_keeper.extract.schema import Extraction, Identifier
from doc_keeper.vision.aamva import AamvaRecord
from doc_keeper.vision.mrz import MrzRecord
from doc_keeper.vocab import IDENTIFIER_PRIORITY

# Which identifier becomes the document's headline "Number" field, most specific first.


@dataclass(frozen=True)
class Fact:
    key: str
    value: str
    value_type: str  # text | date | money | number | id
    source: str  # model | barcode | mrz
    confidence: float


def _set_identifier(extraction: Extraction, kind: str, value: str) -> None:
    extraction.identifiers = [i for i in extraction.identifiers if i.kind != kind]
    extraction.identifiers.insert(0, Identifier(kind=kind, value=value))


def apply_license(extraction: Extraction, record: AamvaRecord) -> list[Fact]:
    extraction.doc_type = "drivers_license" if record.document == "DL" else "id_card"
    facts = []
    if record.expiry_date:
        extraction.expires_on = record.expiry_date.isoformat()
        facts.append(Fact("expires_on", extraction.expires_on, "date", "barcode", 1.0))
    if record.issue_date:
        extraction.issued_on = record.issue_date.isoformat()
        facts.append(Fact("issued_on", extraction.issued_on, "date", "barcode", 1.0))
    if record.number:
        _set_identifier(extraction, "license_number", record.number)
        facts.append(Fact("license_number", record.number, "id", "barcode", 1.0))
    if record.full_name:
        extraction.people = [
            record.full_name,
            *[p for p in extraction.people if p.lower() != record.full_name.lower()],
        ]
        facts.append(Fact("holder_name", record.full_name, "text", "barcode", 1.0))
    if record.birth_date:
        facts.append(Fact("birth_date", record.birth_date.isoformat(), "date", "barcode", 1.0))
    if record.state:
        facts.append(Fact("issuing_state", record.state, "text", "barcode", 1.0))
    return facts


def apply_mrz(extraction: Extraction, record: MrzRecord) -> list[Fact]:
    extraction.doc_type = "passport" if record.kind == "TD3" else "id_card"
    facts = []
    if record.expiry_date:
        extraction.expires_on = record.expiry_date.isoformat()
        facts.append(Fact("expires_on", extraction.expires_on, "date", "mrz", 1.0))
    kind = "passport_number" if record.kind == "TD3" else "license_number"
    _set_identifier(extraction, kind, record.number)
    facts.append(Fact(kind, record.number, "id", "mrz", 1.0))
    if record.full_name:
        extraction.people = [
            record.full_name,
            *[p for p in extraction.people if p.lower() != record.full_name.lower()],
        ]
        facts.append(Fact("holder_name", record.full_name, "text", "mrz", 1.0))
    if record.birth_date:
        facts.append(Fact("birth_date", record.birth_date.isoformat(), "date", "mrz", 1.0))
    if record.nationality:
        facts.append(Fact("nationality", record.nationality, "text", "mrz", 1.0))
    return facts


def _add_months(start: date, months: int) -> date:
    month_index = start.month - 1 + months
    year, month = start.year + month_index // 12, month_index % 12 + 1
    return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))


def derive_dates(extraction: Extraction) -> list[Fact]:
    """Dates computed by code, never by the model: warranty end = purchase date + term."""
    facts = []
    warranty = extraction.warranty
    if warranty and not warranty.until and warranty.term_months and extraction.document_date:
        warranty.until = _add_months(
            date.fromisoformat(extraction.document_date), warranty.term_months
        ).isoformat()
        facts.append(Fact("warranty_until", warranty.until, "date", "model", 1.0))
    is_card = extraction.doc_type == "warranty"
    if is_card and not extraction.expires_on and warranty and warranty.until:
        extraction.expires_on = warranty.until
    return facts


def model_facts(extraction: Extraction, confidence: float) -> list[Fact]:
    facts = [Fact(i.kind, i.value, "id", "model", confidence) for i in extraction.identifiers]
    for name in ("expires_on", "issued_on", "document_date"):
        value = getattr(extraction, name)
        if value:
            facts.append(Fact(name, value, "date", "model", confidence))
    if extraction.total:
        facts.append(
            Fact(
                "total",
                f"{extraction.total.value:.2f} {extraction.total.currency}",
                "money",
                "model",
                confidence,
            )
        )
    return facts


def primary_identifier(extraction: Extraction) -> str | None:
    by_kind = {i.kind: i.value for i in reversed(extraction.identifiers)}
    for kind in IDENTIFIER_PRIORITY:
        if kind in by_kind:
            return by_kind[kind]
    return None


def combine(model: list[Fact], exact: list[Fact]) -> list[Fact]:
    """One fact per key; exact sources win over the model."""
    merged = {f.key: f for f in model}
    merged.update({f.key: f for f in exact})
    return list(merged.values())

"""What the vision model returns for a document, validated and normalized.

Kept small on purpose: a 9B model fills a short schema reliably and a long one sloppily. Values the
model formats loosely (dates, document types, empty strings) are normalized here so the rest of
Keeper only ever sees clean data.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from doc_keeper import vocab

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%m/%d/%y",
    "%m-%d-%Y",
    "%Y/%m/%d",
    "%b %d, %Y",
    "%B %d, %Y",
    "%d %b %Y",
    "%d %B %Y",
    "%b %d %Y",
    "%B %d %Y",
)


def normalize_date(value: Any) -> str | None:
    """Any common date spelling -> 'YYYY-MM-DD', or None if it is not a real date."""
    if value in (None, "", "null", "None"):
        return None
    if isinstance(value, date):
        return value.isoformat()
    text = re.sub(r"\s+", " ", str(value).strip().rstrip(".")).replace("Sept ", "Sep ")
    for fmt in _DATE_FORMATS:
        try:
            parsed = datetime.strptime(text, fmt).date()
        except ValueError:
            continue
        if 1900 <= parsed.year <= 2100:
            return parsed.isoformat()
    return None


def _blank_to_none(value: Any) -> Any:
    if isinstance(value, str) and value.strip().lower() in ("", "null", "none", "n/a", "unknown"):
        return None
    return value.strip() if isinstance(value, str) else value


class _Part(BaseModel):
    model_config = ConfigDict(extra="ignore")

    @field_validator("*", mode="before")
    @classmethod
    def _blanks(cls, value: Any) -> Any:
        return _blank_to_none(value)


class Money(_Part):
    value: float
    currency: str = "USD"


class Identifier(_Part):
    kind: str
    value: str


class Product(_Part):
    name: str
    brand: str | None = None
    model: str | None = None
    serial: str | None = None
    price: float | None = None


class Warranty(_Part):
    term_months: int | None = None
    until: str | None = None
    details: str | None = None

    @field_validator("until", mode="after")
    @classmethod
    def _until(cls, value: str | None) -> str | None:
        return normalize_date(value)


class Vehicle(_Part):
    vin: str | None = None
    year: int | None = None
    make: str | None = None
    model: str | None = None
    plate: str | None = None


class Renewal(_Part):
    name: str | None = None
    cost: float | None = None
    period: str | None = None
    renews_on: str | None = None

    @field_validator("renews_on", mode="after")
    @classmethod
    def _renews(cls, value: str | None) -> str | None:
        return normalize_date(value)


class Extraction(_Part):
    doc_type: str = "other"
    title: str = ""
    summary: str = ""
    issuer: str | None = None
    people: list[str] = Field(default_factory=list)
    document_date: str | None = None
    issued_on: str | None = None
    expires_on: str | None = None
    total: Money | None = None
    identifiers: list[Identifier] = Field(default_factory=list)
    products: list[Product] = Field(default_factory=list)
    warranty: Warranty | None = None
    vehicle: Vehicle | None = None
    renewal: Renewal | None = None
    mrz_lines: list[str] = Field(default_factory=list)
    confidence: float = 0.5

    @field_validator("doc_type", mode="after")
    @classmethod
    def _doc_type(cls, value: str | None) -> str:
        return vocab.doc_type_for(value).slug

    @field_validator("document_date", "issued_on", "expires_on", mode="after")
    @classmethod
    def _dates(cls, value: str | None) -> str | None:
        return normalize_date(value)

    @field_validator("confidence", mode="before")
    @classmethod
    def _confidence(cls, value: Any) -> float:
        try:
            return min(max(float(value), 0.0), 1.0)
        except (TypeError, ValueError):
            return 0.5

    @field_validator("people", "mrz_lines", mode="before")
    @classmethod
    def _string_list(cls, value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        return [str(v).strip() for v in value if v and str(v).strip()][:10]

    @field_validator("identifiers", "products", mode="before")
    @classmethod
    def _object_list(cls, value: Any) -> list[Any]:
        return [v for v in value if isinstance(v, dict)][:20] if isinstance(value, list) else []

    @field_validator("total", mode="after")
    @classmethod
    def _real_total(cls, value: Money | None) -> Money | None:
        return value if value is not None and value.value > 0 else None

    @field_validator("total", "warranty", "vehicle", "renewal", mode="before")
    @classmethod
    def _object_or_none(cls, value: Any) -> Any:
        return (
            value
            if isinstance(value, dict) and any(v not in (None, "") for v in value.values())
            else None
        )


# The shape shown to the model (types written the way a person would read them).
SCHEMA_FOR_PROMPT = """{
  "doc_type": one of the type codes listed below,
  "title": short specific title,
  "summary": one or two plain sentences,
  "issuer": organization that issued it, or null,
  "people": [names of the people the document is about or for],
  "document_date": "YYYY-MM-DD" or null,
  "issued_on": "YYYY-MM-DD" or null,
  "expires_on": "YYYY-MM-DD" or null,
  "total": {"value": number, "currency": "USD"} or null,
  "identifiers": [{"kind": "license_number|passport_number|policy_number|member_id|account_last4|vin|serial_number|model_number|order_number|other", "value": "..."}],
  "products": [{"name": "...", "brand": "..." or null, "model": "..." or null, "serial": "..." or null, "price": number or null}],
  "warranty": {"term_months": number or null, "until": "YYYY-MM-DD" or null, "details": "..." or null} or null,
  "vehicle": {"vin": "...", "year": number, "make": "...", "model": "...", "plate": "..."} or null,
  "renewal": {"name": "...", "cost": number, "period": "monthly|quarterly|semiannual|yearly", "renews_on": "YYYY-MM-DD"} or null,
  "mrz_lines": [machine-readable zone lines copied exactly, if any],
  "confidence": number from 0 to 1
}"""

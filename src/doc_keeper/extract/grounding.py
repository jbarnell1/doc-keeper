"""Check extracted values against the text actually on the page.

A value the model returns but that cannot be found in the OCR text or the transcription is
suspicious (a misread or an invention). Unsupported values lower confidence; unsupported critical
values (expiry, total, identifiers) send the document to the review list.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from rapidfuzz import fuzz

from doc_keeper.extract.schema import Extraction

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def _norm(text: str) -> str:
    return _NON_ALNUM.sub(" ", text.lower()).strip()


def _compact(text: str) -> str:
    return _NON_ALNUM.sub("", text.lower())


def date_spellings(iso: str) -> list[str]:
    d = date.fromisoformat(iso)
    month, short = d.strftime("%B").lower(), d.strftime("%b").lower()
    yy = f"{d.year % 100:02d}"
    return [
        f"{d.year}{d.month:02d}{d.day:02d}",
        f"{d.month:02d}{d.day:02d}{d.year}",
        f"{d.month}{d.day:02d}{d.year}",
        f"{d.month:02d}{d.day:02d}{yy}",
        f"{d.month}{d.day}{yy}",
        f"{d.month}{d.day}{d.year}",
        f"{d.day:02d}{d.month:02d}{d.year}",
        f"{month}{d.day}{d.year}",
        f"{short}{d.day}{d.year}",
        f"{d.day}{short}{d.year}",
        f"{d.day}{month}{d.year}",
        f"{d.day:02d}{short}{yy}",
    ]


def amount_spellings(value: float) -> list[str]:
    return [f"{value:.2f}".replace(".", ""), f"{value:,.2f}".replace(",", "").replace(".", "")]


@dataclass
class Grounding:
    checked: list[str] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)

    @property
    def supported_ratio(self) -> float:
        return 1.0 if not self.checked else 1 - len(self.unsupported) / len(self.checked)

    @property
    def critical_unsupported(self) -> list[str]:
        return [u for u in self.unsupported if u.split(":")[0] in ("expires_on", "total", "id")]


def ground(
    extraction: Extraction, reference_text: str, exact: frozenset[str] = frozenset()
) -> Grounding:
    """Check model values against the page text. Labels in ``exact`` came from a barcode or MRZ
    (already verified) and are skipped."""
    compact = _compact(reference_text)
    words = _norm(reference_text)
    result = Grounding()

    def check(label: str, candidates: list[str], fuzzy: str | None = None) -> None:
        if label in exact:
            return
        result.checked.append(label)
        if any(c and c in compact for c in candidates):
            return
        if fuzzy and len(fuzzy) >= 4 and fuzz.partial_ratio(_norm(fuzzy), words) >= 88:
            return
        result.unsupported.append(label)

    for name in ("expires_on", "issued_on", "document_date"):
        value = getattr(extraction, name)
        if value:
            check(name, date_spellings(value))
    if extraction.total:
        check("total", amount_spellings(extraction.total.value))
    for ident in extraction.identifiers:
        check(f"id:{ident.kind}", [_compact(ident.value)])
    for product in extraction.products:
        for attr in ("serial", "model"):
            value = getattr(product, attr)
            if value:
                check(f"product_{attr}", [_compact(value)])
    if extraction.issuer:
        check("issuer", [_compact(extraction.issuer)], fuzzy=extraction.issuer)
    return result


def final_confidence(model_confidence: float, grounding: Grounding) -> float:
    """Blend the model's self-rating with how much of its answer the page supports."""
    score = min(model_confidence, 0.4 + 0.6 * grounding.supported_ratio)
    if grounding.critical_unsupported:
        score = min(score, 0.6)
    return round(score, 3)

"""Split a document into searchable chunks.

Chunk 0 is a "card": everything Keeper knows about the document in a few lines (title, type,
issuer, dates, numbers, items, people, summary). It is what makes "dishwasher warranty" or
"Sam's passport" findable even when the page text is sparse. The page text follows in
overlapping windows so long manuals stay searchable without one huge vector.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from doc_keeper import vocab
from doc_keeper.documents.repo import DocumentRow

WINDOW_CHARS = 1200
OVERLAP_CHARS = 200
MAX_TEXT_CHUNKS = 60  # about 70k characters: a long manual's first ~35 pages


@dataclass(frozen=True)
class ChunkText:
    seq: int
    text: str
    page: int | None = None  # page of the original, 1-based, when known (ADR-038)


def card_text(
    row: DocumentRow, facts: list[tuple[str, str]], reading: dict[str, Any] | None
) -> str:
    lines = [row.title or "Untitled document"]
    if row.doc_type:
        doc_type = vocab.doc_type_for(row.doc_type)
        lines.append(f"Type: {doc_type.label} ({doc_type.group})")
    if row.correspondent:
        lines.append(f"From: {row.correspondent}")
    for label, value in (
        ("Date", row.created_date),
        ("Issued", row.issued_on),
        ("Expires", row.expires_on),
    ):
        if value:
            lines.append(f"{label}: {value}")
    if row.amount_cents is not None:
        lines.append(f"Amount: {row.amount_cents / 100:.2f} {row.currency or 'USD'}")
    for key, value in facts:
        lines.append(f"{key.replace('_', ' ')}: {value}")
    if reading:
        for product in reading.get("products") or []:
            parts = [product.get(k) for k in ("name", "brand", "model", "serial") if product.get(k)]
            lines.append("Item: " + " ".join(str(p) for p in parts))
        if reading.get("people"):
            lines.append("People: " + ", ".join(reading["people"]))
        vehicle = reading.get("vehicle") or {}
        if any(vehicle.values()):
            lines.append("Vehicle: " + " ".join(str(v) for v in vehicle.values() if v))
    if row.summary:
        lines.append(row.summary)
    return "\n".join(lines)


def item_card_text(item: Any, location: str | None, owner: str | None, documents: list[str]) -> str:
    """Card for a thing, vehicle or property: what search and the assistant match against."""
    lines = [f"{item.name} ({item.kind})"]
    for label, value in (
        ("Category", item.category),
        ("Brand", item.manufacturer),
        ("Model", item.model_number),
        ("Serial", item.serial_number),
        ("Asset tag", item.asset_tag),
        ("Where", location),
        ("Owner", owner),
        ("Bought", item.purchase_date),
        ("From", item.purchase_from),
        ("Warranty until", "lifetime" if item.lifetime_warranty else item.warranty_expires),
    ):
        if value:
            lines.append(f"{label}: {value}")
    for key, value in item.attrs.items():
        lines.append(f"{key.replace('_', ' ')}: {value}")
    if documents:
        lines.append("Documents: " + "; ".join(documents))
    if item.notes:
        lines.append(item.notes)
    return "\n".join(lines)


def text_windows(text: str) -> list[str]:
    """Overlapping windows, cut at whitespace so words are not split."""
    clean = " ".join(text.split())
    if not clean:
        return []
    windows, start = [], 0
    while start < len(clean) and len(windows) < MAX_TEXT_CHUNKS:
        end = min(start + WINDOW_CHARS, len(clean))
        if end < len(clean):
            space = clean.rfind(" ", start + WINDOW_CHARS // 2, end)
            end = space if space > start else end
        windows.append(clean[start:end].strip())
        if end >= len(clean):
            break
        start = max(end - OVERLAP_CHARS, start + 1)
    return windows


def document_chunks(
    row: DocumentRow, content: str, facts: list[tuple[str, str]], reading: dict[str, Any] | None
) -> list[ChunkText]:
    texts = [card_text(row, facts, reading), *text_windows(content)]
    return [ChunkText(seq, text) for seq, text in enumerate(texts) if text]


_WORD = re.compile(r"[a-z0-9]{3,}")
MIN_PAGE_OVERLAP = 0.3  # share of a chunk's words that must be on a page to call it that page


def assign_pages(chunks: list[ChunkText], page_texts: list[str]) -> list[ChunkText]:
    """Label each text chunk with the page whose words it shares most. The vault's text has no
    page breaks, but its archived PDF keeps one text layer per page, so the words tell. A chunk
    straddling two pages gets the one holding more of it; the summary card (seq 0) gets none."""
    if not page_texts:
        return chunks
    pages = [set(_WORD.findall(text.lower())) for text in page_texts]
    labelled = []
    for chunk in chunks:
        page = None
        words = set(_WORD.findall(chunk.text.lower()))
        if chunk.seq > 0 and len(pages) == 1:
            page = 1
        elif chunk.seq > 0 and words:
            shared = [len(words & on_page) for on_page in pages]
            best = max(range(len(pages)), key=lambda i: shared[i])
            if shared[best] / len(words) >= MIN_PAGE_OVERLAP:
                page = best + 1
        labelled.append(ChunkText(chunk.seq, chunk.text, page))
    return labelled

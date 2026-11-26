"""Decide what to write back to the Paperless document after a reading. Pure function, tested.

Owner edits win (ADR-023, ADR-036): a field the owner set on Keeper's Edit screen
(``owner_fields``), on the capture screen, or in the Paperless UI is never overwritten. Keeper
recognizes its own earlier values via ``documents.keeper_written`` so a re-read can still refresh
them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from doc_keeper import vocab
from doc_keeper.extract.merge import primary_identifier
from doc_keeper.extract.schema import Extraction
from doc_keeper.paperless.models import Document
from doc_keeper.paperless.taxonomy import Taxonomy

_ALNUM = re.compile(r"[A-Za-z0-9]")


@dataclass(frozen=True)
class Plan:
    update: dict[str, Any]
    written: dict[str, Any]  # what Keeper set, saved to documents.keeper_written


def _auto_title(doc: Document) -> str:
    return Path(doc.original_file_name).stem if doc.original_file_name else ""


def _owner_set(current: Any, previously_written: Any, automatic: Any = None) -> bool:
    return current not in (None, "", previously_written, automatic)


def transcript_is_better(transcript: str, ocr_text: str) -> bool:
    """Replace the vault's OCR text only when the model's transcription has clearly more content."""
    new, old = len(_ALNUM.findall(transcript)), len(_ALNUM.findall(ocr_text))
    return new >= 20 and new > old * 1.15


def plan(
    doc: Document,
    extraction: Extraction,
    taxonomy: Taxonomy,
    *,
    needs_review: bool,
    previously_written: dict[str, Any],
    hint_title: str | None,
    hint_type: str | None,
    transcript: str,
    replace_text: bool,
    keeper_url: str,
    owner_fields: frozenset[str] = frozenset(),
) -> Plan:
    update: dict[str, Any] = {}
    written: dict[str, Any] = {}
    owner = owner_fields  # set on Keeper's Edit screen: never overwritten (ADR-036)

    title_locked = (
        bool(hint_title)
        or "title" in owner
        or _owner_set(doc.title, previously_written.get("title"), _auto_title(doc))
    )
    if not title_locked and extraction.title:
        update["title"] = written["title"] = extraction.title[:128]

    type_locked = (
        bool(hint_type)
        or "doc_type" in owner
        or _owner_set(doc.document_type, previously_written.get("document_type"))
    )
    if not type_locked:
        update["document_type"] = written["document_type"] = taxonomy.document_type(
            extraction.doc_type
        )

    if (
        extraction.issuer
        and "correspondent" not in owner
        and not _owner_set(doc.correspondent, previously_written.get("correspondent"))
    ):
        name = taxonomy.match_correspondent(extraction.issuer)
        update["correspondent"] = written["correspondent"] = taxonomy.correspondent(name)

    # Paperless fills `created` itself at upload, so it only counts as the owner's once it differs
    # from a date Keeper wrote earlier.
    created_locked = "created_date" in owner or (
        "created" in previously_written and doc.created not in (None, previously_written["created"])
    )
    if extraction.document_date and not created_locked:
        update["created"] = written["created"] = extraction.document_date

    inbox, review = taxonomy.tag(vocab.TAG_INBOX), taxonomy.tag(vocab.TAG_NEEDS_REVIEW)
    tags = set(doc.tags) - {inbox}
    tags = tags | {review} if needs_review else tags - {review}
    if tags != set(doc.tags):
        update["tags"] = sorted(tags)

    fields = {cf.field: cf.value for cf in doc.custom_fields}
    ours = {
        "expires_on": extraction.expires_on,
        "issued_on": extraction.issued_on,
        "amount": (
            f"{extraction.total.currency.upper()[:3] or 'USD'}{extraction.total.value:.2f}"
            if extraction.total
            else None
        ),
        "doc_number": primary_identifier(extraction),
        "keeper_link": f"{keeper_url.rstrip('/')}/d/{doc.id}",
    }
    for key, value in ours.items():
        if value is not None and key not in owner:
            fields[taxonomy.custom_field(key)] = value
    merged = [{"field": f, "value": v} for f, v in sorted(fields.items())]
    if merged != [{"field": cf.field, "value": cf.value} for cf in doc.custom_fields]:
        update["custom_fields"] = merged

    if replace_text and transcript_is_better(transcript, doc.content):
        update["content"] = transcript
    return Plan(update, written)

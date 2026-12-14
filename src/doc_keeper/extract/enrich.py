"""Job ``enrich``: read one document and file it properly (GPU-gated, ADR-013).

Steps:
 1. Fetch the original from the vault (to a scratch file) and render up to a few pages.
 2. Exact sources first: AAMVA barcode on licenses; MRZ on passports and ID cards.
 3. Photos and scans (anything Paperless had to OCR): transcribe pages with the vision model,
    because Tesseract is weak on phone photos.
 4. Structured extraction from page images + text (validated JSON, ADR-004).
 5. Exact facts override the model; every value is checked against the page text (grounding).
 6. Write title/type/issuer/date/fields/tags back to Paperless without overriding owner edits;
    record the reading in Keeper. Low confidence -> review list.
"""

from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path

from doc_keeper import activity
from doc_keeper.capture import repo as captures
from doc_keeper.clock import local_today
from doc_keeper.db import settings as tunables
from doc_keeper.db.connection import transaction
from doc_keeper.documents import edit, links, repo
from doc_keeper.extract import PIPELINE_VERSION, grounding, merge, prompts, writeback
from doc_keeper.extract.schema import Extraction
from doc_keeper.jobs import queue
from doc_keeper.jobs.queue import Job
from doc_keeper.jobs.runner import PermanentError, Registry, RetryLater
from doc_keeper.llm.ollama import OllamaError, OllamaUnavailable
from doc_keeper.paperless import originals
from doc_keeper.paperless.client import PaperlessError, PaperlessUnavailable
from doc_keeper.services import Services
from doc_keeper.vision import codes, mrz, pages

log = logging.getLogger(__name__)

READ_PAGES = 4  # rendered for barcodes/MRZ
TRANSCRIBE_PAGES = 3
EXTRACT_IMAGES = 2


def _capture_hints(svc: Services, paperless_id: int) -> dict[str, str]:
    row = svc.conn.execute(
        "SELECT id FROM captures WHERE paperless_id = ? ORDER BY id LIMIT 1", (paperless_id,)
    ).fetchone()
    capture = captures.get(svc.conn, row[0]) if row else None
    return capture.hints if capture else {}


def _transcribe(svc: Services, model: str, images: list[str]) -> tuple[str, int]:
    texts, total_ms = [], 0
    for image in images:
        result = svc.ollama.chat(
            model,
            [
                {"role": "system", "content": prompts.TRANSCRIBE_SYSTEM},
                {"role": "user", "content": prompts.TRANSCRIBE_USER, "images": [image]},
            ],
            max_tokens=2500,
        )
        texts.append(result.content.strip())
        total_ms += result.duration_ms
    return "\n\n".join(t for t in texts if t), total_ms


def read_document(svc: Services, paperless_id: int, work: Path) -> None:
    conn = svc.conn
    doc = svc.paperless.document(paperless_id)
    meta = svc.paperless.metadata(paperless_id)
    original, mime = originals.renderable_copy(svc.paperless, paperless_id, meta, work)
    page_images = pages.load_pages(original, mime, READ_PAGES)
    model = str(tunables.get(conn, "vision_model"))
    started = time.monotonic()

    license_record = codes.license_record(page_images)
    model_images = [pages.for_model(p) for p in page_images]
    # Photos and scans need the model's transcription; Office and email text is exact (ADR-041).
    ocr_was_needed = not originals.is_whole_file(meta) and (
        mime.startswith("image/") or meta.has_archive_version
    )
    transcript, transcribe_ms = ("", 0)
    if ocr_was_needed:
        transcript, transcribe_ms = _transcribe(svc, model, model_images[:TRANSCRIBE_PAGES])
    reference = "\n".join(t for t in (transcript, doc.content) if t)

    hints = _capture_hints(svc, paperless_id)
    raw = ""
    try:
        extraction, raw, _extract_ms = svc.ollama.chat_json(
            model,
            Extraction,
            prompts.extract_system(local_today()),
            prompts.extract_user(reference, hints.get("doc_type"), hints.get("title")),
            images=model_images[:EXTRACT_IMAGES],
            max_tokens=2000,
        )
    except OllamaError as exc:
        if isinstance(exc, OllamaUnavailable):
            raise
        repo.add_extraction(
            conn,
            paperless_id,
            pipeline_version=PIPELINE_VERSION,
            model=model,
            prompt_version=prompts.PROMPT_VERSION,
            raw=raw or str(exc),
            parsed=None,
            confidence=None,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        raise

    exact: list[merge.Fact] = []
    if license_record:
        exact += merge.apply_license(extraction, license_record)
    mrz_record = mrz.find(extraction.mrz_lines + reference.splitlines())
    if mrz_record:
        exact += merge.apply_mrz(extraction, mrz_record)
    if hints.get("doc_type"):
        extraction.doc_type = hints["doc_type"]
    derived = merge.derive_dates(extraction)

    exact_labels = frozenset(f.key if f.value_type == "date" else f"id:{f.key}" for f in exact)
    check = grounding.ground(extraction, reference, exact_labels)
    confidence = (
        1.0
        if (license_record or mrz_record) and not check.critical_unsupported
        else grounding.final_confidence(extraction.confidence, check)
    )
    threshold = float(tunables.get(conn, "review_confidence"))
    needs_review = confidence < threshold
    reason = None
    if needs_review:
        reason = (
            "Could not confirm on the page: " + ", ".join(check.unsupported)
            if check.unsupported
            else "Low confidence reading"
        )

    row = repo.get(conn, paperless_id)
    plan = writeback.plan(
        doc,
        extraction,
        svc.taxonomy,
        needs_review=needs_review,
        previously_written=row.keeper_written if row else {},
        hint_title=hints.get("title"),
        hint_type=hints.get("doc_type"),
        transcript=transcript,
        replace_text=bool(tunables.get(conn, "replace_ocr_text")),
        keeper_url=svc.settings.public_url,
        owner_fields=row.owner_fields if row else frozenset(),
    )
    if plan.update:
        svc.paperless.update_document(paperless_id, plan.update)

    facts = [
        f
        for f in merge.combine(merge.model_facts(extraction, confidence) + derived, exact)
        if not edit.kept_by_owner(row, f.key)
    ]
    # A type the owner set in the vault UI stays; otherwise the reading's type (ADR-023).
    doc_type = extraction.doc_type
    if "document_type" not in plan.update and doc.document_type:
        doc_type = svc.taxonomy.doc_type_slug(doc.document_type) or doc_type
    reading = edit.owner_wins(
        row,
        {
            "doc_type": doc_type,
            "title": plan.update.get("title", doc.title),
            "issued_on": extraction.issued_on,
            "expires_on": extraction.expires_on,
            "amount_cents": round(extraction.total.value * 100) if extraction.total else None,
            "currency": extraction.total.currency if extraction.total else None,
        },
    )
    total_ms = int((time.monotonic() - started) * 1000)
    with transaction(conn):
        repo.ensure(conn, paperless_id)
        repo.add_extraction(
            conn,
            paperless_id,
            pipeline_version=PIPELINE_VERSION,
            model=model,
            prompt_version=prompts.PROMPT_VERSION,
            raw=raw,
            parsed=extraction.model_dump(),
            confidence=confidence,
            duration_ms=total_ms,
        )
        repo.save_enrichment(
            conn,
            paperless_id,
            **reading,
            summary=extraction.summary,
            status="needs_review" if needs_review else "ready",
            review_reason=reason,
            enrich_version=PIPELINE_VERSION,
            keeper_written={**(row.keeper_written if row else {}), **plan.written},
        )
        repo.replace_model_fields(
            conn,
            paperless_id,
            [(f.key, f.value, f.value_type, f.source, f.confidence) for f in facts],
        )
        activity.add(
            conn,
            "read",
            f"Read: {plan.update.get('title', doc.title)}"
            + (" (needs a look)" if needs_review else ""),
            "document",
            paperless_id,
        )
        queue.enqueue(
            conn,
            "suggest",
            {"paperless_id": paperless_id},
            dedupe_key=f"suggest:{paperless_id}",
            priority=85,
        )
        queue.enqueue(
            conn,
            "index",
            {"paperless_id": paperless_id},
            dedupe_key=f"index:{paperless_id}",
            priority=80,
        )
    links.auto_link_people(conn, svc.paperless, svc.taxonomy, paperless_id, extraction.people)
    log.info(
        "read document %s as %s, confidence %.2f (transcribe %d ms, total %d ms)",
        paperless_id,
        extraction.doc_type,
        confidence,
        transcribe_ms,
        total_ms,
    )


def handle_enrich(svc: Services, job: Job) -> None:
    paperless_id = int(job.payload["paperless_id"])
    work = svc.settings.derived_dir / "work" / f"enrich-{paperless_id}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        read_document(svc, paperless_id, work)
    except PaperlessUnavailable as exc:
        raise RetryLater(120, f"vault unavailable: {exc}") from exc
    except OllamaUnavailable as exc:
        raise RetryLater(120, f"model server unavailable: {exc}") from exc
    except OllamaError:
        if job.attempts < job.max_attempts:
            raise
        # Out of retries: hand it to the owner instead of failing silently.
        repo.ensure(svc.conn, paperless_id)
        repo.mark_unreadable(
            svc.conn,
            paperless_id,
            "Keeper could not read this document automatically",
            PIPELINE_VERSION,
        )
        activity.add(
            svc.conn,
            "read",
            "Could not read a document automatically (needs a look)",
            "document",
            paperless_id,
        )
    except PaperlessError as exc:
        if exc.status == 404:
            repo.mark_deleted(svc.conn, [paperless_id])
            return
        raise PermanentError(str(exc)) from exc
    finally:
        shutil.rmtree(work, ignore_errors=True)


def register(registry: Registry[Services]) -> None:
    registry.register("enrich", needs_gpu=True)(handle_enrich)

"""End to end: sync finds documents, enrich reads and files them (fake vault + fake model)."""

from __future__ import annotations

import io
import json
import sqlite3

import pytest
import zxingcpp
from PIL import Image

from doc_keeper import vocab
from doc_keeper.config import get_settings
from doc_keeper.documents import repo
from doc_keeper.extract import PIPELINE_VERSION
from doc_keeper.extract.enrich import handle_enrich
from doc_keeper.jobs import queue
from doc_keeper.jobs.runner import RetryLater
from doc_keeper.llm.ollama import OllamaError
from doc_keeper.paperless.sync import handle_reconcile, handle_sync
from doc_keeper.services import Services
from tests import media
from tests.fakes import FakeOllama, FakePaperless
from tests.test_readers import AAMVA_SAMPLE
from tests.test_reading_rules import RECEIPT_TEXT

RECEIPT_JSON = json.dumps(
    {
        "doc_type": "receipt",
        "title": "Home Depot receipt: Whirlpool dishwasher",
        "summary": "Purchase of a Whirlpool dishwasher.",
        "issuer": "The Home Depot",
        "document_date": "2026-09-12",
        "total": {"value": 793.35, "currency": "USD"},
        "products": [{"name": "Dishwasher", "brand": "Whirlpool", "model": "WDT750SAKZ"}],
        "identifiers": [{"kind": "model_number", "value": "WDT750SAKZ"}],
        "confidence": 0.93,
    }
)


@pytest.fixture
def vault() -> FakePaperless:
    return FakePaperless()


@pytest.fixture
def model() -> FakeOllama:
    return FakeOllama()


@pytest.fixture
def svc(conn: sqlite3.Connection, vault: FakePaperless, model: FakeOllama) -> Services:
    return Services(
        settings=get_settings(), conn=conn, paperless=vault.client(), ollama=model.client()
    )


def _run_queue(svc: Services, kind: str) -> None:
    from doc_keeper.extract import enrich
    from doc_keeper.paperless import sync

    handlers = {"enrich": enrich.handle_enrich, "sync": sync.handle_sync}
    while job := queue.claim(svc.conn, "t", [kind]):
        handlers[kind](svc, job)
        queue.complete(svc.conn, job.id)


def test_sync_then_enrich_files_a_photographed_receipt(
    svc: Services, vault: FakePaperless, model: FakeOllama
) -> None:
    inbox = svc.taxonomy.tag(vocab.TAG_INBOX)
    doc = vault.add_document(
        "IMG_2041",
        media.jpeg("receipt"),
        mime="image/jpeg",
        filename="IMG_2041.jpg",
        text="T0TAL 7?3.35",
        has_archive=True,
    )
    doc.tags = [inbox]
    model.transcripts = [RECEIPT_TEXT]
    model.extractions = [RECEIPT_JSON]

    handle_sync(svc, queue.Job(0, "sync", {}, 1, 1, None))
    assert queue.counts(svc.conn) == {"pending": 2}  # enrich + index
    _run_queue(svc, "enrich")

    assert doc.title == "Home Depot receipt: Whirlpool dishwasher"
    assert vault.named["document_types"][doc.document_type] == "Receipt"
    assert vault.named["correspondents"][doc.correspondent] == "The Home Depot"
    assert doc.created == "2026-09-12" and inbox not in doc.tags
    assert doc.text == RECEIPT_TEXT  # the weak OCR text was replaced
    row = repo.get(svc.conn, doc.id)
    assert (row.status, row.amount_cents, row.enrich_version) == ("ready", 79335, PIPELINE_VERSION)
    fields = {f["key"]: f["value"] for f in repo.fields(svc.conn, doc.id)}
    assert fields["model_number"] == "WDT750SAKZ" and fields["total"] == "793.35 USD"

    # Keeper's own write-back changed `modified`; the next sync must not re-read the document.
    handle_sync(svc, queue.Job(0, "sync", {}, 1, 1, None))
    pending = svc.conn.execute("SELECT kind FROM jobs WHERE status='pending'").fetchall()
    assert sorted(r[0] for r in pending) == ["index", "suggest"]  # no re-read queued


def test_license_barcode_beats_the_model(
    svc: Services, vault: FakePaperless, model: FakeOllama
) -> None:
    barcode = zxingcpp.create_barcode(AAMVA_SAMPLE, zxingcpp.BarcodeFormat.PDF417)
    card = Image.new("RGB", (900, 600), "white")
    card.paste(Image.fromarray(zxingcpp.write_barcode_to_image(barcode, scale=3)), (40, 150))
    raw = io.BytesIO()
    card.save(raw, "PNG")
    doc = vault.add_document(
        "license back", raw.getvalue(), mime="image/png", filename="license.png", has_archive=True
    )
    model.extractions = [
        json.dumps(
            {
                "doc_type": "id_card",
                "title": "Ohio license",
                "expires_on": "2027-01-01",
                "confidence": 0.4,
            }
        )
    ]
    handle_sync(svc, queue.Job(0, "sync", {}, 1, 1, None))
    _run_queue(svc, "enrich")

    row = repo.get(svc.conn, doc.id)
    assert row.doc_type == "drivers_license" and row.expires_on == "2028-03-21"
    assert row.status == "ready"  # exact source: confidence 1.0
    facts = {f["key"]: (f["value"], f["source"]) for f in repo.fields(svc.conn, doc.id)}
    assert facts["license_number"] == ("K12-345-678", "barcode")
    assert facts["holder_name"] == ("Alex Q Rivera", "barcode")
    number_field = svc.taxonomy.custom_field("doc_number")
    assert {"field": number_field, "value": "K12-345-678"} in doc.custom_fields


def test_unsupported_values_send_the_document_to_review(
    svc: Services, vault: FakePaperless, model: FakeOllama
) -> None:
    doc = vault.add_document("scan", media.jpeg(), mime="image/jpeg", has_archive=True)
    model.transcripts = [RECEIPT_TEXT]
    model.extractions = [
        json.dumps(
            {**json.loads(RECEIPT_JSON), "total": {"value": 999.99}, "expires_on": "2030-01-01"}
        )
    ]
    handle_sync(svc, queue.Job(0, "sync", {}, 1, 1, None))
    _run_queue(svc, "enrich")
    row = repo.get(svc.conn, doc.id)
    assert row.status == "needs_review" and "total" in row.review_reason
    assert svc.taxonomy.tag(vocab.TAG_NEEDS_REVIEW) in doc.tags


def test_unreadable_reply_retries_then_asks_the_owner(
    svc: Services, vault: FakePaperless, model: FakeOllama
) -> None:
    doc = vault.add_document("blurry", media.jpeg(), mime="image/jpeg", has_archive=True)
    model.default_extraction = "Sorry, I cannot read this."
    handle_sync(svc, queue.Job(0, "sync", {}, 1, 1, None))
    job = queue.claim(svc.conn, "t", ["enrich"])
    with pytest.raises(OllamaError):
        handle_enrich(svc, job)  # attempt 1 of 4: let the runner retry
    final = queue.Job(job.id, "enrich", job.payload, attempts=4, max_attempts=4, dedupe_key=None)
    handle_enrich(svc, final)
    row = repo.get(svc.conn, doc.id)
    assert row.status == "needs_review" and "could not read" in row.review_reason
    raw_rows = svc.conn.execute(
        "SELECT parsed FROM extractions WHERE paperless_id=?", (doc.id,)
    ).fetchall()
    assert raw_rows and all(r[0] is None for r in raw_rows)  # failures are recorded for debugging


def test_a_reply_that_loops_gives_up_instead_of_retrying_forever(
    svc: Services, vault: FakePaperless, model: FakeOllama
) -> None:
    """Ollama stops a looping reply with a 500: the document's fault, not an outage."""
    from doc_keeper.llm.ollama import OllamaUnavailable
    from doc_keeper.paperless.sync import requeue_outdated

    doc = vault.add_document("loops", media.jpeg(), mime="image/jpeg", has_archive=True)
    handle_sync(svc, queue.Job(0, "sync", {}, 1, 1, None))
    job = queue.claim(svc.conn, "t", ["enrich"])
    model.fail_text = '{"error":"prediction aborted, token repeat limit reached"}'
    model.fail_next = [500, 500]
    with pytest.raises(OllamaError) as caught:
        handle_enrich(svc, job)
    assert not isinstance(caught.value, OllamaUnavailable)
    final = queue.Job(job.id, "enrich", job.payload, attempts=4, max_attempts=4, dedupe_key=None)
    handle_enrich(svc, final)
    queue.complete(svc.conn, job.id)
    assert repo.get(svc.conn, doc.id).status == "needs_review"
    assert requeue_outdated(svc.conn) == 0  # the hourly sweep leaves it alone


def test_a_server_error_still_waits_without_spending_an_attempt(
    svc: Services, vault: FakePaperless, model: FakeOllama
) -> None:
    vault.add_document("photo", media.jpeg(), mime="image/jpeg", has_archive=True)
    handle_sync(svc, queue.Job(0, "sync", {}, 1, 1, None))
    model.fail_next = [500]
    with pytest.raises(RetryLater):
        handle_enrich(svc, queue.claim(svc.conn, "t", ["enrich"]))


def test_born_digital_pdf_skips_transcription(
    svc: Services, vault: FakePaperless, model: FakeOllama
) -> None:
    vault.add_document("manual", media.pdf(), text="Whirlpool dishwasher owner's manual " * 20)
    handle_sync(svc, queue.Job(0, "sync", {}, 1, 1, None))
    _run_queue(svc, "enrich")
    from doc_keeper.extract.prompts import TRANSCRIBE_SYSTEM

    assert not [c for c in model.calls if c["messages"][0]["content"] == TRANSCRIBE_SYSTEM]


def test_reconcile_hides_documents_removed_from_the_vault(
    svc: Services, vault: FakePaperless
) -> None:
    keep = vault.add_document("keep")
    gone = vault.add_document("gone")
    handle_sync(svc, queue.Job(0, "sync", {}, 1, 1, None))
    del vault.docs[gone.id]
    handle_reconcile(svc, queue.Job(0, "reconcile", {}, 1, 1, None))
    assert repo.get(svc.conn, gone.id).status == "deleted"
    assert repo.get(svc.conn, keep.id).status != "deleted"


def test_zero_totals_mean_no_total() -> None:
    from doc_keeper.extract.schema import Extraction

    assert Extraction.model_validate({"total": {"value": 0}}).total is None


def test_outdated_readings_are_requeued(svc: Services, vault: FakePaperless) -> None:
    from doc_keeper.paperless.sync import requeue_outdated

    doc = vault.add_document("old")
    handle_sync(svc, queue.Job(0, "sync", {}, 1, 1, None))
    svc.conn.execute("DELETE FROM jobs")
    svc.conn.execute("UPDATE documents SET enrich_version = ?", (PIPELINE_VERSION,))
    assert requeue_outdated(svc.conn) == 0
    svc.conn.execute("UPDATE documents SET enrich_version = 0 WHERE paperless_id = ?", (doc.id,))
    assert requeue_outdated(svc.conn) == 1


def test_a_reread_after_an_owner_edit_keeps_their_values(
    svc: Services, vault: FakePaperless, model: FakeOllama
) -> None:
    from doc_keeper.documents import edit

    doc = vault.add_document("IMG_2041", media.jpeg("receipt"), mime="image/jpeg")
    model.transcripts = [RECEIPT_TEXT, RECEIPT_TEXT]
    model.extractions = [RECEIPT_JSON, RECEIPT_JSON]
    handle_sync(svc, queue.Job(0, "sync", {}, 1, 1, None))
    _run_queue(svc, "enrich")

    owner = edit.DocumentEdit.model_validate(
        {
            "title": "Kitchen dishwasher",
            "doc_type": "receipt",
            "correspondent": "Home Depot Pro Desk",
            "created_date": "2026-09-12",
            "amount": "800.00",
            "facts": {"model_number": ""},  # Keeper's model number was wrong: remove it
        }
    )
    edit.save(svc.conn, svc.paperless, svc.taxonomy, doc.id, owner)
    enrich_again = queue.Job(0, "enrich", {"paperless_id": doc.id}, 1, 4, None)
    handle_enrich(svc, enrich_again)

    assert doc.title == "Kitchen dishwasher"
    assert vault.named["correspondents"][doc.correspondent] == "Home Depot Pro Desk"
    row = repo.get(svc.conn, doc.id)
    assert (row.title, row.correspondent, row.amount_cents) == (
        "Kitchen dishwasher",
        "Home Depot Pro Desk",
        80000,
    )
    fields = {f["key"]: f["value"] for f in repo.fields(svc.conn, doc.id)}
    assert "model_number" not in fields and fields["total"] == "800.00 USD"

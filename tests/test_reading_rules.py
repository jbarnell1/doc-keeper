"""Grounding, write-back rules, scheduler and GPU gate (pure logic)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, time

import httpx
import pytest

from doc_keeper import vocab
from doc_keeper.extract import grounding, writeback
from doc_keeper.extract.schema import Extraction
from doc_keeper.jobs.scheduler import DailyAt, Every, Scheduler, Task
from doc_keeper.llm import gpu_gate
from doc_keeper.paperless.models import CustomFieldValue, Document
from doc_keeper.paperless.taxonomy import Taxonomy
from tests.fakes import FakePaperless

RECEIPT_TEXT = """THE HOME DEPOT #3901
ANYTOWN, OH
09/12/2026 14:22
WHIRLPOOL DISHWASHER WDT750SAKZ
SKU 1009876543   $649.00
TOTAL      $793.35"""


def _receipt(**over) -> Extraction:
    data = {
        "doc_type": "receipt",
        "title": "Home Depot receipt: Whirlpool dishwasher",
        "issuer": "The Home Depot",
        "document_date": "2026-09-12",
        "total": {"value": 793.35, "currency": "USD"},
        "products": [{"name": "Dishwasher", "brand": "Whirlpool", "model": "WDT750SAKZ"}],
        "confidence": 0.95,
    }
    return Extraction.model_validate({**data, **over})


def test_grounding_finds_dates_amounts_and_models_in_other_spellings() -> None:
    check = grounding.ground(_receipt(), RECEIPT_TEXT)
    assert check.unsupported == [] and check.supported_ratio == 1.0
    assert grounding.final_confidence(0.95, check) == 0.95


def test_invented_values_are_caught_and_cap_confidence() -> None:
    made_up = _receipt(total={"value": 812.10}, expires_on="2029-09-12")
    check = grounding.ground(made_up, RECEIPT_TEXT)
    assert set(check.critical_unsupported) == {"expires_on", "total"}
    assert grounding.final_confidence(0.99, check) <= 0.6


def _doc(**over) -> Document:
    base = {
        "id": 7,
        "title": "IMG_2041",
        "original_file_name": "IMG_2041.jpg",
        "tags": [],
        "added": "2026-10-04T15:00:00-05:00",
        "created": "2026-10-04",
        "content": "TOTAL 1",
    }
    return Document.model_validate({**base, **over})


def _plan(doc: Document, extraction: Extraction, taxonomy: Taxonomy, **kw) -> writeback.Plan:
    args = {
        "needs_review": False,
        "previously_written": {},
        "hint_title": None,
        "hint_type": None,
        "transcript": "",
        "replace_text": True,
        "keeper_url": "https://host/docs",
    }
    return writeback.plan(doc, extraction, taxonomy, **{**args, **kw})


def test_writeback_fills_an_automatic_document() -> None:
    server = FakePaperless()
    taxonomy = Taxonomy(server.client())
    inbox = taxonomy.tag(vocab.TAG_INBOX)
    other_field = server.client().create_custom_field("Mine", "string").id
    doc = _doc(tags=[inbox, 99], custom_fields=[{"field": other_field, "value": "keep me"}])
    plan = _plan(doc, _receipt(), taxonomy, transcript=RECEIPT_TEXT)
    update = plan.update
    assert update["title"] == "Home Depot receipt: Whirlpool dishwasher"
    assert update["document_type"] == taxonomy.document_type("receipt")
    assert update["created"] == "2026-09-12"
    assert update["tags"] == [99]  # inbox removed, unrelated tag kept
    values = {f["field"]: f["value"] for f in update["custom_fields"]}
    assert values[other_field] == "keep me"
    assert values[taxonomy.custom_field("amount")] == "USD793.35"
    assert values[taxonomy.custom_field("keeper_link")] == "https://host/docs/d/7"
    assert update["content"] == RECEIPT_TEXT  # transcription beats the weak OCR text
    assert plan.written.keys() == {"title", "document_type", "correspondent", "created"}


def test_owner_choices_are_never_overwritten() -> None:
    server = FakePaperless()
    taxonomy = Taxonomy(server.client())
    owner_type = taxonomy.document_type("warranty")
    doc = _doc(title="Dishwasher paperwork", document_type=owner_type)
    plan = _plan(doc, _receipt(), taxonomy, previously_written={"title": "Old keeper title"})
    assert "title" not in plan.update and "document_type" not in plan.update

    hinted = _plan(_doc(), _receipt(), taxonomy, hint_title="My title", hint_type="warranty")
    assert "title" not in hinted.update and "document_type" not in hinted.update


def test_keeper_may_refresh_its_own_earlier_values() -> None:
    server = FakePaperless()
    taxonomy = Taxonomy(server.client())
    old_type = taxonomy.document_type("invoice")
    doc = _doc(title="Old keeper title", document_type=old_type, created="2026-01-01")
    plan = _plan(
        doc,
        _receipt(),
        taxonomy,
        previously_written={
            "title": "Old keeper title",
            "document_type": old_type,
            "created": "2026-01-01",
        },
    )
    assert plan.update["title"].startswith("Home Depot")
    assert plan.update["document_type"] == taxonomy.document_type("receipt")
    assert plan.update["created"] == "2026-09-12"


def test_review_tag_follows_confidence_and_correspondents_are_deduped() -> None:
    server = FakePaperless()
    taxonomy = Taxonomy(server.client())
    existing = taxonomy.correspondent("Home Depot")
    review = taxonomy.tag(vocab.TAG_NEEDS_REVIEW)
    flagged = _plan(_doc(), _receipt(), taxonomy, needs_review=True).update
    assert review in flagged["tags"]
    assert flagged["correspondent"] == existing  # "The Home Depot" matched "Home Depot"
    cleared = _plan(_doc(tags=[review]), _receipt(), taxonomy).update
    assert review not in cleared["tags"]


def test_nothing_to_write_when_already_current() -> None:
    server = FakePaperless()
    taxonomy = Taxonomy(server.client())
    first = _plan(_doc(), _receipt(), taxonomy)
    applied = _doc(
        **{k: v for k, v in first.update.items() if k != "content"}, content=RECEIPT_TEXT
    )
    applied.custom_fields = [CustomFieldValue(**cf) for cf in first.update["custom_fields"]]
    again = _plan(applied, _receipt(), taxonomy, previously_written=first.written)
    assert set(again.update) <= {"title", "document_type", "correspondent", "created"}
    assert "custom_fields" not in again.update and "tags" not in again.update


def test_scheduler_intervals_and_daily_times(conn: sqlite3.Connection) -> None:
    scheduler = Scheduler(
        [
            Task("sync", "sync", Every(lambda c: 120)),
            Task("backup", "backup", DailyAt(lambda c: time(3, 45))),
        ]
    )
    t0 = datetime(2026, 10, 4, 7, 0, tzinfo=UTC)  # 02:00 in Chicago
    assert scheduler.tick(conn, t0) == ["sync"]
    assert scheduler.tick(conn, t0.replace(minute=1)) == []
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1
    t1 = datetime(2026, 10, 4, 9, 0, tzinfo=UTC)  # 04:00 in Chicago
    assert set(scheduler.tick(conn, t1)) == {"sync", "backup"}


def test_gpu_gate() -> None:
    busy = gpu_gate.check(
        util_max=40, free_min_mib=2048, model_loaded=False, sampler=lambda: (8000, 95), samples=1
    )
    assert not busy.clear and "busy" in busy.reason
    tight = gpu_gate.check(
        util_max=40, free_min_mib=2048, model_loaded=False, sampler=lambda: (900, 5), samples=1
    )
    assert not tight.clear
    warm = gpu_gate.check(
        util_max=40, free_min_mib=2048, model_loaded=True, sampler=lambda: (900, 5), samples=1
    )
    assert warm.clear

    def broken() -> tuple[int, int]:
        raise RuntimeError("no nvidia-smi")

    assert gpu_gate.check(
        util_max=40, free_min_mib=2048, model_loaded=False, sampler=broken, samples=1
    ).clear
    remote_down = gpu_gate.check(
        util_max=40,
        free_min_mib=2048,
        model_loaded=False,
        sampler=broken,
        samples=1,
        unreadable_opens=False,
    )
    assert not remote_down.clear and "waiting" in remote_down.reason


def test_gpu_gateway_sampler(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_get(url: str, timeout: float) -> httpx.Response:
        body = {"memory_free_mib": 9500, "utilization_pct": 12, "ollama_loaded": []}
        return httpx.Response(200, json=body, request=httpx.Request("GET", url))

    monkeypatch.setattr(gpu_gate.httpx, "get", fake_get)
    assert gpu_gate.gateway_sampler("https://gpu.test/gpu")() == (9500, 12)

    def offline(url: str, timeout: float) -> httpx.Response:
        raise httpx.ConnectError("no route", request=httpx.Request("GET", url))

    monkeypatch.setattr(gpu_gate.httpx, "get", offline)
    with pytest.raises(RuntimeError, match="unreachable"):
        gpu_gate.gateway_sampler("https://gpu.test/gpu")()


def test_warranty_end_is_computed_from_purchase_date_and_term() -> None:
    from doc_keeper.extract.merge import derive_dates

    receipt = _receipt(warranty={"term_months": 36}, document_date="2026-01-31")
    facts = derive_dates(receipt)
    assert receipt.warranty.until == "2029-01-31"
    assert facts[0].key == "warranty_until" and receipt.expires_on is None  # a receipt, not a card
    card = Extraction.model_validate(
        {"doc_type": "warranty", "document_date": "2024-02-29", "warranty": {"term_months": 12}}
    )
    derive_dates(card)
    assert card.expires_on == "2025-02-28"  # leap day rolls back to month end

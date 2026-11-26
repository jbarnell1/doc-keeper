"""Editing a document in Keeper writes the vault first and locks the owner's fields (ADR-036)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from doc_keeper import vocab
from doc_keeper.documents import edit, repo
from doc_keeper.extract import writeback
from doc_keeper.extract.schema import Extraction
from doc_keeper.paperless.client import PaperlessError
from doc_keeper.paperless.models import Document
from doc_keeper.paperless.taxonomy import Taxonomy
from tests.fakes import FakePaperless


def _keeper_doc(conn: sqlite3.Connection, pid: int, **values: Any) -> None:
    repo.ensure(conn, pid, values.get("title", "Scan 0042"))
    repo.save_enrichment(
        conn,
        pid,
        doc_type=values.get("doc_type", "receipt"),
        title=values.get("title", "Scan 0042"),
        summary="",
        issued_on=None,
        expires_on=values.get("expires_on"),
        amount_cents=values.get("amount_cents"),
        currency="USD" if values.get("amount_cents") else None,
        status=values.get("status", "ready"),
        review_reason="Low confidence reading" if values.get("status") == "needs_review" else None,
        enrich_version=1,
        keeper_written={},
    )
    repo.replace_model_fields(
        conn,
        pid,
        [
            ("serial_number", "SN-WRONG", "id", "model", 0.4),
            ("order_number", "778899", "id", "model", 0.9),
            ("expires_on", values.get("expires_on") or "2027-01-01", "date", "model", 0.9),
        ],
    )


def _edit(**changes: Any) -> edit.DocumentEdit:
    data: dict[str, Any] = {
        "title": "Dishwasher receipt",
        "doc_type": "receipt",
        "correspondent": "The Home Depot",
        "created_date": "2026-09-30",
        "expires_on": "",
        "amount": "649.00",
        "facts": {"serial_number": "SN-RIGHT-123", "order_number": ""},
    }
    data.update(changes)
    return edit.DocumentEdit.model_validate(data)


@pytest.fixture
def vault() -> FakePaperless:
    return FakePaperless()


def test_edit_input_is_validated() -> None:
    with pytest.raises(ValidationError, match="choose a document type"):
        _edit(doc_type="spaceship")
    with pytest.raises(ValidationError, match="not a number"):
        _edit(amount="twelve")
    with pytest.raises(ValidationError):
        _edit(title="   ")
    assert _edit(amount="$1,299.5").amount_cents == 129950
    assert _edit(currency="eur").currency == "EUR"


def test_save_writes_the_vault_then_keeper(conn: sqlite3.Connection, vault: FakePaperless) -> None:
    taxonomy = Taxonomy(vault.client())
    doc = vault.add_document("Scan 0042")
    review = taxonomy.tag(vocab.TAG_NEEDS_REVIEW)
    keeper_link = taxonomy.custom_field("keeper_link")
    doc.tags = [review]
    doc.custom_fields = [{"field": keeper_link, "value": "https://x/docs/d/1"}]
    _keeper_doc(conn, doc.id, expires_on="2027-01-01", status="needs_review")

    changes = edit.save(conn, vault.client(), taxonomy, doc.id, _edit())

    # the vault got the owner's values, keeps fields Keeper does not manage, loses the review tag
    assert doc.title == "Dishwasher receipt" and doc.created == "2026-09-30"
    assert taxonomy.name_of("correspondents", doc.correspondent) == "The Home Depot"
    fields = {f["field"]: f["value"] for f in doc.custom_fields}
    assert fields[keeper_link] == "https://x/docs/d/1"
    assert fields[taxonomy.custom_field("amount")] == "USD649.00"
    assert fields[taxonomy.custom_field("doc_number")] == "SN-RIGHT-123"
    assert taxonomy.custom_field("expires_on") not in fields
    assert review not in doc.tags

    row = repo.get(conn, doc.id)
    assert row is not None
    assert (row.title, row.correspondent, row.created_date, row.expires_on) == (
        "Dishwasher receipt",
        "The Home Depot",
        "2026-09-30",
        None,
    )
    assert row.amount_cents == 64900 and row.status == "ready" and row.review_reason is None
    assert {"title", "correspondent", "created_date", "expires_on", "amount", "doc_number"} <= (
        row.owner_fields
    )
    assert "fact:serial_number" in row.owner_fields and "fact:order_number" in row.owner_fields
    assert "doc_type" not in changes.owner  # unchanged fields are not claimed

    facts = {f["key"]: (f["value"], f["source"]) for f in repo.fields(conn, doc.id)}
    assert facts["serial_number"] == ("SN-RIGHT-123", "user")
    assert "order_number" not in facts and "expires_on" not in facts
    assert facts["document_date"] == ("2026-09-30", "user")
    assert facts["total"] == ("649.00 USD", "user")
    jobs = conn.execute("SELECT kind, payload FROM jobs").fetchall()
    assert ("index", {"paperless_id": doc.id}) in [(k, json.loads(p)) for k, p in jobs]


def test_nothing_changes_when_the_vault_is_down(
    conn: sqlite3.Connection, vault: FakePaperless
) -> None:
    taxonomy = Taxonomy(vault.client())
    doc = vault.add_document("Scan 0042")
    _keeper_doc(conn, doc.id)
    vault.fail_next = [503]
    with pytest.raises(PaperlessError):
        edit.save(conn, vault.client(), taxonomy, doc.id, _edit())
    row = repo.get(conn, doc.id)
    assert row is not None and row.title == "Scan 0042" and not row.owner_fields
    assert doc.title == "Scan 0042"


def test_an_unchanged_save_writes_nothing(conn: sqlite3.Connection, vault: FakePaperless) -> None:
    taxonomy = Taxonomy(vault.client())
    doc = vault.add_document("Scan 0042")
    _keeper_doc(conn, doc.id)
    edit.save(conn, vault.client(), taxonomy, doc.id, _edit())
    modified = doc.modified
    again = edit.save(conn, vault.client(), taxonomy, doc.id, _edit())
    assert again.empty and doc.modified == modified


def test_a_reread_keeps_what_the_owner_set(conn: sqlite3.Connection, vault: FakePaperless) -> None:
    taxonomy = Taxonomy(vault.client())
    doc = vault.add_document("Scan 0042")
    _keeper_doc(conn, doc.id, expires_on="2027-01-01")
    edit.save(conn, vault.client(), taxonomy, doc.id, _edit())  # clears the expiry
    row = repo.get(conn, doc.id)
    assert row is not None

    reading = Extraction.model_validate(
        {
            "doc_type": "invoice",
            "title": "Model's title",
            "issuer": "Lowe's",
            "document_date": "2026-01-01",
            "expires_on": "2030-01-01",
            "total": {"value": 1.0, "currency": "USD"},
            "identifiers": [{"kind": "serial_number", "value": "SN-WRONG"}],
        }
    )
    vault_doc = Document.model_validate(doc.as_json())
    plan = writeback.plan(
        vault_doc,
        reading,
        taxonomy,
        needs_review=False,
        previously_written={"title": "Dishwasher receipt"},  # even Keeper's own old value
        hint_title=None,
        hint_type=None,
        transcript="",
        replace_text=False,
        keeper_url="https://x/docs",
        owner_fields=row.owner_fields,
    )
    assert "title" not in plan.update and "correspondent" not in plan.update
    assert "created" not in plan.update
    assert "document_type" in plan.update  # the owner never touched the type
    fields = {f["field"]: f["value"] for f in plan.update.get("custom_fields", [])}
    assert fields[taxonomy.custom_field("amount")] == "USD649.00"
    assert taxonomy.custom_field("expires_on") not in fields

    kept = edit.owner_wins(
        row,
        {
            "doc_type": "invoice",
            "title": "Model's title",
            "issued_on": None,
            "expires_on": "2030-01-01",
            "amount_cents": 100,
            "currency": "USD",
        },
    )
    assert kept["title"] == "Dishwasher receipt" and kept["expires_on"] is None
    assert kept["amount_cents"] == 64900 and kept["doc_type"] == "invoice"
    assert edit.kept_by_owner(row, "serial_number") and not edit.kept_by_owner(row, "vin")


def test_taxonomy_keeps_the_vaults_capitalization(vault: FakePaperless) -> None:
    taxonomy = Taxonomy(vault.client())
    home_depot = taxonomy.correspondent("The Home Depot")
    assert Taxonomy(vault.client()).name_of("correspondents", home_depot) == "The Home Depot"
    assert taxonomy.match_correspondent("THE HOME DEPOT #3901") == "The Home Depot"


def test_edit_screen_end_to_end(client: TestClient, server: FakePaperless) -> None:
    from doc_keeper.config import get_settings
    from doc_keeper.db.connection import session

    doc = server.add_document("Scan 0042")
    with session(get_settings().db_path) as conn:
        _keeper_doc(conn, doc.id, expires_on="2027-01-01", status="needs_review")

    page = client.get(f"/d/{doc.id}")
    assert f'href="/docs/d/{doc.id}/edit"' in page.text and "Fix in vault" not in page.text
    form = client.get(f"/d/{doc.id}/edit").text
    assert 'value="Scan 0042"' in form and 'name="fact__serial_number"' in form
    assert '<option value="receipt" selected>' in form and 'value="2027-01-01"' in form

    bad = client.post(f"/d/{doc.id}/edit", data={"title": "", "doc_type": "receipt"})
    assert "Not saved" in bad.text

    saved = client.post(
        f"/d/{doc.id}/edit",
        data={
            "title": "Dishwasher receipt",
            "doc_type": "receipt",
            "correspondent": "The Home Depot",
            "created_date": "2026-09-30",
            "expires_on": "2027-01-01",
            "amount": "649.00",
            "currency": "USD",
            "fact__serial_number": "SN-RIGHT-123",
            "fact__order_number": "778899",
            "new_fact_key": "model_number",
            "new_fact_value": "WDT750SAKZ",
        },
        follow_redirects=False,
    )
    assert saved.status_code == 303 and saved.headers["location"].endswith("?saved=1")
    after = client.get(saved.headers["location"].removeprefix("/docs")).text
    assert "Saved in Keeper and the vault." in after and "Dishwasher receipt" in after
    assert "WDT750SAKZ" in after and "Needs a look" not in after
    assert doc.title == "Dishwasher receipt"

    server.fail_next = [503]
    down = client.post(f"/d/{doc.id}/edit", data={"title": "Other", "doc_type": "receipt"})
    assert "could not be reached" in down.text

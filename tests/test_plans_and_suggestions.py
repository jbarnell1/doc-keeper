from __future__ import annotations

import csv
import io
import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from doc_keeper import reminders
from doc_keeper.documents import repo as documents
from doc_keeper.inventory import items, maintenance, reports, subscriptions, suggestions


def _reading(
    conn: sqlite3.Connection,
    pid: int,
    doc_type: str,
    parsed: dict,
    correspondent: str | None = None,
    expires_on: str | None = None,
) -> None:
    documents.ensure(conn, pid, f"doc {pid}")
    documents.save_enrichment(
        conn,
        pid,
        doc_type=doc_type,
        title=f"doc {pid}",
        summary="",
        issued_on=None,
        expires_on=expires_on,
        amount_cents=None,
        currency=None,
        status="ready",
        review_reason=None,
        enrich_version=1,
        keeper_written={},
    )
    if correspondent:
        conn.execute(
            "UPDATE documents SET correspondent = ? WHERE paperless_id = ?", (correspondent, pid)
        )
    documents.add_extraction(
        conn,
        pid,
        pipeline_version=1,
        model="m",
        prompt_version="p",
        raw="",
        parsed=parsed,
        confidence=0.9,
        duration_ms=1,
    )


def test_plan_input_masks_bank_numbers_but_keeps_policy_numbers() -> None:
    bank = subscriptions.PlanInput(name="Checking", kind="account", account_hint="12345678901234")
    policy = subscriptions.PlanInput(name="Auto", kind="insurance", account_hint="SF-123-456-789")
    assert bank.account_hint == "•••• 1234" and policy.account_hint == "SF-123-456-789"
    with pytest.raises(ValidationError):
        subscriptions.PlanInput(name="x", period="fortnightly")


def test_renewals_roll_forward_and_yearly_cost(conn: sqlite3.Connection) -> None:
    netflix = subscriptions.create(
        conn,
        subscriptions.PlanInput(
            name="Netflix", cost_cents="15.49", period="monthly", renews_on="2026-01-31"
        ),
    )
    lease = subscriptions.create(
        conn,
        subscriptions.PlanInput(
            name="Gym", period="yearly", renews_on="2025-03-01", auto_renew=False
        ),
    )
    assert subscriptions.roll_forward(conn, today=date(2026, 10, 4)) == 1
    assert subscriptions.get(conn, netflix).renews_on == "2026-10-31"  # month-end kept sane
    assert subscriptions.get(conn, lease).renews_on == "2025-03-01"  # not auto-renewing
    assert subscriptions.yearly_total(subscriptions.list_plans(conn)) == 1549 * 12


def test_receipt_suggests_new_thing_or_link_and_skips_small_items(conn: sqlite3.Connection) -> None:
    _reading(
        conn,
        1,
        "receipt",
        {
            "document_date": "2026-08-23",
            "products": [
                {"name": "OLED TV", "brand": "LG", "model": "OLED65C5", "price": 1799.99},
                {"name": "HDMI cable", "price": 19.99},
            ],
            "warranty": {"until": "2030-08-23"},
        },
        correspondent="Best Buy",
    )
    assert suggestions.suggest_for_document(conn, 1) == 1
    assert suggestions.suggest_for_document(conn, 1) == 0  # fingerprints prevent repeats
    [s] = suggestions.pending(conn)
    assert s.kind == "new_item" and s.headline == "Add OLED TV to your things"
    kind, item_id = suggestions.accept(conn, s.id)
    tv = items.get(conn, item_id)
    assert (
        kind,
        tv.manufacturer,
        tv.purchase_price_cents,
        tv.purchase_from,
        tv.warranty_expires,
    ) == ("item", "LG", 179999, "Best Buy", "2030-08-23")
    assert [d["role"] for d in items.documents_for(conn, item_id)] == ["receipt"]

    _reading(conn, 2, "manual", {"products": [{"name": "TV manual", "model": "oled65c5"}]})
    suggestions.suggest_for_document(conn, 2)
    [link] = suggestions.pending(conn)
    assert link.kind == "link_item" and link.payload["item_id"] == item_id
    suggestions.dismiss(conn, link.id)
    assert suggestions.pending(conn) == []


def test_vehicle_and_policy_suggestions(conn: sqlite3.Connection) -> None:
    _reading(
        conn,
        3,
        "vehicle_title",
        {"vehicle": {"vin": "1HGCM82633A004352", "year": 2019, "make": "Honda", "model": "CR-V"}},
    )
    suggestions.suggest_for_document(conn, 3)
    [car] = suggestions.pending(conn)
    assert car.kind == "new_vehicle" and car.payload["name"] == "2019 Honda CR-V"
    _kind, car_id = suggestions.accept(conn, car.id)
    assert items.get(conn, car_id).attrs["vin"] == "1HGCM82633A004352"

    _reading(
        conn,
        4,
        "insurance_card",
        {
            "identifiers": [{"kind": "policy_number", "value": "SF-123"}],
            "renewal": {"cost": 640.0, "period": "semiannual", "renews_on": "2027-01-15"},
        },
        correspondent="State Farm",
    )
    suggestions.suggest_for_document(conn, 4)
    [policy] = suggestions.pending(conn)
    _kind, plan_id = suggestions.accept(conn, policy.id)
    plan = subscriptions.get(conn, plan_id)
    assert (plan.kind, plan.provider, plan.account_hint, plan.cost_cents, plan.period) == (
        "insurance",
        "State Farm",
        "SF-123",
        64000,
        "semiannual",
    )

    _reading(conn, 5, "insurance_policy", {}, correspondent="state farm")
    suggestions.suggest_for_document(conn, 5)
    [again] = suggestions.pending(conn)
    assert again.kind == "link_subscription" and again.payload["plan_id"] == plan_id


def test_coming_up_collects_every_source(conn: sqlite3.Connection) -> None:
    today = date(2026, 10, 4)
    _reading(conn, 10, "passport", {}, expires_on="2026-11-01")
    _reading(conn, 11, "drivers_license", {}, expires_on="2029-01-01")  # outside the window
    mower = items.create(conn, items.ItemInput(name="Mower", warranty_expires="2026-10-20"))
    maintenance.add_plan(conn, mower, "Sharpen blade", interval_days=365, last_done_on="2025-09-30")
    subscriptions.create(
        conn,
        subscriptions.PlanInput(
            name="Car insurance", kind="insurance", period="semiannual", renews_on="2026-10-10"
        ),
    )
    found = reminders.upcoming(conn, within_days=60, today=today)
    assert [(r.source, r.due_on) for r in found] == [
        ("maintenance", "2026-09-30"),
        ("subscription", "2026-10-10"),
        ("warranty", "2026-10-20"),
        ("document", "2026-11-01"),
    ]
    assert found[0].tone == "bad" and found[0].when == "4 days ago"
    assert found[3].detail == "Passport expires" and found[3].link == "/d/10"

    reminders.snooze(conn, "document", 10, "2026-11-01", 30, today=today)
    reminders.mark_done(conn, "warranty", mower, "2026-10-20")
    remaining = [r.source for r in reminders.upcoming(conn, within_days=60, today=today)]
    assert remaining == ["maintenance", "subscription"]


def test_value_report_and_homebox_csv(conn: sqlite3.Connection) -> None:
    tv = items.create(
        conn,
        items.ItemInput(
            name="OLED TV", purchase_price_cents=179999, insured=True, serial_number="SN1"
        ),
    )
    items.create(conn, items.ItemInput(name="Chairs", value_cents=5000, quantity=4))
    items.link_document(conn, tv, 1, "receipt")
    report = reports.build(conn)
    assert report.total_cents == 179999 + 20000 and report.insured_cents == 179999
    assert report.missing_receipts == 1
    rows = list(csv.DictReader(io.StringIO(reports.to_csv(report))))
    tv_row = next(r for r in rows if r["HB.name"] == "OLED TV")
    assert tv_row["HB.purchase_price"] == "1799.99" and tv_row["HB.insured"] == "true"
    assert tv_row["HB.serial_number"] == "SN1" and tv_row["HB.import_ref"] == f"keeper-{tv}"


def test_plans_reminders_and_report_pages(client: TestClient) -> None:
    created = client.post(
        "/plans/new",
        data={
            "name": "Car insurance",
            "kind": "insurance",
            "provider": "State Farm",
            "cost_cents": "640",
            "period": "semiannual",
            "renews_on": "2099-01-15",
            "auto_renew": "1",
            "status": "active",
        },
        follow_redirects=False,
    )
    path = created.headers["location"].removeprefix("/docs")
    assert "State Farm" in client.get(path).text
    assert "Car insurance" in client.get("/plans").text
    assert "/plans" in client.get("/things").text  # Plans tab
    assert client.get("/reminders").status_code == 200
    report = client.get("/things/report")
    assert report.status_code == 200 and "What we own" in report.text
    spreadsheet = client.get("/things/report.csv")
    assert spreadsheet.headers["content-type"].startswith("text/csv")
    assert spreadsheet.text.startswith("HB.import_ref,")

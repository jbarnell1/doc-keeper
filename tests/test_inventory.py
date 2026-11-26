from __future__ import annotations

import json
import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from doc_keeper import money
from doc_keeper.documents import links
from doc_keeper.documents import repo as documents
from doc_keeper.inventory import items, locations, maintenance, people
from doc_keeper.paperless.taxonomy import Taxonomy
from doc_keeper.search import hybrid
from tests.fakes import FakePaperless


def test_money_parsing_and_formatting() -> None:
    assert money.parse_cents("$1,799.99") == 179999
    assert money.parse_cents(" 12 ") == 1200
    assert money.parse_cents(0.105) == 11  # half up
    assert money.parse_cents("") is None and money.parse_cents("abc") is None
    assert money.fmt(179999) == "$1,799.99" and money.fmt(None) == ""


def test_item_input_validates_and_normalizes() -> None:
    car = items.ItemInput.model_validate(
        {
            "kind": "vehicle",
            "name": " 2019 Honda CR-V ",
            "purchase_price_cents": "$24,500",
            "purchase_date": "06/15/2019",
            "insured": "on",
            "location_id": "",
            "attrs": {"vin": "1hgcm82633a0 04352", "year": "2019", "odometer": "", "junk": "x"},
        }
    )
    assert car.name == "2019 Honda CR-V" and car.purchase_price_cents == 2450000
    assert car.purchase_date == "2019-06-15" and car.insured is True and car.location_id is None
    assert car.attrs == {"vin": "1HGCM82633A004352", "year": 2019}
    with pytest.raises(ValidationError):
        items.ItemInput.model_validate({"kind": "boat", "name": "x"})
    with pytest.raises(ValidationError):
        items.ItemInput.model_validate({"name": "   "})


def test_items_crud_filter_and_match(conn: sqlite3.Connection) -> None:
    dishwasher = items.create(
        conn,
        items.ItemInput(
            name="Dishwasher",
            manufacturer="Whirlpool",
            model_number="WDT750SAKZ",
            serial_number="F12345",
            warranty_expires="2099-01-01",
        ),
    )
    items.create(conn, items.ItemInput(name="Old TV", status="sold"))
    car = items.create(
        conn, items.ItemInput(kind="vehicle", name="CR-V", attrs={"vin": "1HGCM82633A004352"})
    )
    assert [i.name for i in items.list_items(conn, kind="thing")] == ["Dishwasher"]
    assert [i.name for i in items.list_items(conn, text="whirl")] == ["Dishwasher"]
    assert items.get(conn, dishwasher).warranty_state == "active"
    assert items.find_matches(conn, serial="f12345")[0].id == dishwasher
    assert items.find_matches(conn, vin="1hgcm82633a004352")[0].id == car
    assert items.find_matches(conn, model="wdt750sakz")[0].id == dishwasher
    assert items.counts_by_kind(conn) == {"thing": 1, "vehicle": 1}


def test_people_matching_and_single_self(conn: sqlite3.Connection) -> None:
    alex = people.create(conn, "Alex Rivera", is_self=True)
    people.create(conn, "Sam Rivera", "Spouse")
    assert people.find_by_name(conn, "ALEX Q RIVERA").id == alex  # middle initial on an ID
    assert people.find_by_name(conn, "sam rivera").name == "Sam Rivera"
    assert people.find_by_name(conn, "Jane Doe") is None
    people.create(conn, "Riley Rivera", "Child", is_self=True)
    assert [p.name for p in people.all_people(conn) if p.is_self] == ["Riley Rivera"]


def test_location_paths(conn: sqlite3.Connection) -> None:
    house = locations.create(conn, "House")
    kitchen = locations.create(conn, "Kitchen", house)
    assert locations.create(conn, "kitchen", house) == kitchen  # no duplicates
    assert locations.path_of(conn, kitchen) == "House / Kitchen"
    locations.delete(conn, house)
    assert locations.path_of(conn, kitchen) == "Kitchen"


def test_maintenance_plans_and_log(conn: sqlite3.Connection) -> None:
    assert maintenance.next_due("2026-01-01", 90) == "2026-04-01"
    assert maintenance.next_due(None, 30, today=date(2026, 10, 4)) == "2026-11-03"
    car = items.create(
        conn, items.ItemInput(kind="vehicle", name="CR-V", attrs={"odometer": 40000})
    )
    plan = maintenance.add_plan(
        conn, car, "Oil change", interval_days=180, interval_miles=5000, last_done_on="2026-03-01"
    )
    assert maintenance.plans_for(conn, car)[0].next_due_on == "2026-08-28"
    assert maintenance.plans_for(conn, car)[0].every == "Every 6 months or 5,000 miles"
    maintenance.log_work(
        conn,
        car,
        performed_on="2026-10-01",
        title="Oil change",
        cost_cents=6999,
        odometer=45210,
        plan_id=plan,
    )
    updated = maintenance.plans_for(conn, car)[0]
    assert (updated.last_done_on, updated.next_due_on, updated.last_done_miles) == (
        "2026-10-01",
        "2027-03-30",
        45210,
    )
    assert items.get(conn, car).attrs["odometer"] == 45210
    with pytest.raises(ValueError):
        maintenance.add_plan(conn, car, "Rotate tires", interval_days=None)


def test_linking_tags_vault_documents_by_person(conn: sqlite3.Connection) -> None:
    vault = FakePaperless()
    taxonomy = Taxonomy(vault.client())
    doc = vault.add_document("Passport")
    sam = people.create(conn, "Sam Rivera", "Spouse")
    links.link_person(conn, vault.client(), taxonomy, doc.id, sam)
    tag = taxonomy.person_tag("Sam Rivera")
    assert tag in doc.tags and [p.name for p in people.for_document(conn, doc.id)] == ["Sam Rivera"]
    links.unlink_person(conn, vault.client(), taxonomy, doc.id, sam)
    assert tag not in doc.tags

    named = links.auto_link_people(
        conn, vault.client(), taxonomy, doc.id, ["SAM J RIVERA", "Someone Else"]
    )
    assert named == ["Sam Rivera"]


def test_linking_a_thing_queues_its_reindex(conn: sqlite3.Connection) -> None:
    thing = items.create(conn, items.ItemInput(name="Dishwasher"))
    links.link_item(conn, 7, thing, "receipt")
    assert [d["role"] for d in items.documents_for(conn, thing)] == ["receipt"]
    jobs = conn.execute("SELECT kind, payload FROM jobs").fetchall()
    assert ("index_item", {"item_id": thing}) in [(k, json.loads(p)) for k, p in jobs]
    assert links.role_for("vehicle_title") == "title" and links.role_for(None) == "other"


def test_things_are_found_by_search(conn: sqlite3.Connection) -> None:
    from doc_keeper.index import chunker, store

    thing = items.create(conn, items.ItemInput(name="Furnace", manufacturer="Carrier"))
    text = chunker.item_card_text(items.get(conn, thing), "Basement", None, ["Manual: Furnace"])
    store.replace_chunks(conn, "item", thing, [chunker.ChunkText(0, text)])
    docs, things = hybrid.search_all(conn, "carrier furnace")
    assert docs == [] and [t.name for t in things] == ["Furnace"]


def test_thing_draft_from_a_receipt(conn: sqlite3.Connection) -> None:
    from doc_keeper.documents.service import thing_draft

    documents.ensure(conn, 5, "Best Buy receipt")
    conn.execute("UPDATE documents SET correspondent = 'Best Buy' WHERE paperless_id = 5")
    documents.add_extraction(
        conn,
        5,
        pipeline_version=1,
        model="m",
        prompt_version="p",
        raw="",
        confidence=0.9,
        duration_ms=1,
        parsed={
            "document_date": "2026-08-23",
            "products": [
                {"name": "Cable", "price": 19.99},
                {
                    "name": "OLED TV",
                    "brand": "LG",
                    "model": "OLED65C5",
                    "serial": "504KRX",
                    "price": 1799.99,
                },
            ],
            "warranty": {"until": "2030-08-23", "details": "4 yr plan"},
        },
    )
    draft = thing_draft(conn, 5)
    assert draft["name"] == "OLED TV" and draft["manufacturer"] == "LG"
    assert draft["purchase_price_cents"] == "1799.99" and draft["purchase_from"] == "Best Buy"
    assert draft["warranty_expires"] == "2030-08-23"


def test_link_picker_offers_only_things_not_yet_linked(conn: sqlite3.Connection) -> None:
    machine = items.create(conn, items.ItemInput(name="Espresso Machine"))
    grinder = items.create(conn, items.ItemInput(name="Espresso Grinder"))
    links.link_item(conn, 5, machine, "receipt")
    assert [i.id for i in items.link_candidates(conn, 5)] == [grinder]
    assert [i.id for i in items.link_candidates(conn, 6, "espresso")] == [grinder, machine]
    assert items.link_candidates(conn, 5, "grinder", limit=0) == []


def test_link_pickers_render_one_row_per_result(client: TestClient) -> None:
    client.post("/things/new", data={"kind": "thing", "name": "Dishwasher", "status": "active"})
    picker = client.get("/d/5/thing-picker").text
    assert picker.count('class="pick-controls"') == 1 and "Dishwasher" in picker
    assert 'name="role"' in picker and ">Link</button>" in picker


def test_things_pages_end_to_end(client: TestClient) -> None:
    created = client.post(
        "/things/new",
        data={
            "kind": "thing",
            "name": "Dishwasher",
            "manufacturer": "Whirlpool",
            "purchase_price_cents": "$649.00",
            "warranty_expires": "2099-01-01",
            "status": "active",
        },
        follow_redirects=False,
    )
    assert created.status_code == 303
    path = created.headers["location"].removeprefix("/docs")
    page = client.get(path)
    assert "Dishwasher" in page.text and "$649.00" in page.text and "Until 2099-01-01" in page.text
    assert "Dishwasher" in client.get("/things").text

    thing_id = int(path.rsplit("/", 1)[1])
    client.post(
        f"/things/{thing_id}/plans", data={"name": "Clean filter", "every": "3", "unit": "months"}
    )
    client.post(
        f"/things/{thing_id}/log",
        data={"title": "Cleaned filter", "cost": "0", "performed_on": "2026-10-01"},
    )
    detail = client.get(path).text
    assert "Clean filter" in detail and "Every 3 months" in detail and "Cleaned filter" in detail

    bad = client.post("/things/new", data={"kind": "thing", "name": "", "status": "active"})
    assert "Not saved" in bad.text
    client.post(f"/things/{thing_id}/delete")
    assert client.get(path).status_code == 404


def test_settings_household_places_and_knobs(client: TestClient) -> None:
    client.post("/settings/people", data={"name": "Alex Rivera", "is_self": "1"})
    client.post("/settings/places", data={"name": "Garage"})
    client.post(
        "/settings/knobs",
        data={"review_confidence": "0.8", "digest_weekday": "mon", "email_enabled": "1"},
    )
    page = client.get("/settings").text
    assert "Alex Rivera" in page and "Garage" in page
    assert 'value="0.8"' in page and "<option selected>mon</option>" in page
    duplicate = client.post(
        "/settings/people", data={"name": "alex rivera"}, follow_redirects=False
    )
    assert "error=" in duplicate.headers["location"]
    capture = client.get("/capture").text
    assert "Whose is it?" in capture and "Alex Rivera" in capture

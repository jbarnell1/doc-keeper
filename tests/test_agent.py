from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import anyio
import pytest

from doc_keeper.agent import tools
from doc_keeper.agent.mcp_server import build_server
from doc_keeper.config import get_settings
from doc_keeper.db.connection import session
from doc_keeper.db.migrate import migrate
from doc_keeper.documents import repo as documents
from doc_keeper.index import chunker, store
from doc_keeper.inventory import items, maintenance, people, subscriptions


@pytest.fixture
def seeded(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A small household in the database the tools read (settings.db_path)."""

    def no_vectors() -> Any:
        def embed(_: str) -> list[float]:
            raise ConnectionError("no model in unit tests")

        return embed

    monkeypatch.setattr(tools, "_embedder", no_vectors)
    with session(get_settings().db_path) as conn:
        migrate(conn)
        alex = people.create(conn, "Alex Rivera", is_self=True)
        documents.ensure(conn, 1, "US passport")
        documents.save_enrichment(
            conn,
            1,
            doc_type="passport",
            title="US passport",
            summary="Passport for Alex.",
            issued_on="2017-03-01",
            expires_on="2027-03-01",
            amount_cents=None,
            currency=None,
            status="ready",
            review_reason=None,
            enrich_version=1,
            keeper_written={},
        )
        documents.replace_model_fields(
            conn, 1, [("passport_number", "L898902C3", "id", "mrz", 1.0)]
        )
        people.link_document(conn, 1, alex)
        store.replace_chunks(
            conn,
            "document",
            1,
            [
                chunker.ChunkText(0, "US passport Alex Rivera"),
                chunker.ChunkText(1, "Passport text SSN 123-45-6789 card 4111111111111111"),
            ],
        )
        documents.ensure(conn, 2, "Home Depot receipt")
        conn.execute(
            "UPDATE documents SET doc_type='receipt', created_date='2025-09-12' "
            "WHERE paperless_id = 2"
        )
        store.replace_chunks(
            conn,
            "document",
            2,
            [chunker.ChunkText(0, "Home Depot receipt Whirlpool dishwasher WDT750SAKZ")],
        )
        washer = items.create(
            conn, items.ItemInput(name="Dishwasher", manufacturer="Whirlpool", serial_number="F123")
        )
        store.replace_chunks(conn, "item", washer, [chunker.ChunkText(0, "Dishwasher Whirlpool")])
        maintenance.add_plan(
            conn, washer, "Clean filter", interval_days=90, last_done_on="2026-07-01"
        )
        subscriptions.create(
            conn,
            subscriptions.PlanInput(
                name="Car insurance",
                kind="insurance",
                provider="State Farm",
                cost_cents=64000,
                period="semiannual",
                renews_on="2027-01-15",
            ),
        )
    yield


def test_mask_hides_ssn_and_long_numbers() -> None:
    assert tools.mask("SSN 123-45-6789 card 4111111111111111") == "SSN ***-**-6789 card ••••1111"
    assert tools.mask("Order 12345") == "Order 12345"


def test_tools_answer_from_the_archive(seeded: None) -> None:
    found = tools.search("dishwasher")
    assert found["documents"][0]["id"] == 2 and found["things"][0]["name"] == "Dishwasher"
    doc = tools.get_document(1)
    assert doc["expires"] == "2027-03-01" and doc["facts"]["Passport number"] == "L898902C3"
    assert doc["people"] == ["Alex Rivera"] and "123-45" not in doc["text"]
    assert doc["link"].endswith("/d/1")
    assert [d["id"] for d in tools.find_documents(doc_type="passport")["documents"]] == [1]
    assert [d["id"] for d in tools.find_documents(person="alex")["documents"]] == [1]
    assert [d["id"] for d in tools.find_documents(year=2025)["documents"]] == [2]
    assert "valid_types" in tools.find_documents(doc_type="W-2")
    thing = tools.get_thing("dishwasher")
    assert thing["serial"] == "F123" and thing["upkeep"][0]["task"] == "Clean filter"
    assert tools.list_plans()["yearly_total"] == "$1,280.00"
    assert "error" in tools.get_document(999)


def test_write_tools(seeded: None) -> None:
    logged = tools.log_upkeep("Dishwasher", "Clean filter", date="2026-10-01", cost="$0")
    assert logged["ok"] and "next 'Clean filter'" in logged["message"]
    assert tools.get_thing("dishwasher")["upkeep"][0]["next_due"] == "2026-12-30"
    linked = tools.link_document_to_thing(2, "Dishwasher")
    assert linked["ok"] and "as receipt" in linked["message"]
    assert tools.get_thing("dishwasher")["documents"][0]["role"] == "receipt"
    assert "candidates" in tools.get_thing("nonexistent thing")


MANUAL = [
    "FIRST USE Fill the water tank to the MAX line and press the 1 CUP button.",
    "THE GRIND The grind size should be fine but not too fine. Dose and tamp firmly.",
    "MILK TEXTURING Lift the steam wand and insert it into the milk jug.",
    "TO PERFORM A CLEANING CYCLE 1. Insert the cleaning disc into the filter basket."
    " 2. Place a cleaning tablet on top. 3. Lock the portafilter into the group head.",
    "DESCALING After regular use, hard water builds up. Hold 1 CUP and STEAM to descale.",
]


@pytest.fixture
def espresso(seeded: None) -> int:
    with session(get_settings().db_path) as conn:
        machine = items.create(
            conn,
            items.ItemInput(
                name="Espresso Machine", manufacturer="Breville", model_number="Bambino Plus"
            ),
        )
        documents.ensure(conn, 5, "Breville Bambino Plus")
        conn.execute("UPDATE documents SET doc_type='manual' WHERE paperless_id = 5")
        store.replace_chunks(
            conn,
            "document",
            5,
            [chunker.ChunkText(0, "Breville Bambino Plus manual")]
            + [chunker.ChunkText(i, text, page=i) for i, text in enumerate(MANUAL, start=1)],
        )
        items.link_document(conn, machine, 5, "manual")
    return machine


def test_things_are_found_by_brand_model_or_part_of_the_name(espresso: int) -> None:
    for words in ("Breville Bambino Plus", "espresso maker", "bambino", str(espresso)):
        found = tools.get_thing(words)
        assert found.get("name") == "Espresso Machine", words
        assert found["documents"] == [{"id": 5, "title": "Breville Bambino Plus", "role": "manual"}]
    missing = tools.get_thing("spaceship")
    assert missing["candidates"] == [] and "search" in missing["next"]
    logged = tools.log_upkeep("Bambino Plus", "Cleaning cycle", date="2026-10-05")
    assert logged["ok"] and "Espresso Machine" in logged["message"]


def test_get_document_reads_the_part_that_answers_the_question(espresso: int) -> None:
    start = tools.get_document(5)
    assert "FIRST USE" in start["text"] and start["text_is"] == "the beginning"
    cleaning = tools.get_document(5, about="cleaning steps")
    assert "CLEANING CYCLE" in cleaning["text"] and "cleaning tablet" in cleaning["text"]
    assert "FIRST USE" not in cleaning["text"] and "cleaning steps" in cleaning["text_is"]
    nothing = tools.get_document(5, about="warranty registration")
    assert nothing["text_is"] == "the beginning"  # nothing matched: fall back to the start
    both = tools.get_document(5, about="cleaning tablet and descaling")
    assert both["text"].index("[page 4]") < both["text"].index("[page 5]")  # reading order
    assert sorted(both["pages"]) == [4, 5]  # best first


def test_mcp_server_exposes_the_tools(seeded: None) -> None:
    from mcp.client import Client

    async def main() -> tuple[list[str], dict]:
        async with Client(build_server()) as client:
            listed = (await client.list_tools()).tools
            result = await client.call_tool("coming_up", {"days": 36500})
            return [t.name for t in listed], json.loads(result.content[0].text)

    names, upcoming = anyio.run(main)
    assert set(names) == {t.__name__ for t in tools.TOOLS} and len(names) == 9
    assert {i["kind"] for i in upcoming["items"]} >= {"Passport expires", "Insurance renews"}

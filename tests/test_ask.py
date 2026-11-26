"""Ask page (ADR-048): routing, the tool loop through the gateway, changes that wait for a tap,
saved conversations per person, and the worker holding its GPU jobs while an answer is written."""

from __future__ import annotations

import json
from typing import Any

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient

from doc_keeper.agent import tools
from doc_keeper.agent.mcp_server import build_server
from doc_keeper.ask import actions, loop, repo, routing
from doc_keeper.ask import service as ask
from doc_keeper.config import get_settings
from doc_keeper.db import state
from doc_keeper.db.connection import session
from doc_keeper.documents import repo as documents
from doc_keeper.inventory import items, locations, maintenance
from tests.fakes import FakePaperless
from tests.test_agent import seeded  # noqa: F401 - the shared household fixture

MODELS = routing.Models(router="tiny", quick="quick-model", deep="deep-model")


def _scripted(
    replies: list[dict], bodies: list[dict] | None = None, route: str = "QUICK"
) -> httpx.MockTransport:
    """Fake gateway: the router call gets ``route``; each chat call gets the next scripted
    message, streamed as NDJSON. ``bodies`` collects every request (with its headers)."""
    calls = iter(replies)

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if bodies is not None:
            bodies.append({**body, "_headers": dict(request.headers)})
        if not body.get("stream"):  # the router
            return httpx.Response(200, json={"message": {"content": json.dumps({"route": route})}})
        message = next(calls)
        lines = [
            json.dumps({"message": {"role": "assistant", **message}, "done": False}),
            json.dumps({"message": {"role": "assistant", "content": ""}, "done": True}),
        ]
        return httpx.Response(200, content="\n".join(lines).encode())

    return httpx.MockTransport(handler)


def _run(messages: list[dict], transport: httpx.AsyncBaseTransport) -> list[dict]:
    async def collect() -> list[dict]:
        cfg = loop.AgentConfig("http://gateway.test", MODELS)
        return [e async for e in loop.run(messages, cfg=cfg, transport=transport)]

    return anyio.run(collect)


def _call(name: str, **args: Any) -> dict:
    return {"content": "", "tool_calls": [{"function": {"name": name, "arguments": args}}]}


def _question(text: str) -> list[dict]:
    return [{"role": "system", "content": loop.system_prompt()}, {"role": "user", "content": text}]


# --- routing -------------------------------------------------------------------------------


def _route(transport: httpx.MockTransport, question: str) -> routing.Choice:
    async def main() -> routing.Choice:
        async with httpx.AsyncClient(base_url="http://g.test", transport=transport) as http:
            return await routing.choose(http, MODELS, question)

    return anyio.run(main)


def test_router_picks_quick_or_deep_and_falls_back_to_quick() -> None:
    assert _route(_scripted([], route="QUICK"), "When does my passport expire?").model == (
        "quick-model"
    )
    deep = _route(_scripted([], route="DEEP"), "Compare my insurance plans")
    assert deep.model == "deep-model" and deep.deep
    assert _route(_scripted([], route="QUICK"), "x" * 5000).model == "deep-model"  # long

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    assert _route(httpx.MockTransport(down), "hi").model == "quick-model"


# --- the loop ------------------------------------------------------------------------------


@pytest.mark.usefixtures("seeded")
def test_answers_with_tools_through_the_gateway_as_interactive() -> None:
    bodies: list[dict] = []
    messages = _question("When does my passport expire?")
    events = _run(
        messages,
        _scripted(
            [
                _call("search", query="passport"),
                _call("get_document", document_id=1),
                {"content": "Your US passport expires on 2027-03-01."},
            ],
            bodies,
            route="DEEP",
        ),
    )
    assert events[0] == {"type": "model", "model": "deep-model", "deep": True}
    assert [e["name"] for e in events if e["type"] == "tool"] == ["search", "get_document"]
    assert "".join(e["text"] for e in events if e["type"] == "token").endswith("2027-03-01.")
    assert events[-2] == {
        "type": "sources",
        "items": [{"id": 1, "title": "US passport", "pages": []}],
    }
    assert all(b["_headers"]["x-gpu-priority"] == "interactive" for b in bodies)
    assert {b["model"] for b in bodies if b.get("stream")} == {"deep-model"}
    names = {t["function"]["name"] for t in bodies[1]["tools"]}
    assert names == {*(t.__name__ for t in tools.TOOLS), "add_thing", "set_document_expiry"}


@pytest.mark.usefixtures("seeded")
def test_a_change_is_proposed_not_made() -> None:
    messages = _question("I cleaned the dishwasher filter today")
    events = _run(
        messages,
        _scripted([_call("log_upkeep", thing="dishwasher", what="Clean filter", cost="12")]),
    )
    proposal = next(e for e in events if e["type"] == "propose")
    assert proposal["tool"] == "log_upkeep"
    assert proposal["summary"].startswith("Log 'Clean filter' on Dishwasher for ")
    assert proposal["summary"].endswith("cost $12.00")
    assert proposal["args"]["thing"].isdigit()  # resolved to the thing's id
    assert events[-1] == {"type": "done"}
    assert loop.WAITING in messages[-1]["content"]  # what the model was told
    with session(get_settings().db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM maintenance_log").fetchone()[0] == 0


@pytest.mark.usefixtures("seeded")
def test_an_unclear_change_goes_back_to_the_model() -> None:
    bodies: list[dict] = []
    events = _run(
        _question("I changed the oil in the boat"),
        _scripted(
            [
                _call("log_upkeep", thing="boat", what="Oil change"),
                {"content": "I could not find a boat in your things."},
            ],
            bodies,
        ),
    )
    assert not any(e["type"] == "propose" for e in events)
    tool_result = json.loads(bodies[-1]["messages"][-1]["content"])
    assert "no single thing matches" in tool_result["error"]


def test_an_unreachable_gateway_is_explained() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    events = _run(_question("hi"), httpx.MockTransport(down))
    assert events[-1] == {
        "type": "error",
        "message": "The 4070 on the GPU desktop is not answering. Is the GPU desktop on?",
    }


@pytest.mark.usefixtures("seeded")
def test_the_step_cap_still_ends_with_an_answer() -> None:
    replies = [_call("coming_up")] * loop.MAX_STEPS + [{"content": "Here is what I found."}]
    events = _run(_question("loop forever"), _scripted(replies))
    assert sum(e["type"] == "tool" for e in events) == loop.MAX_STEPS
    assert "".join(e.get("text", "") for e in events) == "Here is what I found."


@pytest.mark.usefixtures("seeded")
def test_open_webui_does_not_get_the_ask_only_tools() -> None:
    from mcp.client import Client

    async def names() -> set[str]:
        async with Client(build_server()) as client:
            return {t.name for t in (await client.list_tools()).tools}

    assert anyio.run(names).isdisjoint({"add_thing", "set_document_expiry"})


# --- changes -------------------------------------------------------------------------------


@pytest.mark.usefixtures("seeded")
def test_add_thing_is_described_then_made() -> None:
    with session(get_settings().db_path) as conn:
        locations.create(conn, "Kitchen")
    summary, exact = actions.describe(
        "add_thing",
        {"name": "Stand mixer", "brand": "KitchenAid", "price": "$449", "place": "kitchen"},
    )
    assert (
        summary == "Add Stand mixer to Things (thing; KitchenAid; bought for $449.00; in Kitchen)"
    )
    lamp, lamp_args = actions.describe("add_thing", {"name": "Lamp", "place": "Attic"})
    assert lamp == "Add Lamp to Things (thing; in Attic, a new place)"
    assert actions.run("add_thing", lamp_args)[0]
    assert tools.get_thing("Lamp")["place"] == "Attic"
    worked, line = actions.run("add_thing", exact)
    assert worked and line == "Added Stand mixer to Things"
    thing = tools.get_thing("Stand mixer")
    assert thing["paid"] == "$449.00" and thing["place"] == "Kitchen"


@pytest.mark.usefixtures("seeded")
def test_set_expiry_writes_the_vault_first(monkeypatch: pytest.MonkeyPatch) -> None:
    from doc_keeper.paperless.taxonomy import Taxonomy

    vault = FakePaperless()
    doc = vault.add_document("US passport")  # the seeded passport is document 1 in Keeper
    assert doc.id == 1
    monkeypatch.setattr(actions, "_vault", lambda: (vault.client(), Taxonomy(vault.client())))
    summary, exact = actions.describe(
        "set_document_expiry", {"document_id": doc.id, "expires": "Mar 1, 2032"}
    )
    assert summary == "Set 'US passport' to expire on 2032-03-01 (now 2027-03-01)"
    worked, line = actions.run("set_document_expiry", exact)
    assert worked and line == "'US passport' now expires on 2032-03-01"
    with session(get_settings().db_path) as conn:
        row = documents.get(conn, doc.id)
        assert row is not None and row.expires_on == "2032-03-01"
        assert "expires_on" in row.owner_fields  # the reading pipeline keeps it
    assert "error" in actions.describe(
        "set_document_expiry", {"document_id": 999, "expires": "2027"}
    )


@pytest.mark.usefixtures("seeded")
def test_link_is_described_with_its_role() -> None:
    summary, exact = actions.describe(
        "link_document_to_thing", {"document_id": 2, "thing": "Dishwasher"}
    )
    assert summary == "Link 'Home Depot receipt' to Dishwasher as its receipt"
    assert actions.run("link_document_to_thing", exact)[0]


# --- the page ------------------------------------------------------------------------------


def _events(text: str) -> list[dict]:
    return [json.loads(chunk[6:]) for chunk in text.split("\n\n") if chunk]


def _fake_run(*events: dict):
    async def run(messages: list, **_: Any):
        for event in events:
            if event["type"] == "token":
                messages.append({"role": "assistant", "content": event["text"]})
            if event["type"] == "propose":
                messages.append(
                    {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": event["tool"], "arguments": event["args"]}}
                        ],
                    }
                )
                messages.append(
                    {"role": "tool", "tool_name": event["tool"], "content": loop.WAITING}
                )
            yield event

    return run


def test_a_conversation_is_saved_and_only_its_person_sees_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        loop,
        "run",
        _fake_run(
            {"type": "model", "model": "quick-model", "deep": False},
            {"type": "tool", "name": "search", "args": {"query": "tv"}},
            {"type": "token", "text": "The TV receipt is from Best Buy."},
            {"type": "sources", "items": [{"id": 2, "title": "Best Buy receipt"}]},
            {"type": "done"},
        ),
    )
    alex = {"Tailscale-User-Login": "alex@example.com"}
    response = client.post("/ask/messages", json={"q": "Where is my TV receipt?"}, headers=alex)
    events = _events(response.text)
    assert [e["type"] for e in events] == [
        "conversation",
        "model",
        "tool",
        "token",
        "sources",
        "done",
    ]
    assert events[2]["label"] == "Searched 'tv'"
    cid = events[0]["id"]

    listing = client.get("/ask", headers=alex).text
    assert "Where is my TV receipt?" in listing and f"/docs/ask/c/{cid}" in listing
    page = client.get(f"/ask/c/{cid}", headers=alex).text
    assert "The TV receipt is from Best Buy." in page and "Best Buy receipt" in page
    assert "quick-model" in page and 'href="/docs/d/2"' in page

    other = {"Tailscale-User-Login": "guest@example.com"}
    assert client.get(f"/ask/c/{cid}", headers=other).status_code == 404
    assert "Where is my TV receipt?" not in client.get("/ask", headers=other).text
    assert (
        client.post(
            "/ask/messages", json={"q": "x", "conversation_id": cid}, headers=other
        ).status_code
        == 404
    )

    with session(get_settings().db_path) as conn:
        assert not ask.answering(conn)  # released when the answer ended
        roles = [m.role for m in repo.messages(conn, cid)]
    assert roles == ["user", "assistant"]
    assert client.post("/ask/messages", json={"q": " "}).status_code == 422

    client.post(f"/ask/c/{cid}/delete", headers=alex, follow_redirects=False)
    assert client.get(f"/ask/c/{cid}", headers=alex).status_code == 404


def test_confirm_runs_the_change_and_cancel_does_not(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    with session(get_settings().db_path) as conn:
        washer = items.create(conn, items.ItemInput(name="Dishwasher"))
    proposal = {
        "type": "propose",
        "tool": "log_upkeep",
        "args": {
            "thing": str(washer),
            "what": "Clean filter",
            "date": "2026-11-01",
            "cost": "",
            "odometer": 0,
        },
        "summary": "Log 'Clean filter' on Dishwasher for 2026-11-01",
    }
    monkeypatch.setattr(loop, "run", _fake_run(proposal, {"type": "done"}))
    events = _events(client.post("/ask/messages", json={"q": "I cleaned the filter"}).text)
    confirm = next(e for e in events if e["type"] == "confirm")
    assert confirm["summary"] == proposal["summary"]
    cid = events[0]["id"]
    assert 'data-decide="confirm"' in client.get(f"/ask/c/{cid}").text  # still waiting

    done = client.post(f"/ask/actions/{confirm['id']}", json={"decision": "confirm"}).json()
    assert done["status"] == "done" and done["text"].startswith("Logged 'Clean filter'")
    again = client.post(f"/ask/actions/{confirm['id']}", json={"decision": "confirm"}).json()
    assert again["status"] == "done"  # a second tap changes nothing
    with session(get_settings().db_path) as conn:
        assert len(maintenance.log_for(conn, washer)) == 1
    page = client.get(f"/ask/c/{cid}").text
    assert "Logged &#39;Clean filter&#39;" in page and 'data-status="done"' in page

    events = _events(client.post("/ask/messages", json={"q": "Again", "conversation_id": cid}).text)
    second = next(e for e in events if e["type"] == "confirm")
    cancelled = client.post(f"/ask/actions/{second['id']}", json={"decision": "cancel"}).json()
    assert cancelled == {"status": "cancelled", "text": "Cancelled. Nothing was changed."}
    with session(get_settings().db_path) as conn:
        assert len(maintenance.log_for(conn, washer)) == 1
        # the model's next turn sees the proposals, not code's Done lines
        sent = ask.model_messages(conn, cid)
    assert all("Logged" not in m["content"] for m in sent)
    other = {"Tailscale-User-Login": "guest@example.com"}
    assert (
        client.post(
            f"/ask/actions/{confirm['id']}", json={"decision": "cancel"}, headers=other
        ).status_code
        == 404
    )


def test_old_conversations_are_deleted_after_90_days(conn) -> None:
    old = repo.create(conn, "owner", "Old")
    new = repo.create(conn, "owner", "New")
    conn.execute(
        "UPDATE ask_conversations SET updated_at = '2026-01-01T00:00:00.000Z' WHERE id = ?", (old,)
    )
    repo.add_message(conn, old, "user", "hi")  # cascade target
    conn.execute(
        "UPDATE ask_conversations SET updated_at = '2026-01-01T00:00:00.000Z' WHERE id = ?", (old,)
    )
    assert repo.purge_old(conn) == 1
    assert [c.id for c in repo.list_for(conn, "owner")] == [new]
    assert conn.execute("SELECT COUNT(*) FROM ask_messages").fetchone()[0] == 0


def test_the_worker_holds_gpu_jobs_while_an_answer_is_written(conn) -> None:
    assert not ask.answering(conn)
    ask.hold_gpu(conn)
    assert ask.answering(conn)
    ask.release_gpu(conn)
    assert not ask.answering(conn)
    state.put(conn, state.ASK_BUSY_UNTIL, "2020-01-01T00:00:00.000Z")  # a crashed answer
    assert not ask.answering(conn)


def test_titles_and_people() -> None:
    assert ask.title_for("When does my passport expire? Also the license.") == (
        "When does my passport expire?"
    )
    long = ask.title_for("word " * 40)
    assert len(long) <= ask.TITLE_CHARS + 3 and long.endswith("...")
    assert ask.person({"tailscale-user-login": "Alex@Example.com"}) == "alex@example.com"
    assert ask.person({}) == ask.OWNER
    assert ask.person({"tailscale-user-login": "<script>"}) == ask.OWNER


def test_every_page_has_the_ask_button_but_ask_itself(client: TestClient) -> None:
    assert 'href="/docs/ask" aria-label="Ask Keeper"' in client.get("/").text
    page = client.get("/ask").text
    assert 'aria-label="Ask Keeper"' not in page and "/docs/static/js/ask.js" in page

"""Ask page services (ADR-048): who is asking, conversation history for the model, saving a turn,
the view the page shows, and holding Keeper's own GPU jobs while an answer is written."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from doc_keeper.ask import loop, repo
from doc_keeper.clock import iso_in, iso_now
from doc_keeper.db import state

OWNER = "owner"  # requests without a Tailscale login (local tests, the box itself)
MAX_MESSAGES = 40  # what the model sees of a long conversation, cut at whole turns
TITLE_CHARS = 60
HOLD_S = 600  # a crashed answer frees the worker's GPU jobs after this long
_LOGIN = re.compile(r"^[\w.+@-]{1,120}$")

TOOL_WORDS = {
    "search": "Searched",
    "get_document": "Read",
    "find_documents": "Listed documents",
    "coming_up": "Checked dates",
    "get_thing": "Looked up",
    "list_things": "Listed things",
    "list_plans": "Checked plans",
}


def person(headers: Any) -> str:
    """The Tailscale login that serve adds to every request from a personal device."""
    login = str(headers.get("tailscale-user-login") or "").strip().lower()
    return login if _LOGIN.match(login) else OWNER


def title_for(question: str) -> str:
    """The first sentence when it fits, else the first words that fit."""
    text = " ".join(question.split())
    first = re.split(r"(?<=[.?!])\s", text, maxsplit=1)[0]
    if len(first) <= TITLE_CHARS:
        return first
    cut = text[:TITLE_CHARS].rsplit(" ", 1)[0]
    return (cut or text[:TITLE_CHARS]) + "..."


def model_messages(conn: sqlite3.Connection, conversation_id: int) -> list[dict[str, Any]]:
    """The conversation as the model sees it: a fresh system prompt, then the latest whole turns
    (never an assistant tool call without its results)."""
    rows = repo.messages(conn, conversation_id)
    out: list[dict[str, Any]] = []
    for m in rows:
        if m.meta.get("action_result"):
            continue  # code's own "Done" lines are for the person; the model saw the proposal
        message: dict[str, Any] = {"role": m.role, "content": m.content}
        if m.tool_calls:
            message["tool_calls"] = m.tool_calls
        if m.tool_name:
            message["tool_name"] = m.tool_name
        out.append(message)
    while len(out) > MAX_MESSAGES:
        starts = [i for i, m in enumerate(out) if m["role"] == "user"]
        if len(starts) < 2:
            break
        del out[starts[0] : starts[1]]
    return [{"role": "system", "content": loop.system_prompt()}, *out]


def save_turn(
    conn: sqlite3.Connection,
    conversation_id: int,
    new: list[dict[str, Any]],
    *,
    model: str,
    sources: list[dict[str, Any]],
    action_id: int | None,
) -> None:
    """Store the messages a turn added (the question was stored when it was asked)."""
    last_assistant = max((i for i, m in enumerate(new) if m["role"] == "assistant"), default=-1)
    for i, m in enumerate(new):
        meta: dict[str, Any] = {}
        if i == last_assistant:
            meta = {"model": model, "sources": sources}
        if m["role"] == "tool" and action_id and m["content"].find(loop.WAITING) >= 0:
            meta = {"action_id": action_id}
        repo.add_message(
            conn,
            conversation_id,
            m["role"],
            m.get("content") or "",
            tool_calls=m.get("tool_calls"),
            tool_name=m.get("tool_name"),
            meta=meta,
        )


@dataclass
class Turn:
    question: str
    answer: str = ""
    tools: list[str] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    model: str = ""
    actions: list[repo.Action] = field(default_factory=list)
    results: list[str] = field(default_factory=list)


def tool_label(name: str, args: dict[str, Any]) -> str:
    word = TOOL_WORDS.get(name, name.replace("_", " ").capitalize())
    detail = args.get("query") or args.get("thing") or args.get("about") or args.get("text")
    return f"{word} '{detail}'" if detail else word


def turns(conn: sqlite3.Connection, conversation_id: int) -> list[Turn]:
    """The conversation as the page shows it: each question with its answer, the lookups made,
    the documents used, and any change waiting for (or given) a tap."""
    actions = {a.id: a for a in repo.actions_for(conn, conversation_id)}
    out: list[Turn] = []
    for m in repo.messages(conn, conversation_id):
        if m.role == "user":
            out.append(Turn(m.content))
            continue
        if not out:
            continue
        turn = out[-1]
        if m.role == "assistant":
            if m.meta.get("action_result"):
                turn.results.append(m.content)
                continue
            if m.content.strip():
                turn.answer = (turn.answer + "\n\n" + m.content).strip()
            for call in m.tool_calls:
                fn = call.get("function") or {}
                args = fn.get("arguments") or {}
                if isinstance(args, str):
                    args = json.loads(args or "{}")
                if fn.get("name") in TOOL_WORDS:
                    turn.tools.append(tool_label(fn["name"], args))
            if m.meta.get("model"):
                turn.model = m.meta["model"]
                turn.sources = m.meta.get("sources") or []
        elif m.role == "tool" and m.meta.get("action_id") in actions:
            turn.actions.append(actions[m.meta["action_id"]])
    return out


def hold_gpu(conn: sqlite3.Connection) -> None:
    state.put(conn, state.ASK_BUSY_UNTIL, iso_in(HOLD_S))


def release_gpu(conn: sqlite3.Connection) -> None:
    state.put(conn, state.ASK_BUSY_UNTIL, "")


def answering(conn: sqlite3.Connection) -> bool:
    """True while an Ask answer is being written (the worker holds its GPU jobs)."""
    until = state.get(conn, state.ASK_BUSY_UNTIL) or ""
    return bool(until) and until > iso_now()

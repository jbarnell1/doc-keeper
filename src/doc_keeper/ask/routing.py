"""Which model answers a question: Auto routing as in Open WebUI's Auto pipe (ADR-048).

A model held to a JSON schema (Qwen thinks out loud even with thinking off) sorts the question
into QUICK (everyday lookups) or DEEP (multi-step reasoning, planning, comparing, long text).
Long questions skip the vote. If the router fails, the quick model answers.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)

ROUTER_PROMPT = """You route questions about a household's documents and possessions to one of \
two assistants.
QUICK: finding a document or thing, a date, a number, an amount, a short how-to, a simple list.
DEEP: multi-step reasoning, planning, comparing options, adding up or analysing many records, \
long or tricky questions.
Answer with JSON: {"route": "QUICK"} or {"route": "DEEP"}."""
ROUTE_SCHEMA = {
    "type": "object",
    "properties": {"route": {"type": "string", "enum": ["QUICK", "DEEP"]}},
    "required": ["route"],
}
LONG_QUESTION_CHARS = 4000


@dataclass(frozen=True)
class Models:
    router: str
    quick: str
    deep: str


@dataclass(frozen=True)
class Choice:
    model: str
    deep: bool
    why: str


async def choose(http: httpx.AsyncClient, models: Models, question: str) -> Choice:
    if len(question) > LONG_QUESTION_CHARS:
        return Choice(models.deep, True, "long question")
    body = {
        "model": models.router,
        "messages": [
            {"role": "system", "content": ROUTER_PROMPT},
            {"role": "user", "content": question[:3000]},
        ],
        "stream": False,
        "think": False,
        "keep_alive": "2m",
        "format": ROUTE_SCHEMA,
        "options": {"num_predict": 16, "temperature": 0},
    }
    try:
        response = await http.post("/api/chat", json=body, timeout=30)
        response.raise_for_status()
        answer = json.loads((response.json().get("message") or {}).get("content") or "{}")
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        log.info("router unavailable, using the quick model: %s", exc)
        return Choice(models.quick, False, "router unavailable")
    if isinstance(answer, dict) and answer.get("route") == "DEEP":
        return Choice(models.deep, True, "needs more thought")
    return Choice(models.quick, False, "everyday question")

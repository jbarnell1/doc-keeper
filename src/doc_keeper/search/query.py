"""Turn what the owner typed into safe FTS5 expressions.

FTS5 treats punctuation and words like AND/NEAR as syntax, so raw input can throw errors or change
meaning. Every term is quoted. Natural-language questions ("when does my car warranty expire")
are reduced to content words and OR-ed so BM25 ranks by how many match. Tokens that contain digits
(serials, model numbers, policy numbers) also go to the trigram index, which matches inside words
and survives OCR noise around them.
"""

from __future__ import annotations

import re

_TOKEN = re.compile(r"[0-9A-Za-z][0-9A-Za-z'._/-]*")
STOPWORDS = frozenset(
    (
        "a",
        "about",
        "all",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "been",
        "by",
        "can",
        "did",
        "do",
        "does",
        "doc",
        "docs",
        "document",
        "documents",
        "expire",
        "expires",
        "find",
        "for",
        "from",
        "get",
        "got",
        "have",
        "how",
        "i",
        "i'm",
        "in",
        "into",
        "is",
        "it",
        "its",
        "me",
        "my",
        "of",
        "on",
        "or",
        "our",
        "show",
        "that",
        "the",
        "their",
        "them",
        "there",
        "these",
        "this",
        "to",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "whose",
        "why",
        "will",
        "with",
        "you",
        "your",
    )
)


def terms(query: str) -> list[str]:
    seen: list[str] = []
    for raw in _TOKEN.findall(query):
        token = raw.strip("'._/-").lower()
        if len(token) < 2 or token in STOPWORDS or token in seen:
            continue
        seen.append(token)
    return seen[:12]


def _quote(term: str) -> str:
    return '"' + term.replace('"', '""') + '"'


def fts_expression(query: str) -> str | None:
    found = terms(query)
    return " OR ".join(_quote(t) + "*" for t in found) if found else None


def trigram_expression(query: str) -> str | None:
    ids = [t for t in terms(query) if len(t) >= 3 and any(c.isdigit() for c in t)]
    return " OR ".join(_quote(t) for t in ids) if ids else None

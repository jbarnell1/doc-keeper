"""Hybrid search: stemmed text + trigram + vectors, fused with Reciprocal Rank Fusion (ADR-015).

Each retriever returns its top chunks; RRF adds 1 / (60 + rank) per list a chunk appears in, so a
chunk found by several retrievers rises. Chunks are then grouped by document (best two chunks
count) and filtered. Vector search is optional: if the model server is down, text search still
answers. Pattern after Alex Garcia's sqlite-vec hybrid search write-up and qmd (THIRD_PARTY.md).
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import timedelta

from doc_keeper import vocab
from doc_keeper.clock import local_today
from doc_keeper.index.store import pack
from doc_keeper.search import query as q

log = logging.getLogger(__name__)

RRF_K = 60
CANDIDATES = 80
# Cosine distance above which a vector neighbor is unrelated. Measured 2026-10-04 with
# qwen3-embedding:0.6b: related query/passage pairs 0.38-0.56, unrelated 0.59 and up.
MAX_VECTOR_DISTANCE = 0.58
QUERY_INSTRUCTION = (
    "Instruct: Given a search about a household's personal documents (receipts, "
    "IDs, warranties, manuals, insurance, taxes), retrieve matching passages\nQuery: "
)

Embedder = Callable[[str], list[float]]


@dataclass(frozen=True)
class Filters:
    group: str | None = None
    doc_type: str | None = None
    expiring_days: int | None = None
    year: int | None = None
    person_id: int | None = None

    def types(self) -> list[str] | None:
        if self.doc_type:
            return [self.doc_type]
        if self.group:
            return [t.slug for t in vocab.DOC_TYPES if t.group == self.group]
        return None


@dataclass(frozen=True)
class Hit:
    paperless_id: int
    title: str
    doc_type: str | None
    correspondent: str | None
    created_date: str | None
    expires_on: str | None
    score: float
    snippet: list[tuple[str, bool]]  # (text, is_match) segments, rendered safely by the template
    matched_by: frozenset[str]


def _ranked(conn: sqlite3.Connection, sql: str, params: tuple) -> list[int]:
    try:
        return [r[0] for r in conn.execute(sql, params)]
    except sqlite3.OperationalError as exc:  # malformed expression: degrade, never crash
        log.warning("search retriever failed: %s", exc)
        return []


def _query_vector(text: str, embed: Embedder | None) -> bytes | None:
    if embed is None:
        return None
    try:
        return pack(embed(QUERY_INSTRUCTION + text))
    except Exception as exc:  # model down or slow: text search still answers
        log.warning("query embedding unavailable: %s", exc)
        return None


def _vector_ranked(conn: sqlite3.Connection, text: str, embed: Embedder | None) -> list[int]:
    vector = _query_vector(text, embed)
    if vector is None:
        return []
    rows = conn.execute(
        "SELECT chunk_id, distance FROM chunks_vec WHERE embedding MATCH ? AND k = ?"
        " ORDER BY distance",
        (vector, CANDIDATES),
    ).fetchall()
    return [r[0] for r in rows if r[1] <= MAX_VECTOR_DISTANCE]


def snippet(text: str, words: list[str], width: int = 220) -> list[tuple[str, bool]]:
    lowered = text.lower()
    first = min((p for w in words if (p := lowered.find(w)) >= 0), default=0)
    start = max(first - width // 3, 0)
    window = (
        (" ..." if start else "")
        + text[start : start + width].strip()
        + ("..." if start + width < len(text) else "")
    )
    if not words:
        return [(window, False)]
    pattern = re.compile(
        "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)), re.IGNORECASE
    )
    parts, last = [], 0
    for match in pattern.finditer(window):
        if match.start() > last:
            parts.append((window[last : match.start()], False))
        parts.append((match.group(0), True))
        last = match.end()
    parts.append((window[last:], False))
    return [p for p in parts if p[0]]


def _retrieve(
    conn: sqlite3.Connection, text: str, embed: Embedder | None
) -> tuple[dict[int, float], dict[int, set[str]]]:
    """Run every retriever and fuse their chunk rankings with RRF."""
    lists: dict[str, list[int]] = {}
    if expr := q.fts_expression(text):
        lists["words"] = _ranked(
            conn,
            "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY rank LIMIT ?",
            (expr, CANDIDATES),
        )
    if expr := q.trigram_expression(text):
        lists["numbers"] = _ranked(
            conn,
            "SELECT rowid FROM chunks_tri WHERE chunks_tri MATCH ? ORDER BY rank LIMIT ?",
            (expr, CANDIDATES),
        )
    lists["meaning"] = _vector_ranked(conn, text, embed)
    score: dict[int, float] = defaultdict(float)
    via: dict[int, set[str]] = defaultdict(set)
    for name, ids in lists.items():
        for rank, chunk_id in enumerate(ids, start=1):
            score[chunk_id] += 1.0 / (RRF_K + rank)
            via[chunk_id].add(name)
    return score, via


def _per_owner(
    conn: sqlite3.Connection, owner_kind: str, score: dict[int, float]
) -> dict[int, list[tuple[float, int, str]]]:
    if not score:
        return {}
    marks = ",".join("?" * len(score))
    rows = conn.execute(
        f"SELECT id, owner_id, text FROM chunks WHERE owner_kind = ? AND id IN ({marks})",  # noqa: S608
        (owner_kind, *score),
    ).fetchall()
    grouped: dict[int, list[tuple[float, int, str]]] = defaultdict(list)
    for chunk_id, owner_id, chunk_text in rows:
        grouped[owner_id].append((score[chunk_id], chunk_id, chunk_text))
    return {owner: sorted(chunks, reverse=True) for owner, chunks in grouped.items()}


def search(
    conn: sqlite3.Connection,
    text: str,
    *,
    embed: Embedder | None = None,
    filters: Filters | None = None,
    limit: int = 20,
) -> list[Hit]:
    hits, _ = search_all(conn, text, embed=embed, filters=filters, limit=limit)
    return hits


@dataclass(frozen=True)
class ItemHit:
    item_id: int
    name: str
    kind: str
    subtitle: str
    score: float
    matched_by: frozenset[str]


def search_all(
    conn: sqlite3.Connection,
    text: str,
    *,
    embed: Embedder | None = None,
    filters: Filters | None = None,
    limit: int = 20,
) -> tuple[list[Hit], list[ItemHit]]:
    """Documents and things matching ``text`` (one retrieval pass for both)."""
    filters = filters or Filters()
    score, via = _retrieve(conn, text, embed)
    words = q.terms(text)

    per_doc = _per_owner(conn, "document", score)
    hits = []
    for doc in _eligible(conn, list(per_doc), filters):
        chunks = per_doc[doc["paperless_id"]]
        hits.append(
            Hit(
                doc["paperless_id"],
                doc["title"],
                doc["doc_type"],
                doc["correspondent"],
                doc["created_date"],
                doc["expires_on"],
                sum(c[0] for c in chunks[:2]),
                snippet(chunks[0][2], words),
                frozenset().union(*(via[c[1]] for c in chunks)),
            )
        )
    hits.sort(key=lambda h: h.score, reverse=True)

    items = []
    per_item = _per_owner(conn, "item", score)
    if per_item and not filters.types() and filters.expiring_days is None:
        marks = ",".join("?" * len(per_item))
        rows = conn.execute(
            "SELECT id, name, kind, manufacturer, model_number FROM items"  # noqa: S608
            f" WHERE id IN ({marks}) AND status = 'active'",
            tuple(per_item),
        ).fetchall()
        for row in rows:
            chunks = per_item[row["id"]]
            subtitle = " ".join(v for v in (row["manufacturer"], row["model_number"]) if v)
            items.append(
                ItemHit(
                    row["id"],
                    row["name"],
                    row["kind"],
                    subtitle,
                    sum(c[0] for c in chunks[:2]),
                    frozenset().union(*(via[c[1]] for c in chunks)),
                )
            )
        items.sort(key=lambda i: i.score, reverse=True)
    return hits[:limit], items[:5]


def _filter_sql(filters: Filters) -> tuple[str, list[object]]:
    clauses, params = ["status != 'deleted'"], []
    if types := filters.types():
        clauses.append(f"doc_type IN ({','.join('?' * len(types))})")
        params.extend(types)
    if filters.expiring_days is not None:
        today = local_today()
        clauses.append("expires_on BETWEEN ? AND ?")
        params += [today.isoformat(), (today + timedelta(days=filters.expiring_days)).isoformat()]
    if filters.year:
        clauses.append("substr(COALESCE(created_date, added_at), 1, 4) = ?")
        params.append(str(filters.year))
    if filters.person_id:
        clauses.append(
            "paperless_id IN (SELECT paperless_id FROM document_people WHERE person_id = ?)"
        )
        params.append(filters.person_id)
    return " AND ".join(clauses), params


def _eligible(conn: sqlite3.Connection, ids: list[int], filters: Filters) -> list[sqlite3.Row]:
    if not ids:
        return []
    where, params = _filter_sql(filters)
    marks = ",".join("?" * len(ids))
    # where/marks hold only fixed SQL and "?" placeholders; values are bound.
    return conn.execute(
        "SELECT paperless_id, title, doc_type, correspondent, created_date, expires_on"  # noqa: S608
        f" FROM documents WHERE paperless_id IN ({marks}) AND {where}",
        (*ids, *params),
    ).fetchall()


_ORDERS = {
    "date": "COALESCE(created_date, substr(added_at, 1, 10)) DESC, paperless_id DESC",
    "expiry": "expires_on ASC",
    "amount": "amount_cents IS NULL, amount_cents DESC",
}


def browse(
    conn: sqlite3.Connection,
    filters: Filters,
    *,
    limit: int = 30,
    offset: int = 0,
    order: str | None = None,
) -> list[sqlite3.Row]:
    """Documents without a search term: newest first, soonest expiry first when filtering by
    expiry, or largest amount first (``order="amount"``)."""
    where, params = _filter_sql(filters)
    order_sql = _ORDERS[order or ("expiry" if filters.expiring_days is not None else "date")]
    return conn.execute(
        "SELECT paperless_id, title, doc_type, correspondent, created_date, expires_on,"  # noqa: S608
        f" status, amount_cents FROM documents WHERE {where} ORDER BY {order_sql}"
        " LIMIT ? OFFSET ?",
        (*params, limit, offset),
    ).fetchall()


def pick_list(
    conn: sqlite3.Connection,
    text: str,
    *,
    exclude: Collection[int] = (),
    filters: Filters | None = None,
    limit: int = 8,
) -> list[dict[str, object]]:
    """Documents to offer in a "link a document" picker: matches for ``text``, else the newest
    (narrowed by ``filters``), leaving out ``exclude`` (the ones already linked)."""
    want = limit + len(exclude)
    if text.strip():
        rows: list[dict[str, object]] = [
            {"paperless_id": h.paperless_id, "title": h.title, "doc_type": h.doc_type}
            for h in search(conn, text, limit=want)
        ]
    else:
        rows = [dict(r) for r in browse(conn, filters or Filters(), limit=want)]
    return [r for r in rows if r["paperless_id"] not in exclude][:limit]


def passages(
    conn: sqlite3.Connection,
    paperless_id: int,
    text: str,
    *,
    embed: Embedder | None = None,
    limit: int = 4,
) -> list[tuple[int, int | None, str]]:
    """The parts of one document that best match ``text``, best first, as (seq, page, text)
    (page of the original when known, ADR-038): for finding the cleaning steps in a long manual
    or the deductible in a policy. Words and meaning are fused like :func:`search`; an empty list
    means neither found anything. Sort by seq to read them in order."""
    rows = conn.execute(
        "SELECT id, seq, text, page FROM chunks WHERE owner_kind = 'document' AND owner_id = ?"
        " AND seq > 0",
        (paperless_id,),
    ).fetchall()
    if not rows:
        return []
    ids = [r[0] for r in rows]
    marks = ",".join("?" * len(ids))
    lists: list[list[int]] = []
    if expr := q.fts_expression(text):
        lists.append(
            _ranked(
                conn,
                "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ?"  # noqa: S608
                f" AND rowid IN ({marks}) ORDER BY rank",
                (expr, *ids),
            )
        )
    if (vector := _query_vector(text, embed)) is not None:
        lists.append(
            _ranked(
                conn,
                "SELECT chunk_id FROM chunks_vec WHERE chunk_id IN"  # noqa: S608
                f" ({marks}) ORDER BY vec_distance_cosine(embedding, ?)",
                (*ids, vector),
            )
        )
    score: dict[int, float] = defaultdict(float)
    for ranked in lists:
        for rank, chunk_id in enumerate(ranked, start=1):
            score[chunk_id] += 1.0 / (RRF_K + rank)
    by_id = {r[0]: r for r in rows}
    best = sorted(score, key=lambda c: score[c], reverse=True)[:limit]
    return [(by_id[c][1], by_id[c][3], by_id[c][2]) for c in best]

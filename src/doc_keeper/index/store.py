"""SQL for the search index (chunks + sqlite-vec). FTS tables follow via triggers (0001)."""

from __future__ import annotations

import math
import sqlite3
import struct
from collections.abc import Sequence

from doc_keeper.db.connection import transaction
from doc_keeper.index.chunker import ChunkText


def pack(vector: Sequence[float]) -> bytes:
    """float32 blob for sqlite-vec, L2-normalized. Rejects NaN/inf (sqlite-vec issue #324)."""
    if not all(math.isfinite(v) for v in vector):
        raise ValueError("embedding contains NaN or infinity")
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return struct.pack(f"{len(vector)}f", *(v / norm for v in vector))


def replace_chunks(
    conn: sqlite3.Connection, owner_kind: str, owner_id: int, chunks: Sequence[ChunkText]
) -> list[tuple[int, str]]:
    """Swap an owner's chunks for new ones. Returns (chunk_id, text) for embedding."""
    with transaction(conn):
        conn.execute(
            "DELETE FROM chunks WHERE owner_kind = ? AND owner_id = ?", (owner_kind, owner_id)
        )
        ids = []
        for chunk in chunks:
            cur = conn.execute(
                "INSERT INTO chunks (owner_kind, owner_id, seq, text, page) VALUES (?, ?, ?, ?, ?)",
                (owner_kind, owner_id, chunk.seq, chunk.text, chunk.page),
            )
            ids.append((int(cur.lastrowid or 0), chunk.text))
    return ids


def store_vectors(
    conn: sqlite3.Connection, model: str, vectors: Sequence[tuple[int, Sequence[float]]]
) -> None:
    with transaction(conn):
        for chunk_id, vector in vectors:
            conn.execute("DELETE FROM chunks_vec WHERE chunk_id = ?", (chunk_id,))
            conn.execute(
                "INSERT INTO chunks_vec (chunk_id, embedding) VALUES (?, ?)",
                (chunk_id, pack(vector)),
            )
            conn.execute("UPDATE chunks SET embed_model = ? WHERE id = ?", (model, chunk_id))


def remove_owner(conn: sqlite3.Connection, owner_kind: str, owner_id: int) -> None:
    conn.execute("DELETE FROM chunks WHERE owner_kind = ? AND owner_id = ?", (owner_kind, owner_id))


def unembedded(conn: sqlite3.Connection, limit: int = 200) -> list[tuple[int, str]]:
    rows = conn.execute(
        "SELECT id, text FROM chunks WHERE embed_model IS NULL ORDER BY id LIMIT ?", (limit,)
    ).fetchall()
    return [(r[0], r[1]) for r in rows]

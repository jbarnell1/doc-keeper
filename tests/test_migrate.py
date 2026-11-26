from __future__ import annotations

import sqlite3
import struct
from pathlib import Path

from doc_keeper.db.connection import connect
from doc_keeper.db.migrate import available, migrate


def _count(conn: sqlite3.Connection, sql: str) -> int:
    return conn.execute(sql).fetchone()[0]


def _vec(values: list[float]) -> bytes:
    return struct.pack(f"{len(values)}f", *values)


def test_migrations_apply_once(tmp_path: Path) -> None:
    conn = connect(tmp_path / "k.db")
    first = migrate(conn)
    assert first == [m.name for m in available()]
    assert migrate(conn) == []
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"documents", "items", "jobs", "chunks", "chunks_vec", "subscriptions"} <= tables


def test_pragmas_are_set(conn: sqlite3.Connection) -> None:
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_chunk_triggers_keep_fts_and_vectors_in_sync(conn: sqlite3.Connection) -> None:
    cur = conn.execute(
        "INSERT INTO chunks (owner_kind, owner_id, seq, text) VALUES ('document', 1, 0, ?)",
        ("Whirlpool dishwasher WDT750SAKZ receipt",),
    )
    chunk_id = cur.lastrowid
    conn.execute(
        "INSERT INTO chunks_vec (chunk_id, embedding) VALUES (?, ?)",
        (chunk_id, _vec([1.0] + [0.0] * 1023)),
    )

    stemmed = conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'receipts'")
    assert [r[0] for r in stemmed] == [chunk_id]
    serial = conn.execute("SELECT rowid FROM chunks_tri WHERE chunks_tri MATCH 'T750SA'")
    assert [r[0] for r in serial] == [chunk_id]
    knn = conn.execute(
        "SELECT chunk_id FROM chunks_vec WHERE embedding MATCH ? AND k = 1",
        (_vec([0.9, 0.1] + [0.0] * 1022),),
    ).fetchall()
    assert [r[0] for r in knn] == [chunk_id]

    conn.execute("UPDATE chunks SET text = 'Bosch dishwasher manual' WHERE id = ?", (chunk_id,))
    assert _count(conn, "SELECT count(*) FROM chunks_tri WHERE chunks_tri MATCH 'T750SA'") == 0
    assert _count(conn, "SELECT count(*) FROM chunks_vec") == 0  # the stale vector is gone

    conn.execute("DELETE FROM chunks WHERE id = ?", (chunk_id,))
    assert _count(conn, "SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH 'bosch'") == 0


def test_only_one_self_person(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO people (name, is_self) VALUES ('Jon', 1)")
    conn.execute("INSERT INTO people (name, is_self) VALUES ('Sam', 0)")
    try:
        conn.execute("INSERT INTO people (name, is_self) VALUES ('Someone', 1)")
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError("second is_self person was accepted")


def test_maintenance_plan_needs_an_interval(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO items (name) VALUES ('Furnace')")
    try:
        conn.execute("INSERT INTO maintenance_plans (item_id, name) VALUES (1, 'Filter')")
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError("plan without any interval was accepted")

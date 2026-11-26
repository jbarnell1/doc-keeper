"""SQLite connections.

Every connection gets the same pragmas and the sqlite-vec extension, so code never has to remember
them. Connections are cheap and short-lived; open one per request or per job.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import sqlite_vec

from doc_keeper.config import get_settings

_PRAGMAS = (
    "PRAGMA foreign_keys = ON",
    "PRAGMA journal_mode = WAL",
    # FULL keeps the last committed transaction across a power cut; the write volume is tiny.
    "PRAGMA synchronous = FULL",
    "PRAGMA busy_timeout = 30000",
)


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    """Open the Keeper database (or ``path``) with Keeper's pragmas and extensions loaded."""
    target = Path(path) if path is not None else get_settings().db_path
    if str(target) != ":memory:":
        target.parent.mkdir(parents=True, exist_ok=True)
    # Autocommit: each statement commits on its own; multi-statement work uses transaction().
    # Python's implicit transactions would hold the write lock between statements across the
    # three processes sharing this file.
    conn = sqlite3.connect(target, timeout=30, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    for pragma in _PRAGMAS:
        conn.execute(pragma)
    return conn


@contextmanager
def session(path: Path | str | None = None) -> Iterator[sqlite3.Connection]:
    """A connection that is closed on exit (sqlite3's own context manager does not close)."""
    conn = connect(path)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """``BEGIN IMMEDIATE`` ... commit, or roll back on error.

    IMMEDIATE takes the write lock up front, so two processes never both read-then-write and
    deadlock on upgrade (web, worker and MCP server share the file).
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")

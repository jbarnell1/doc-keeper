"""Household members, and which documents are about whom."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from doc_keeper.db.connection import transaction

RELATIONSHIPS = ("Me", "Spouse", "Partner", "Child", "Parent", "Sibling", "Other family", "Other")


@dataclass(frozen=True)
class Person:
    id: int
    name: str
    relationship: str | None
    is_self: bool
    birth_date: str | None
    notes: str | None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Person:
        return cls(
            row["id"],
            row["name"],
            row["relationship"],
            bool(row["is_self"]),
            row["birth_date"],
            row["notes"],
        )


def all_people(conn: sqlite3.Connection) -> list[Person]:
    rows = conn.execute("SELECT * FROM people ORDER BY is_self DESC, name COLLATE NOCASE")
    return [Person.from_row(r) for r in rows]


def get(conn: sqlite3.Connection, person_id: int) -> Person | None:
    row = conn.execute("SELECT * FROM people WHERE id = ?", (person_id,)).fetchone()
    return Person.from_row(row) if row else None


def create(
    conn: sqlite3.Connection,
    name: str,
    relationship: str | None = None,
    *,
    is_self: bool = False,
    birth_date: str | None = None,
) -> int:
    name = " ".join(name.split())
    if not name:
        raise ValueError("a name is required")
    with transaction(conn):
        if is_self:
            conn.execute("UPDATE people SET is_self = 0")
        cur = conn.execute(
            "INSERT INTO people (name, relationship, is_self, birth_date) VALUES (?, ?, ?, ?)",
            (name, relationship or ("Me" if is_self else None), int(is_self), birth_date),
        )
    return int(cur.lastrowid or 0)


def update(
    conn: sqlite3.Connection,
    person_id: int,
    *,
    name: str,
    relationship: str | None,
    is_self: bool,
    birth_date: str | None,
    notes: str | None,
) -> None:
    with transaction(conn):
        if is_self:
            conn.execute("UPDATE people SET is_self = 0 WHERE id != ?", (person_id,))
        conn.execute(
            "UPDATE people SET name = ?, relationship = ?, is_self = ?, birth_date = ?, notes = ?"
            " WHERE id = ?",
            (" ".join(name.split()), relationship, int(is_self), birth_date, notes, person_id),
        )


def delete(conn: sqlite3.Connection, person_id: int) -> None:
    conn.execute("DELETE FROM people WHERE id = ?", (person_id,))


def find_by_name(conn: sqlite3.Connection, name: str) -> Person | None:
    """Match a name read off a document ("ALEX Q RIVERA") to a household member: exact
    match first, then same first and last name."""
    wanted = name.casefold().split()
    if not wanted:
        return None
    people = all_people(conn)
    for person in people:
        if person.name.casefold().split() == wanted:
            return person
    for person in people:
        parts = person.name.casefold().split()
        if len(parts) >= 2 and parts[0] == wanted[0] and parts[-1] == wanted[-1]:
            return person
    return None


def link_document(conn: sqlite3.Connection, paperless_id: int, person_id: int) -> None:
    conn.execute(
        "INSERT INTO document_people (paperless_id, person_id) VALUES (?, ?)"
        " ON CONFLICT DO NOTHING",
        (paperless_id, person_id),
    )


def unlink_document(conn: sqlite3.Connection, paperless_id: int, person_id: int) -> None:
    conn.execute(
        "DELETE FROM document_people WHERE paperless_id = ? AND person_id = ?",
        (paperless_id, person_id),
    )


def for_document(conn: sqlite3.Connection, paperless_id: int) -> list[Person]:
    rows = conn.execute(
        "SELECT p.* FROM people p JOIN document_people dp ON dp.person_id = p.id"
        " WHERE dp.paperless_id = ? ORDER BY p.name",
        (paperless_id,),
    )
    return [Person.from_row(r) for r in rows]

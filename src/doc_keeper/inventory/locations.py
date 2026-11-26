"""Places things live, as a small tree ("House / Kitchen", "Garage / Shelf 2")."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass


@dataclass(frozen=True)
class Location:
    id: int
    name: str
    parent_id: int | None
    path: str  # "House / Kitchen"


def all_locations(conn: sqlite3.Connection) -> list[Location]:
    rows = conn.execute("SELECT id, name, parent_id FROM locations").fetchall()
    by_id = {r["id"]: r for r in rows}

    def path(loc_id: int, depth: int = 0) -> str:
        row = by_id[loc_id]
        parent = row["parent_id"]
        if parent in by_id and depth < 10:
            return f"{path(parent, depth + 1)} / {row['name']}"
        return row["name"]

    found = [Location(r["id"], r["name"], r["parent_id"], path(r["id"])) for r in rows]
    return sorted(found, key=lambda loc: loc.path.casefold())


def create(conn: sqlite3.Connection, name: str, parent_id: int | None = None) -> int:
    name = " ".join(name.split())
    if not name:
        raise ValueError("a place needs a name")
    existing = conn.execute(
        "SELECT id FROM locations WHERE name = ? COLLATE NOCASE AND parent_id IS ?",
        (name, parent_id),
    ).fetchone()
    if existing:
        return int(existing[0])
    cur = conn.execute("INSERT INTO locations (name, parent_id) VALUES (?, ?)", (name, parent_id))
    return int(cur.lastrowid or 0)


def rename(conn: sqlite3.Connection, location_id: int, name: str) -> None:
    conn.execute(
        "UPDATE locations SET name = ? WHERE id = ?", (" ".join(name.split()), location_id)
    )


def delete(conn: sqlite3.Connection, location_id: int) -> None:
    """Things in this place keep existing, just without a place (ON DELETE SET NULL)."""
    conn.execute("DELETE FROM locations WHERE id = ?", (location_id,))


def path_of(conn: sqlite3.Connection, location_id: int | None) -> str | None:
    if location_id is None:
        return None
    return next((loc.path for loc in all_locations(conn) if loc.id == location_id), None)

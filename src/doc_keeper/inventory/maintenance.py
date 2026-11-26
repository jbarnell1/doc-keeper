"""Upkeep: recurring plans (change the furnace filter every 90 days) and a log of work done.

Logging work against a plan moves the plan's next due date. Mileage plans record the interval
and last odometer; only day-based plans produce reminder dates.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta

from doc_keeper.clock import local_today
from doc_keeper.db.connection import transaction


@dataclass(frozen=True)
class Plan:
    id: int
    item_id: int
    name: str
    interval_days: int | None
    interval_miles: int | None
    last_done_on: str | None
    last_done_miles: int | None
    next_due_on: str | None
    notes: str | None

    @property
    def every(self) -> str:
        parts = []
        if self.interval_days:
            parts.append(_days_phrase(self.interval_days))
        if self.interval_miles:
            parts.append(f"{self.interval_miles:,} miles")
        return "Every " + " or ".join(parts)


def _days_phrase(days: int) -> str:
    for size, word in ((365, "year"), (30, "month"), (7, "week")):
        if days % size == 0:
            n = days // size
            return f"{n} {word}{'s' if n > 1 else ''}" if n > 1 else word
    return f"{days} days"


def next_due(
    last_done_on: str | None, interval_days: int | None, today: date | None = None
) -> str | None:
    """Last done + interval. With no history yet, the first one is due one interval from today."""
    if not interval_days:
        return None
    start = date.fromisoformat(last_done_on) if last_done_on else (today or local_today())
    return (start + timedelta(days=interval_days)).isoformat()


def add_plan(
    conn: sqlite3.Connection,
    item_id: int,
    name: str,
    *,
    interval_days: int | None,
    interval_miles: int | None = None,
    last_done_on: str | None = None,
    last_done_miles: int | None = None,
    notes: str | None = None,
) -> int:
    if not name.strip():
        raise ValueError("give the task a name")
    if not interval_days and not interval_miles:
        raise ValueError("set how often (days or miles)")
    cur = conn.execute(
        "INSERT INTO maintenance_plans (item_id, name, interval_days, interval_miles,"
        " last_done_on, last_done_miles, next_due_on, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            item_id,
            name.strip(),
            interval_days,
            interval_miles,
            last_done_on,
            last_done_miles,
            next_due(last_done_on, interval_days),
            notes,
        ),
    )
    return int(cur.lastrowid or 0)


def delete_plan(conn: sqlite3.Connection, plan_id: int) -> None:
    conn.execute("UPDATE maintenance_plans SET active = 0 WHERE id = ?", (plan_id,))


def plans_for(conn: sqlite3.Connection, item_id: int) -> list[Plan]:
    rows = conn.execute(
        "SELECT id, item_id, name, interval_days, interval_miles, last_done_on, last_done_miles,"
        " next_due_on, notes FROM maintenance_plans WHERE item_id = ? AND active = 1"
        " ORDER BY next_due_on IS NULL, next_due_on",
        (item_id,),
    ).fetchall()
    return [Plan(*r) for r in rows]


def log_work(
    conn: sqlite3.Connection,
    item_id: int,
    *,
    performed_on: str,
    title: str,
    cost_cents: int | None = None,
    odometer: int | None = None,
    performed_by: str | None = None,
    notes: str | None = None,
    plan_id: int | None = None,
    paperless_id: int | None = None,
) -> int:
    if not title.strip():
        raise ValueError("say what was done")
    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO maintenance_log (item_id, plan_id, performed_on, title, cost_cents,"
            " odometer, performed_by, notes, paperless_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                item_id,
                plan_id,
                performed_on,
                title.strip(),
                cost_cents,
                odometer,
                performed_by,
                notes,
                paperless_id,
            ),
        )
        if plan_id:
            row = conn.execute(
                "SELECT interval_days FROM maintenance_plans WHERE id = ?", (plan_id,)
            ).fetchone()
            if row:
                conn.execute(
                    "UPDATE maintenance_plans SET last_done_on = ?, last_done_miles ="
                    " COALESCE(?, last_done_miles), next_due_on = ? WHERE id = ?",
                    (performed_on, odometer, next_due(performed_on, row[0]), plan_id),
                )
        if odometer:
            conn.execute(
                "UPDATE items SET attrs = json_set(attrs, '$.odometer', ?) WHERE id = ? AND"
                " kind = 'vehicle' AND COALESCE(json_extract(attrs, '$.odometer'), 0) < ?",
                (odometer, item_id, odometer),
            )
    return int(cur.lastrowid or 0)


def log_for(conn: sqlite3.Connection, item_id: int, limit: int = 50) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, performed_on, title, cost_cents, odometer, performed_by, notes, paperless_id"
        " FROM maintenance_log WHERE item_id = ? ORDER BY performed_on DESC, id DESC LIMIT ?",
        (item_id, limit),
    ).fetchall()


def due_within(conn: sqlite3.Connection, days: int) -> list[sqlite3.Row]:
    horizon = (local_today() + timedelta(days=days)).isoformat()
    return conn.execute(
        "SELECT p.id, p.name, p.next_due_on, i.id AS item_id, i.name AS item_name"
        " FROM maintenance_plans p JOIN items i ON i.id = p.item_id"
        " WHERE p.active = 1 AND i.status = 'active' AND p.next_due_on IS NOT NULL"
        " AND p.next_due_on <= ? ORDER BY p.next_due_on",
        (horizon,),
    ).fetchall()

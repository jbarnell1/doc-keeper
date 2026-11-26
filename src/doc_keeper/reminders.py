"""Coming up: every date the household should not miss, from one place.

Sources: document expiries (licenses, passports, policies, cards), warranty ends on things, plan
renewals, and upkeep due. Each occurrence can be snoozed or marked done; the state is keyed by
the due date, so next year's renewal is a fresh reminder.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta

from doc_keeper import vocab
from doc_keeper.clock import local_today
from doc_keeper.db import settings as tunables
from doc_keeper.inventory import subscriptions

SOURCES = ("document", "warranty", "maintenance", "subscription")


@dataclass(frozen=True)
class Reminder:
    source: str
    source_id: int
    due_on: str
    title: str
    detail: str
    link: str
    days_left: int

    @property
    def tone(self) -> str:
        if self.days_left < 0:
            return "bad"
        return "warn" if self.days_left <= 14 else "info"

    @property
    def when(self) -> str:
        d = self.days_left
        if d < 0:
            return f"{-d} day{'s' if d != -1 else ''} ago"
        if d == 0:
            return "today"
        if d == 1:
            return "tomorrow"
        if d < 60:
            return f"in {d} days"
        return f"in {round(d / 30)} months"


def _rows(conn: sqlite3.Connection, horizon: str, overdue_from: str) -> list[tuple]:
    docs = conn.execute(
        "SELECT 'document', paperless_id, expires_on, title, doc_type FROM documents"
        " WHERE status != 'deleted' AND expires_on BETWEEN ? AND ?",
        (overdue_from, horizon),
    )
    warranties = conn.execute(
        "SELECT 'warranty', id, warranty_expires, name, 'Warranty ends' FROM items"
        " WHERE status = 'active' AND lifetime_warranty = 0"
        " AND warranty_expires BETWEEN ? AND ?",
        (overdue_from, horizon),
    )
    upkeep = conn.execute(
        "SELECT 'maintenance', p.id, p.next_due_on, i.name || ': ' || p.name, i.id"
        " FROM maintenance_plans p JOIN items i ON i.id = p.item_id"
        " WHERE p.active = 1 AND i.status = 'active' AND p.next_due_on BETWEEN ? AND ?",
        (overdue_from, horizon),
    )
    renewals = conn.execute(
        "SELECT 'subscription', id, renews_on, name, kind FROM subscriptions"
        " WHERE status = 'active' AND renews_on BETWEEN ? AND ?",
        (overdue_from, horizon),
    )
    return [*docs, *warranties, *upkeep, *renewals]


def _present(source: str, sid: int, extra: object) -> tuple[str, str]:
    if source == "document":
        return f"{vocab.doc_type_for(str(extra)).label} expires", f"/d/{sid}"
    if source == "warranty":
        return "Warranty ends", f"/things/{sid}"
    if source == "maintenance":
        return "Upkeep due", f"/things/{extra}#upkeep"
    return f"{subscriptions.KINDS.get(str(extra), 'Plan')} renews", f"/plans/{sid}"


def upcoming(
    conn: sqlite3.Connection,
    *,
    within_days: int | None = None,
    overdue_days: int = 60,
    today: date | None = None,
) -> list[Reminder]:
    today = today or local_today()
    subscriptions.roll_forward(conn, today)
    days = within_days if within_days is not None else int(tunables.get(conn, "reminder_lead_days"))
    horizon = (today + timedelta(days=days)).isoformat()
    overdue_from = (today - timedelta(days=overdue_days)).isoformat()
    hidden = {
        (r[0], r[1], r[2])
        for r in conn.execute(
            "SELECT source, source_id, due_on FROM reminder_state"
            " WHERE done_at IS NOT NULL OR snoozed_until > ?",
            (today.isoformat(),),
        )
    }
    found = []
    for source, sid, due, title, extra in _rows(conn, horizon, overdue_from):
        if (source, sid, due) in hidden:
            continue
        detail, link = _present(source, sid, extra)
        found.append(
            Reminder(
                source,
                sid,
                due,
                title or "Untitled",
                detail,
                link,
                (date.fromisoformat(due) - today).days,
            )
        )
    return sorted(found, key=lambda r: (r.due_on, r.title))


def _upsert(
    conn: sqlite3.Connection, source: str, source_id: int, due_on: str, column: str, value: str
) -> None:
    if source not in SOURCES:
        raise ValueError(f"unknown reminder source {source!r}")
    conn.execute(
        f"INSERT INTO reminder_state (source, source_id, due_on, {column}) VALUES (?, ?, ?, ?)"  # noqa: S608
        f" ON CONFLICT (source, source_id, due_on) DO UPDATE SET {column} = excluded.{column}",
        (source, source_id, due_on, value),
    )


def snooze(
    conn: sqlite3.Connection,
    source: str,
    source_id: int,
    due_on: str,
    days: int,
    today: date | None = None,
) -> None:
    until = ((today or local_today()) + timedelta(days=days)).isoformat()
    _upsert(conn, source, source_id, due_on, "snoozed_until", until)


def mark_done(conn: sqlite3.Connection, source: str, source_id: int, due_on: str) -> None:
    _upsert(conn, source, source_id, due_on, "done_at", local_today().isoformat())

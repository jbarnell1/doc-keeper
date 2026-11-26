"""The weekly email and urgent reminders (ADR-034).

Email leaves the box through Gmail, so messages carry titles, kinds and dates only: no ID or
account numbers, no amounts, no document text. Everything else is one tap away on the tailnet.
"""

from __future__ import annotations

import html
import json
import sqlite3
from dataclasses import dataclass
from datetime import date

from doc_keeper import reminders
from doc_keeper.clock import local_today
from doc_keeper.db import state
from doc_keeper.documents import repo as documents
from doc_keeper.inventory import suggestions
from doc_keeper.notify.mailer import Mail
from doc_keeper.reminders import Reminder

THRESHOLDS = (30, 7, 1, 0)  # days before a date when an urgent reminder goes out


@dataclass(frozen=True)
class Section:
    title: str
    lines: list[tuple[str, str]]  # (text, link path)


def _render(subject: str, intro: str, sections: list[Section], base_url: str) -> Mail:
    text = [intro, ""]
    parts = [f"<p style='font:15px system-ui,sans-serif;color:#222'>{html.escape(intro)}</p>"]
    for section in sections:
        if not section.lines:
            continue
        text.append(section.title.upper())
        parts.append(
            f"<h3 style='font:600 14px system-ui,sans-serif;margin:18px 0 6px'>"
            f"{html.escape(section.title)}</h3><ul style='padding-left:18px;margin:0'>"
        )
        for line, path in section.lines:
            url = base_url.rstrip("/") + path
            text.append(f"- {line}  {url}")
            parts.append(
                f"<li style='font:14px system-ui,sans-serif;margin:4px 0'>"
                f"<a href='{html.escape(url)}'>{html.escape(line)}</a></li>"
            )
        parts.append("</ul>")
        text.append("")
    footer = f"Open Doc Keeper: {base_url}/  (on your tailnet)"
    text.append(footer)
    parts.append(
        f"<p style='font:12px system-ui,sans-serif;color:#777;margin-top:22px'>"
        f"{html.escape(footer)}</p>"
    )
    return Mail(subject, "\n".join(text), "".join(parts))


def _reminder_line(r: Reminder) -> tuple[str, str]:
    return f"{r.detail}: {r.title} ({r.due_on}, {r.when})", r.link


def weekly(conn: sqlite3.Connection, base_url: str, today: date | None = None) -> Mail:
    today = today or local_today()
    upcoming = reminders.upcoming(conn, today=today)
    review = documents.needing_review(conn, 10)
    pending = suggestions.pending(conn, limit=20)
    new_docs = conn.execute(
        "SELECT paperless_id, title FROM documents WHERE status != 'deleted'"
        " AND added_at >= date(?, '-7 days') ORDER BY added_at DESC LIMIT 15",
        (today.isoformat(),),
    ).fetchall()
    backup = json.loads(state.get(conn, "backup.last") or "null")
    backup_line = (
        "No backup has run yet"
        if backup is None
        else f"Last backup {'finished' if backup['ok'] else 'had problems'} ({backup['at'][:10]})"
    )
    sections = [
        Section("Coming up", [_reminder_line(r) for r in upcoming[:15]]),
        Section(
            "Needs a look",
            [(d.title or "Untitled document", f"/d/{d.paperless_id}") for d in review],
        ),
        Section("Keeper suggests", [(s.headline, "/") for s in pending[:10]]),
        Section(
            "Filed this week",
            [(r["title"] or "Untitled document", f"/d/{r['paperless_id']}") for r in new_docs],
        ),
        Section("Backups", [(backup_line, "/status")]),
    ]
    count = len(upcoming)
    intro = (
        f"{count} date{'s' if count != 1 else ''} coming up" if count else "Nothing coming up"
    ) + f", {len(new_docs)} filed this week."
    return _render(f"Doc Keeper weekly: {intro.rstrip('.')}", intro, sections, base_url)


def due_urgent(conn: sqlite3.Connection, today: date | None = None) -> list[Reminder]:
    """Reminders that just crossed a threshold (30, 7, 1 days, or today) and were not yet sent."""
    sent = {
        (r[0], r[1], r[2]): r[3]
        for r in conn.execute(
            "SELECT source, source_id, due_on, last_threshold FROM reminder_state"
        )
    }
    found = []
    for r in reminders.upcoming(conn, within_days=max(THRESHOLDS), overdue_days=0, today=today):
        crossed = min(t for t in THRESHOLDS if r.days_left <= t)
        previous = sent.get((r.source, r.source_id, r.due_on))
        if previous is None or crossed < previous:
            found.append(r)
    return found


def mark_sent(conn: sqlite3.Connection, items: list[Reminder]) -> None:
    for r in items:
        crossed = min(t for t in THRESHOLDS if r.days_left <= t)
        conn.execute(
            "INSERT INTO reminder_state (source, source_id, due_on, last_threshold,"
            " last_notified_at) VALUES (?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ','now'))"
            " ON CONFLICT (source, source_id, due_on) DO UPDATE SET"
            " last_threshold = excluded.last_threshold,"
            " last_notified_at = excluded.last_notified_at",
            (r.source, r.source_id, r.due_on, crossed),
        )


def urgent(items: list[Reminder], base_url: str) -> Mail:
    first = items[0]
    subject = (
        f"Doc Keeper: {first.detail.lower()} {first.when}"
        if len(items) == 1
        else f"Doc Keeper: {len(items)} dates coming up"
    )
    return _render(
        subject,
        "Heads up on these dates:",
        [Section("Coming up", [_reminder_line(r) for r in items])],
        base_url,
    )

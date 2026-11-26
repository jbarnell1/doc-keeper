"""Time helpers. One place decides the storage format so every table agrees (see 0001_initial.sql).

Instants are stored as ISO-8601 UTC with a trailing ``Z``; calendar dates as ``YYYY-MM-DD``.
"Today" for reminders is the owner's local day (America/Chicago), not UTC.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

LOCAL_TZ = ZoneInfo("America/Chicago")


def utcnow() -> datetime:
    return datetime.now(UTC)


def to_iso(moment: datetime) -> str:
    """Format an aware datetime the way the database stores instants."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def iso_now() -> str:
    return to_iso(utcnow())


def iso_in(seconds: float) -> str:
    return to_iso(utcnow() + timedelta(seconds=seconds))


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def local_today() -> date:
    return datetime.now(LOCAL_TZ).date()


def friendly(value: str | None, *, today: date | None = None) -> str:
    """An instant as the owner reads it: "Today 3:51 PM", "Yesterday 9:02 AM", "Sep 12, 4:10 PM",
    or "Sep 12, 2025" for other years. Local time (America/Chicago)."""
    if not value:
        return ""
    moment = parse_iso(value).astimezone(LOCAL_TZ)
    today = today or local_today()
    clock = moment.strftime("%I:%M %p").lstrip("0")
    if moment.date() == today:
        return f"Today {clock}"
    if moment.date() == today - timedelta(days=1):
        return f"Yesterday {clock}"
    day = moment.strftime("%b ") + str(moment.day)
    if moment.year == today.year:
        return f"{day}, {clock}"
    return f"{day}, {moment.year}"

"""Periodic jobs. The scheduler only enqueues; the runner does the work (SRP).

Schedules are evaluated against the last run time stored in ``state``, so they survive restarts:
an hourly job that last ran 50 minutes before a reboot runs 10 minutes after it, not immediately
and not an hour later.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, time

from doc_keeper.clock import LOCAL_TZ, parse_iso, to_iso, utcnow
from doc_keeper.db import state
from doc_keeper.jobs import queue

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Every:
    """Run every N seconds (N may come from an owner setting, read on each tick)."""

    seconds: Callable[[sqlite3.Connection], float]

    def due(self, conn: sqlite3.Connection, last: datetime | None, now: datetime) -> bool:
        return last is None or (now - last).total_seconds() >= self.seconds(conn)


@dataclass(frozen=True)
class DailyAt:
    """Run once per local day, at or after a local time (from an owner setting if needed)."""

    at: Callable[[sqlite3.Connection], time]
    weekdays: frozenset[int] | Callable[[sqlite3.Connection], frozenset[int]] = field(
        default_factory=lambda: frozenset(range(7))
    )

    def due(self, conn: sqlite3.Connection, last: datetime | None, now: datetime) -> bool:
        local = now.astimezone(LOCAL_TZ)
        days = self.weekdays(conn) if callable(self.weekdays) else self.weekdays
        if local.weekday() not in days or local.time() < self.at(conn):
            return False
        return last is None or last.astimezone(LOCAL_TZ).date() < local.date()


@dataclass(frozen=True)
class Task:
    name: str
    kind: str
    when: Every | DailyAt
    priority: int = 100


class Scheduler:
    def __init__(self, tasks: list[Task]) -> None:
        self.tasks = tasks

    def tick(self, conn: sqlite3.Connection, now: datetime | None = None) -> list[str]:
        now = now or utcnow()
        fired = []
        for task in self.tasks:
            key = f"schedule.{task.name}"
            raw = state.get(conn, key)
            last = parse_iso(raw) if raw else None
            if task.when.due(conn, last, now):
                queue.enqueue(
                    conn,
                    task.kind,
                    {"scheduled": task.name},
                    dedupe_key=f"{task.kind}:scheduled",
                    priority=task.priority,
                )
                state.put(conn, key, to_iso(now))
                fired.append(task.name)
        if fired:
            log.info("scheduled: %s", ", ".join(fired))
        return fired

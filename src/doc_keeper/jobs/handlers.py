"""The worker's job registry: every feature registers its handlers here, in one list."""

from __future__ import annotations

import sqlite3
from datetime import time

from doc_keeper.ask import jobs as ask_jobs
from doc_keeper.backup import jobs as backup_jobs
from doc_keeper.capture import uploader
from doc_keeper.db import settings as tunables
from doc_keeper.extract import enrich
from doc_keeper.index import indexer
from doc_keeper.inventory import jobs as inventory_jobs
from doc_keeper.jobs.runner import Registry
from doc_keeper.jobs.scheduler import DailyAt, Every, Scheduler, Task
from doc_keeper.notify import alerts
from doc_keeper.paperless import sync
from doc_keeper.services import Services


def build_registry() -> Registry[Services]:
    registry: Registry[Services] = Registry()
    for feature in (uploader, sync, enrich, indexer, inventory_jobs, backup_jobs, alerts, ask_jobs):
        feature.register(registry)
    return registry


_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _digest_day(conn: sqlite3.Connection) -> frozenset[int]:
    return frozenset({_WEEKDAYS.index(str(tunables.get(conn, "digest_weekday")))})


def build_scheduler() -> Scheduler:
    return Scheduler(
        [
            Task(
                "sync",
                "sync",
                Every(lambda conn: 60 * float(tunables.get(conn, "sync_interval_min"))),
                priority=40,
            ),
            Task("reconcile", "reconcile", Every(lambda conn: 3600), priority=90),
            Task("embed_backlog", "embed_backlog", Every(lambda conn: 3600), priority=95),
            Task("backup", "backup", DailyAt(lambda conn: time(3, 45)), priority=20),
            Task(
                "backup_maintenance",
                "backup_maintenance",
                DailyAt(lambda conn: time(4, 30), weekdays=frozenset({6})),
                priority=30,
            ),
            Task("backup_check", "backup_check", Every(lambda conn: 30 * 86400), priority=95),
            Task(
                "digest",
                "digest",
                DailyAt(
                    lambda conn: time(int(tunables.get(conn, "digest_hour"))), weekdays=_digest_day
                ),
                priority=60,
            ),
            Task("ask_purge", "ask_purge", DailyAt(lambda conn: time(4, 10)), priority=90),
            Task(
                "urgent_reminders",
                "urgent_reminders",
                DailyAt(lambda conn: time(8, 0)),
                priority=60,
            ),
        ]
    )

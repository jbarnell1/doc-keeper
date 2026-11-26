"""Scheduled email jobs and the backup-failure alert. Email is skipped (logged) when the owner
turned it off in Settings or SMTP is not configured; nothing else depends on it."""

from __future__ import annotations

import logging
from html import escape
from typing import Any

from doc_keeper.db import settings as tunables
from doc_keeper.jobs.queue import Job
from doc_keeper.jobs.runner import Registry
from doc_keeper.notify import digest, mailer
from doc_keeper.services import Services

log = logging.getLogger(__name__)


def _enabled(svc: Services) -> bool:
    if not tunables.get(svc.conn, "email_enabled"):
        return False
    if not mailer.configured(svc.settings):
        log.info("email skipped: SMTP not configured")
        return False
    return True


def handle_weekly(svc: Services, job: Job) -> None:
    if _enabled(svc):
        mailer.send(svc.settings, digest.weekly(svc.conn, svc.settings.public_url))


def handle_urgent(svc: Services, job: Job) -> None:
    items = digest.due_urgent(svc.conn)
    if items and _enabled(svc):
        mailer.send(svc.settings, digest.urgent(items, svc.settings.public_url))
        digest.mark_sent(svc.conn, items)


def backup_failed(svc: Services, report: Any) -> None:
    if not _enabled(svc):
        return
    failed = [s for s in report.steps if not s["ok"]]
    lines = "\n".join(f"- {s['step']}: {s['detail']}" for s in failed)
    mailer.send(
        svc.settings,
        mailer.Mail(
            "Doc Keeper: last night's backup had problems",
            f"These backup steps failed:\n{lines}\n\nDetails: {svc.settings.public_url}/status",
            "<p>These backup steps failed:</p><ul>"
            + "".join(f"<li>{escape(s['step'])}: {escape(s['detail'])}</li>" for s in failed)
            + f"</ul><p><a href='{svc.settings.public_url}/status'>Open status</a></p>",
        ),
    )


def send_test(svc: Services) -> None:
    mailer.send(
        svc.settings,
        mailer.Mail(
            "Doc Keeper test email",
            "Email from Doc Keeper works. The weekly digest will look like this.",
            "<p>Email from Doc Keeper works. The weekly digest will look like this.</p>",
        ),
    )


def register(registry: Registry[Services]) -> None:
    registry.register("digest")(handle_weekly)
    registry.register("urgent_reminders")(handle_urgent)

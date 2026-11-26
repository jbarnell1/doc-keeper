"""Worker job for the Ask page: forget conversations 90 days after their last message."""

from __future__ import annotations

import logging

from doc_keeper.ask import repo
from doc_keeper.jobs.queue import Job
from doc_keeper.jobs.runner import Registry
from doc_keeper.services import Services

log = logging.getLogger(__name__)


def handle_purge(svc: Services, job: Job) -> None:
    gone = repo.purge_old(svc.conn)
    if gone:
        log.info("deleted %d Ask conversations older than %d days", gone, repo.KEEP_DAYS)


def register(registry: Registry[Services]) -> None:
    registry.register("ask_purge")(handle_purge)

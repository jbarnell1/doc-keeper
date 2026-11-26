"""Worker jobs for the inventory: suggestions after a reading."""

from __future__ import annotations

import logging

from doc_keeper.inventory import suggestions
from doc_keeper.jobs.queue import Job
from doc_keeper.jobs.runner import Registry
from doc_keeper.services import Services

log = logging.getLogger(__name__)


def handle_suggest(svc: Services, job: Job) -> None:
    added = suggestions.suggest_for_document(svc.conn, int(job.payload["paperless_id"]))
    if added:
        log.info("%d suggestions for document %s", added, job.payload["paperless_id"])


def register(registry: Registry[Services]) -> None:
    registry.register("suggest")(handle_suggest)

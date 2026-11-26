"""Jobs ``sync`` and ``reconcile``: keep Keeper's mirror in step with the vault.

``sync`` (every few minutes) walks documents changed since a cursor, so documents added through
the Paperless UI or edited there are picked up. New documents, or ones read by an older pipeline,
are queued for reading; changed text is queued for re-indexing. Keeper's own write-backs change
``modified`` too, but they never re-trigger reading (enrich_version is already current).

``reconcile`` (hourly) notices documents that left the vault (trash) and hides them in Keeper.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3

from doc_keeper.db import state
from doc_keeper.documents import repo
from doc_keeper.extract import PIPELINE_VERSION
from doc_keeper.jobs import queue
from doc_keeper.jobs.queue import Job
from doc_keeper.jobs.runner import Registry, RetryLater
from doc_keeper.paperless.client import PaperlessUnavailable
from doc_keeper.paperless.models import Document
from doc_keeper.services import Services

log = logging.getLogger(__name__)
CURSOR_KEY = "paperless.sync_cursor"


def mirror_fields(svc: Services, doc: Document) -> repo.MirrorFields:
    return repo.MirrorFields(
        paperless_id=doc.id,
        title=doc.title,
        doc_type=svc.taxonomy.doc_type_slug(doc.document_type),
        correspondent=svc.taxonomy.name_of("correspondents", doc.correspondent),
        created_date=doc.created[:10] if doc.created else None,
        added_at=doc.added,
        modified_at=doc.modified,
        page_count=doc.page_count,
        mime=doc.mime_type,
        content_sha256=hashlib.sha256(doc.content.encode()).hexdigest(),
    )


def queue_follow_ups(svc: Services, paperless_id: int, *, content_changed: bool) -> None:
    row = repo.get(svc.conn, paperless_id)
    if row and row.status != "deleted" and row.enrich_version < PIPELINE_VERSION:
        queue.enqueue(
            svc.conn,
            "enrich",
            {"paperless_id": paperless_id},
            dedupe_key=f"enrich:{paperless_id}",
            priority=50,
            max_attempts=4,
        )
    if content_changed:
        queue.enqueue(
            svc.conn,
            "index",
            {"paperless_id": paperless_id},
            dedupe_key=f"index:{paperless_id}",
            priority=80,
        )


def handle_sync(svc: Services, job: Job) -> None:
    cursor = state.get(svc.conn, CURSOR_KEY)
    seen = 0
    try:
        for doc in svc.paperless.documents_modified_since(cursor):
            _new, changed = repo.upsert_mirror(svc.conn, mirror_fields(svc, doc))
            queue_follow_ups(svc, doc.id, content_changed=changed)
            if doc.modified:
                state.put(svc.conn, CURSOR_KEY, doc.modified)
            seen += 1
    except PaperlessUnavailable as exc:
        raise RetryLater(60, f"vault unavailable: {exc}") from exc
    if seen:
        log.info("synced %d changed documents", seen)


def request_full_resync(conn: sqlite3.Connection) -> None:
    """Walk every vault document on the next sync (after a fix to how fields are mirrored)."""
    state.put(conn, CURSOR_KEY, "")
    queue.enqueue(conn, "sync", {"full": True}, dedupe_key="sync:full", priority=40)


def request_reread(conn: sqlite3.Connection, paperless_ids: list[int] | None = None) -> int:
    """Queue documents to be read again (all live documents when ``paperless_ids`` is None)."""
    ids = sorted(repo.live_ids(conn)) if paperless_ids is None else paperless_ids
    for pid in ids:
        queue.enqueue(
            conn,
            "enrich",
            {"paperless_id": pid},
            dedupe_key=f"enrich:{pid}",
            priority=60,
            max_attempts=4,
        )
    return len(ids)


def requeue_outdated(conn: sqlite3.Connection) -> int:
    """Documents read by an older pipeline version (after an upgrade) get read again."""
    rows = conn.execute(
        "SELECT paperless_id FROM documents WHERE status != 'deleted' AND enrich_version < ?",
        (PIPELINE_VERSION,),
    ).fetchall()
    return request_reread(conn, [r[0] for r in rows]) if rows else 0


def requeue_unindexed(conn: sqlite3.Connection) -> int:
    rows = conn.execute(
        "SELECT paperless_id FROM documents WHERE status != 'deleted' AND indexed_at IS NULL"
    ).fetchall()
    for (pid,) in rows:
        queue.enqueue(conn, "index", {"paperless_id": pid}, dedupe_key=f"index:{pid}", priority=80)
    return len(rows)


def handle_reconcile(svc: Services, job: Job) -> None:
    try:
        in_vault = set(svc.paperless.all_document_ids())
    except PaperlessUnavailable as exc:
        raise RetryLater(300, f"vault unavailable: {exc}") from exc
    gone = repo.live_ids(svc.conn) - in_vault
    if gone:
        repo.mark_deleted(svc.conn, gone)
        log.info("marked %d documents deleted (no longer in the vault)", len(gone))
    if requeued := requeue_outdated(svc.conn):
        log.info("queued %d documents read by an older pipeline", requeued)
    if unindexed := requeue_unindexed(svc.conn):
        log.info("queued %d documents that were never indexed", unindexed)


def register(registry: Registry[Services]) -> None:
    registry.register("sync")(handle_sync)
    registry.register("reconcile")(handle_reconcile)

"""Job ``upload``: file a staged capture in the vault and verify the stored bytes (ADR-012).

The job is a small state machine driven by the capture row, so a crash or restart at any point
resumes correctly:

    staged ──upload──> consuming ──task success + checksum match──> filed   (staging removed)
                           │      ──task says duplicate───────────> duplicate (staging removed)
                           │      ──task failure / checksum mismatch──> failed (staging KEPT)
                           └─ task still running ──> poll again shortly

Staged files are only deleted once the vault holds a verified copy.
"""

from __future__ import annotations

from doc_keeper import activity, vocab
from doc_keeper.capture import assemble, repo, staging
from doc_keeper.capture.repo import Capture
from doc_keeper.db.connection import transaction
from doc_keeper.documents import links
from doc_keeper.documents import repo as documents_repo
from doc_keeper.jobs.queue import Job
from doc_keeper.jobs.runner import PermanentError, Registry, RetryLater
from doc_keeper.paperless.client import PaperlessUnavailable
from doc_keeper.services import Services

POLL_S = 4
VAULT_DOWN_RETRY_S = 60


def _start_upload(svc: Services, capture: Capture) -> None:
    files = repo.files(svc.conn, capture.id)
    if not files:
        raise PermanentError(f"capture {capture.id} has no staged files")
    hints = capture.hints
    artifact = assemble.build_upload(
        files, svc.settings.staging_dir / capture.client_id / "_upload", title=hints.get("title")
    )
    doc_type = hints.get("doc_type")
    task_id = svc.paperless.upload(
        artifact.path,
        filename=artifact.filename,
        mime=artifact.mime,
        title=hints.get("title") or None,
        document_type=(
            svc.taxonomy.document_type(doc_type) if doc_type in vocab.DOC_TYPE_BY_SLUG else None
        ),
        tags=[svc.taxonomy.tag(vocab.TAG_INBOX)],
    )
    repo.mark_uploaded(svc.conn, capture.id, task_id, artifact.sha256)


def _finish(svc: Services, capture: Capture) -> None:
    task = svc.paperless.task(capture.paperless_task_id or "")
    if task is None or not task.finished:
        raise RetryLater(POLL_S, "the vault is still filing it")

    if task.status == "success" and task.document_id is not None:
        doc_id = task.document_id
        stored = svc.paperless.metadata(doc_id).original_checksum.lower()
        if stored != capture.upload_sha256:
            repo.mark_failed(
                svc.conn,
                capture.id,
                f"vault copy of document {doc_id} does not match what was sent",
            )
            raise PermanentError(f"checksum mismatch for capture {capture.id} (doc {doc_id})")
        if note := (capture.hints.get("note") or "").strip():
            svc.paperless.add_note(doc_id, note)
        with transaction(svc.conn):
            documents_repo.ensure(svc.conn, doc_id, capture.hints.get("title") or "")
            repo.mark_filed(svc.conn, capture.id, doc_id)
            activity.add(svc.conn, "filed", "Filed a new document", "document", doc_id)
        links.apply_capture_links(svc.conn, svc.paperless, svc.taxonomy, doc_id, capture.hints)
        staging.discard_staging(svc.settings.staging_dir, capture.client_id)
        return

    if task.duplicate_of is not None:
        with transaction(svc.conn):
            documents_repo.ensure(svc.conn, task.duplicate_of)
            repo.mark_duplicate(svc.conn, capture.id, task.duplicate_of)
            activity.add(
                svc.conn, "duplicate", "Already in the archive", "document", task.duplicate_of
            )
        staging.discard_staging(svc.settings.staging_dir, capture.client_id)
        return

    reason = task.error or f"vault task ended as {task.status}"
    repo.mark_failed(svc.conn, capture.id, reason)
    raise PermanentError(reason)


def handle_upload(svc: Services, job: Job) -> None:
    capture = repo.get(svc.conn, int(job.payload["capture_id"]))
    if capture is None:
        raise PermanentError(f"capture {job.payload['capture_id']} no longer exists")
    if capture.status in ("filed", "duplicate"):
        return
    try:
        if capture.paperless_task_id is None:
            _start_upload(svc, capture)
            raise RetryLater(POLL_S, "sent to the vault")
        _finish(svc, capture)
    except PaperlessUnavailable as exc:
        # The vault is down or restarting (e.g. after a reboot). Wait without spending attempts.
        raise RetryLater(VAULT_DOWN_RETRY_S, f"vault unavailable: {exc}") from exc


def register(registry: Registry[Services]) -> None:
    registry.register("upload")(handle_upload)

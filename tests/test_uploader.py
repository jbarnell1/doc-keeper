from __future__ import annotations

import io
import sqlite3
import uuid
from pathlib import Path

import pytest

from doc_keeper.capture import repo
from doc_keeper.capture.staging import IncomingFile, stage_capture
from doc_keeper.capture.uploader import handle_upload
from doc_keeper.config import get_settings
from doc_keeper.jobs import queue
from doc_keeper.jobs.runner import PermanentError, RetryLater
from doc_keeper.services import Services
from tests import media
from tests.fakes import FakeOllama, FakePaperless


@pytest.fixture
def server() -> FakePaperless:
    return FakePaperless()


@pytest.fixture
def svc(conn: sqlite3.Connection, server: FakePaperless) -> Services:
    return Services(
        settings=get_settings(), conn=conn, paperless=server.client(), ollama=FakeOllama().client()
    )


def _capture(svc: Services, pages: list[bytes], hints: dict | None = None) -> int:
    result = stage_capture(
        svc.conn,
        svc.settings.staging_dir,
        client_id=str(uuid.uuid4()),
        source="camera",
        hints=hints or {},
        files=[IncomingFile(f"p{i}.jpg", io.BytesIO(p)) for i, p in enumerate(pages)],
        max_bytes=10_000_000,
    )
    return result.capture_id


def _run(svc: Services, capture_id: int, max_steps: int = 5) -> list[str]:
    """Drive the upload job like the runner would; returns the RetryLater reasons seen."""
    job = queue.claim(svc.conn, "test")
    reasons = []
    for _ in range(max_steps):
        try:
            handle_upload(svc, job)
            return reasons
        except RetryLater as exc:
            reasons.append(exc.reason)
    return reasons


def test_single_photo_is_filed_and_verified(svc: Services, server: FakePaperless) -> None:
    photo = media.jpeg("receipt")
    cid = _capture(
        svc, [photo], {"title": "Lowe's receipt", "doc_type": "receipt", "note": "for the grill"}
    )
    _run(svc, cid)
    capture = repo.get(svc.conn, cid)
    assert capture.status == "filed"
    doc = server.docs[capture.paperless_id]
    assert doc.content == photo and doc.title == "Lowe's receipt"
    assert server.notes[doc.id] == ["for the grill"]
    upload = server.uploads[0]
    assert upload["tags"] == [str(svc.taxonomy.tag("inbox"))]
    assert (
        svc.conn.execute(
            "SELECT count(*) FROM documents WHERE paperless_id=?", (doc.id,)
        ).fetchone()[0]
        == 1
    )
    assert not (svc.settings.staging_dir / capture.client_id).exists()  # cleaned only after verify


def test_waits_while_vault_is_consuming(svc: Services) -> None:
    slow = FakePaperless(auto_consume=False)
    svc.paperless = slow.client()
    svc.taxonomy = type(svc.taxonomy)(svc.paperless)
    cid = _capture(svc, [media.jpeg()])
    job = queue.claim(svc.conn, "t")
    with pytest.raises(RetryLater, match="sent to the vault"):
        handle_upload(svc, job)
    with pytest.raises(RetryLater, match="still filing"):
        handle_upload(svc, job)
    slow.consume(repo.get(svc.conn, cid).paperless_task_id)
    handle_upload(svc, job)
    assert repo.get(svc.conn, cid).status == "filed"


def test_duplicate_links_to_existing_document(svc: Services, server: FakePaperless) -> None:
    photo = media.jpeg("same")
    existing = server.add_document("Earlier scan", photo)
    cid = _capture(svc, [photo])
    _run(svc, cid)
    capture = repo.get(svc.conn, cid)
    assert (capture.status, capture.paperless_id) == ("duplicate", existing.id)


def test_checksum_mismatch_fails_and_keeps_staged_files(
    svc: Services, server: FakePaperless, monkeypatch: pytest.MonkeyPatch
) -> None:
    cid = _capture(svc, [media.jpeg()])
    real_consume = server.consume

    def corrupting_consume(task_id: str) -> None:
        server.tasks[task_id]["_upload"]["content"] += b"corruption"
        real_consume(task_id)

    monkeypatch.setattr(server, "consume", corrupting_consume)
    with pytest.raises(PermanentError, match="checksum mismatch"):
        _run(svc, cid)
    capture = repo.get(svc.conn, cid)
    assert capture.status == "failed" and "does not match" in capture.error
    assert (svc.settings.staging_dir / capture.client_id).exists()


def test_vault_down_defers_without_spending_attempts(svc: Services, server: FakePaperless) -> None:
    _capture(svc, [media.jpeg()])
    server.fail_next.extend([503] * 5)
    job = queue.claim(svc.conn, "t")
    with pytest.raises(RetryLater, match="vault unavailable"):
        handle_upload(svc, job)


def test_multi_page_capture_uploads_one_pdf(svc: Services, server: FakePaperless) -> None:
    cid = _capture(svc, [media.jpeg("1"), media.jpeg("2"), media.jpeg("3")], {"title": "Lease"})
    _run(svc, cid)
    upload = server.uploads[0]
    assert upload["mime"] == "application/pdf" and upload["filename"] == "Lease.pdf"
    assert repo.get(svc.conn, cid).status == "filed"


def test_staging_path_layout(svc: Services) -> None:
    cid = _capture(svc, [media.jpeg()])
    capture = repo.get(svc.conn, cid)
    staged = repo.files(svc.conn, cid)[0].path
    assert staged.parent == Path(svc.settings.staging_dir) / capture.client_id

from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
import pytest

from doc_keeper.paperless.client import PaperlessClient, PaperlessError, PaperlessUnavailable
from tests.fakes import FakePaperless


@pytest.fixture
def server() -> FakePaperless:
    return FakePaperless()


def test_upload_returns_task_and_task_reports_document(
    server: FakePaperless, tmp_path: Path
) -> None:
    photo = tmp_path / "receipt.jpg"
    photo.write_bytes(b"\xff\xd8 fake jpeg bytes")
    client = server.client()
    task_id = client.upload(
        photo,
        filename="receipt.jpg",
        mime="image/jpeg",
        title="Receipt",
        tags=[3, 4],
        custom_fields={7: "2027-01-01"},
    )
    sent = server.uploads[0]
    assert sent["content"] == photo.read_bytes()
    assert sent["tags"] == ["3", "4"] and sent["title"] == "Receipt"
    assert sent["custom_fields"] == {"7": "2027-01-01"}

    task = client.task(task_id)
    assert task.finished and task.status == "success"
    meta = client.metadata(task.document_id)
    assert meta.original_checksum == hashlib.sha256(photo.read_bytes()).hexdigest()


def test_duplicate_upload_reports_duplicate_of(server: FakePaperless, tmp_path: Path) -> None:
    existing = server.add_document("Old scan", b"same bytes")
    path = tmp_path / "again.pdf"
    path.write_bytes(b"same bytes")
    client = server.client()
    task = client.task(client.upload(path, filename="again.pdf", mime="application/pdf"))
    assert task.status == "failure"
    assert task.duplicate_of == existing.id
    assert task.document_id is None
    assert "duplicate" in task.error
    assert client.find_by_checksum(hashlib.sha256(b"same bytes").hexdigest()) == [existing.id]


def test_pending_task_is_not_finished(tmp_path: Path) -> None:
    server = FakePaperless(auto_consume=False)
    path = tmp_path / "a.pdf"
    path.write_bytes(b"a")
    client = server.client()
    task = client.task(client.upload(path, filename="a.pdf", mime="application/pdf"))
    assert not task.finished and task.document_id is None
    assert client.task("no-such-task") is None


def test_modified_since_paginates_in_change_order(server: FakePaperless) -> None:
    docs = [server.add_document(f"doc {i}") for i in range(130)]
    client = server.client()
    everything = list(client.documents_modified_since(None))
    assert [d.id for d in everything] == [d.id for d in docs]
    newer = list(client.documents_modified_since(docs[125].modified))
    assert [d.id for d in newer] == [d.id for d in docs[126:]]


def test_download_and_patch(server: FakePaperless, tmp_path: Path) -> None:
    doc = server.add_document("Manual", b"%PDF-1.7 manual")
    client = server.client()
    out = client.download(doc.id, tmp_path / "dl" / "m.pdf")
    assert out.read_bytes() == b"%PDF-1.7 manual"
    updated = client.update_document(doc.id, {"title": "Dishwasher manual", "content": "text"})
    assert updated.title == "Dishwasher manual" and updated.content == "text"


def test_errors_are_classified(server: FakePaperless) -> None:
    client = server.client()
    server.fail_next.append(503)
    with pytest.raises(PaperlessUnavailable):
        client.document(1)
    with pytest.raises(PaperlessError) as err:
        client.document(999)
    assert err.value.status == 404 and not isinstance(err.value, PaperlessUnavailable)

    bad = PaperlessClient("http://paperless.test", "wrong", transport=httpx.MockTransport(server))
    assert bad.ping() is False
    assert client.ping() is True


def test_connection_refused_is_unavailable() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = PaperlessClient("http://paperless.test", "t", transport=httpx.MockTransport(refuse))
    with pytest.raises(PaperlessUnavailable):
        client.document(1)

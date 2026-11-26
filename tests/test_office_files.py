"""Word, Excel, PowerPoint, OpenDocument, RTF and email files (ADR-041)."""

from __future__ import annotations

import io
import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from doc_keeper import filetypes
from doc_keeper.capture import assemble
from doc_keeper.capture.repo import CaptureFile
from doc_keeper.capture.staging import CaptureRejected, IncomingFile, stage_capture
from doc_keeper.config import get_settings
from doc_keeper.extract.enrich import handle_enrich
from doc_keeper.jobs import queue
from doc_keeper.paperless import originals
from doc_keeper.services import Services
from tests import media
from tests.fakes import FakeOllama, FakePaperless

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _identify(tmp_path: Path, data: bytes, name: str | None = None) -> filetypes.FileType | None:
    path = tmp_path / "upload"
    path.write_bytes(data)
    return filetypes.identify(path, name)


def test_office_and_email_files_are_told_by_their_bytes(tmp_path: Path) -> None:
    for kind, ext in (("docx", ".docx"), ("xlsx", ".xlsx"), ("pptx", ".pptx"), ("odt", ".odt")):
        found = _identify(tmp_path, media.office(kind), "anything.bin")
        assert found is not None and found.ext == ext and found.whole, kind
    old_word = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600
    assert _identify(tmp_path, old_word, "Lease.DOC") == filetypes.FileType(
        "application/msword", ".doc", whole=True
    )
    assert _identify(tmp_path, old_word, "mystery.bin") is None  # legacy Office needs its name
    assert _identify(tmp_path, b"{\\rtf1\\ansi Hello}").ext == ".rtf"  # type: ignore[union-attr]
    assert _identify(tmp_path, media.eml()).mime == "message/rfc822"  # type: ignore[union-attr]
    assert _identify(tmp_path, media.jpeg()) == filetypes.FileType("image/jpeg", ".jpg")


def test_other_files_are_refused(tmp_path: Path) -> None:
    other_zip = io.BytesIO()
    import zipfile

    with zipfile.ZipFile(other_zip, "w") as z:
        z.writestr("photos/1.jpg", b"x")
    assert _identify(tmp_path, other_zip.getvalue()) is None
    assert _identify(tmp_path, b"just some notes\nnot an email\n") is None
    assert _identify(tmp_path, b"PK\x03\x04 broken zip") is None


def test_a_word_file_stages_alone_but_not_with_photos(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    alone = stage_capture(
        conn,
        tmp_path,
        client_id="7b2d5c1e-6a4f-4e7a-9c11-0f6d2a9b8e01",
        source="share",
        hints={},
        files=[IncomingFile("Policy.docx", io.BytesIO(media.office()))],
        max_bytes=10_000_000,
    )
    row = conn.execute(
        "SELECT mime, original_name FROM capture_files WHERE capture_id = ?", (alone.capture_id,)
    ).fetchone()
    assert tuple(row) == (DOCX, "Policy.docx")
    with pytest.raises(CaptureRejected, match="one per document"):
        stage_capture(
            conn,
            tmp_path,
            client_id="7b2d5c1e-6a4f-4e7a-9c11-0f6d2a9b8e02",
            source="upload",
            hints={},
            files=[
                IncomingFile("Policy.docx", io.BytesIO(media.office())),
                IncomingFile("photo.jpg", io.BytesIO(media.jpeg())),
            ],
            max_bytes=10_000_000,
        )


def test_a_word_file_is_uploaded_whole(tmp_path: Path) -> None:
    path = tmp_path / "000.docx"
    path.write_bytes(media.office())
    only = CaptureFile(0, path, DOCX, path.stat().st_size, "sha", "Home policy.docx")
    upload = assemble.build_upload([only], tmp_path / "work")
    assert upload.path == path and upload.filename.endswith(".docx") and upload.mime == DOCX
    with pytest.raises(ValueError):
        assemble.build_upload([only, CaptureFile(1, path, "image/jpeg", 1, "s", None)], tmp_path)


def test_reading_a_word_file_uses_the_vaults_pdf_and_skips_transcription(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    vault, model = FakePaperless(), FakeOllama()
    doc = vault.add_document(
        "Home policy",
        media.office(),
        mime=DOCX,
        filename="Home policy.docx",
        has_archive=True,
        archive=media.pdf_with_text(["HOME POLICY HO-554-221 renews 2027-04-01"]),
        text="HOME POLICY HO-554-221 renews 2027-04-01",
    )
    meta = vault.client().metadata(doc.id)
    path, mime = originals.renderable_copy(vault.client(), doc.id, meta, tmp_path)
    assert mime == "application/pdf" and path.read_bytes().startswith(b"%PDF")
    assert originals.is_whole_file(meta)

    model.extractions = [
        json.dumps(
            {
                "doc_type": "insurance_policy",
                "title": "Home insurance policy",
                "summary": "Homeowners policy.",
                "expires_on": "2027-04-01",
                "identifiers": [{"kind": "policy_number", "value": "HO-554-221"}],
                "confidence": 0.95,
            }
        )
    ]
    svc = Services(get_settings(), conn, vault.client(), model.client())
    handle_enrich(svc, queue.Job(0, "enrich", {"paperless_id": doc.id}, 1, 4, None))
    assert doc.title == "Home insurance policy"
    assert model.transcripts == []  # never asked to transcribe photos of a Word file
    assert not any("Transcribe" in str(call) for call in getattr(model, "calls", []))


def test_the_capture_screen_and_share_menu_take_office_files(client: TestClient) -> None:
    page = client.get("/capture").text
    assert ".docx" in page and "message/rfc822" in page
    share = client.get("/manifest.webmanifest").json()["share_target"]["params"]["files"][0]
    assert DOCX in share["accept"] and ".eml" in share["accept"] and "image/*" in share["accept"]

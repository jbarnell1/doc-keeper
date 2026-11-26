from __future__ import annotations

import hashlib
import io
import sqlite3
import uuid
from pathlib import Path

import pytest

from doc_keeper.capture import repo
from doc_keeper.capture.staging import CaptureRejected, IncomingFile, stage_capture
from doc_keeper.filetypes import sniff
from tests import media


def _incoming(data: bytes, name: str = "p.jpg", sha: str | None = None) -> IncomingFile:
    return IncomingFile(name, io.BytesIO(data), sha)


def _stage(conn, root: Path, files, client_id: str | None = None, **kw):
    return stage_capture(
        conn,
        root,
        client_id=client_id or str(uuid.uuid4()),
        source=kw.pop("source", "camera"),
        hints=kw.pop("hints", {}),
        files=files,
        max_bytes=kw.pop("max_bytes", 10_000_000),
    )


def test_stages_files_records_rows_and_queues_upload(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    pages = [media.jpeg("one"), media.jpeg("two")]
    result = _stage(
        conn,
        tmp_path,
        [_incoming(p, sha=hashlib.sha256(p).hexdigest()) for p in pages],
        hints={"title": "Receipt"},
    )
    assert result.created and result.status == "staged"
    files = repo.files(conn, result.capture_id)
    assert [f.path.read_bytes() for f in files] == pages
    assert all(f.mime == "image/jpeg" for f in files)
    job = conn.execute("SELECT kind, dedupe_key FROM jobs").fetchone()
    assert tuple(job) == ("upload", f"upload:{result.capture_id}")
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".partial")]


def test_same_client_id_is_idempotent(conn: sqlite3.Connection, tmp_path: Path) -> None:
    cid = str(uuid.uuid4())
    first = _stage(conn, tmp_path, [_incoming(media.jpeg())], client_id=cid)
    second = _stage(conn, tmp_path, [_incoming(media.jpeg("different"))], client_id=cid)
    assert not second.created and second.capture_id == first.capture_id
    assert conn.execute("SELECT count(*) FROM captures").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1


def test_type_comes_from_content_not_name(conn: sqlite3.Connection, tmp_path: Path) -> None:
    result = _stage(conn, tmp_path, [_incoming(media.pdf(), name="photo.jpg")])
    assert repo.files(conn, result.capture_id)[0].mime == "application/pdf"
    with pytest.raises(CaptureRejected, match="not a photo, PDF"):
        _stage(conn, tmp_path, [_incoming(b"MZ\x90\x00 an exe", name="receipt.pdf")])


def test_damaged_upload_is_refused_and_leaves_nothing(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    staging = tmp_path / "staging"
    with pytest.raises(CaptureRejected, match="damaged"):
        _stage(conn, staging, [_incoming(media.jpeg(), sha="0" * 64)])
    assert conn.execute("SELECT count(*) FROM captures").fetchone()[0] == 0
    assert list(staging.iterdir()) == []


def test_limits(conn: sqlite3.Connection, tmp_path: Path) -> None:
    with pytest.raises(CaptureRejected, match="larger than"):
        _stage(conn, tmp_path, [_incoming(media.jpeg(size=(1500, 1500)))], max_bytes=2048)
    with pytest.raises(CaptureRejected, match="UUID"):
        _stage(conn, tmp_path, [_incoming(media.jpeg())], client_id="not-a-uuid")
    with pytest.raises(CaptureRejected, match="1 to"):
        _stage(conn, tmp_path, [])
    with pytest.raises(CaptureRejected, match="empty"):
        _stage(conn, tmp_path, [_incoming(b"")])


def test_sniff_recognizes_phone_formats() -> None:
    assert sniff(media.jpeg())[0] == "image/jpeg"
    assert sniff(media.webp())[0] == "image/webp"
    assert sniff(media.png_with_alpha())[0] == "image/png"
    assert sniff(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00")[0] == "image/heic"
    assert sniff(b"hello") is None

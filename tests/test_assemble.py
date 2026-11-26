from __future__ import annotations

import hashlib
from pathlib import Path

from pypdf import PdfReader

from doc_keeper.capture.assemble import build_upload
from doc_keeper.capture.repo import CaptureFile
from tests import media


def _file(tmp: Path, seq: int, data: bytes, mime: str, ext: str) -> CaptureFile:
    path = tmp / f"{seq:03d}{ext}"
    path.write_bytes(data)
    return CaptureFile(
        seq, path, mime, len(data), hashlib.sha256(data).hexdigest(), f"IMG_{seq}{ext}"
    )


def test_single_file_is_uploaded_unchanged(tmp_path: Path) -> None:
    f = _file(tmp_path, 0, media.jpeg(), "image/jpeg", ".jpg")
    artifact = build_upload([f], tmp_path / "work", title="Home Depot receipt")
    assert artifact.path == f.path and artifact.sha256 == f.sha256
    assert artifact.filename == "Home-Depot-receipt.jpg" and artifact.mime == "image/jpeg"


def test_multi_page_pdf_embeds_jpeg_bytes_without_reencoding(tmp_path: Path) -> None:
    jpegs = [media.jpeg("page one"), media.jpeg("page two")]
    files = [_file(tmp_path, i, data, "image/jpeg", ".jpg") for i, data in enumerate(jpegs)]
    artifact = build_upload(list(reversed(files)), tmp_path / "work")  # order comes from seq
    reader = PdfReader(artifact.path)
    assert len(reader.pages) == 2
    embedded = [
        next(iter(p["/Resources"]["/XObject"].values())).get_object().get_data()
        for p in reader.pages
    ]
    assert embedded == jpegs  # the exact camera bytes, in capture order
    assert artifact.sha256 == hashlib.sha256(artifact.path.read_bytes()).hexdigest()
    assert artifact.mime == "application/pdf" and artifact.source_files == 2


def test_mixed_capture_keeps_order_across_pdfs_and_images(tmp_path: Path) -> None:
    files = [
        _file(tmp_path, 0, media.jpeg(), "image/jpeg", ".jpg"),
        _file(tmp_path, 1, media.pdf(pages=2), "application/pdf", ".pdf"),
        _file(tmp_path, 2, media.png_with_alpha(), "image/png", ".png"),
        _file(tmp_path, 3, media.webp(), "image/webp", ".webp"),
    ]
    artifact = build_upload(files, tmp_path / "work", title="Car title")
    assert len(PdfReader(artifact.path).pages) == 5
    assert artifact.filename == "Car-title.pdf"

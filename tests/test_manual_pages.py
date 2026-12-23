"""Page-aware manuals (ADR-038): chunks know their page, and pages can be shown as pictures."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from doc_keeper.config import get_settings
from doc_keeper.documents import page_images
from doc_keeper.documents import repo as documents
from doc_keeper.index import chunker, indexer
from doc_keeper.index.chunker import ChunkText
from doc_keeper.services import Services
from doc_keeper.vision import pages
from tests import media
from tests.fakes import FakeOllama, FakePaperless

FIRST_USE = "FIRST USE " + "fill the water tank to the max line and press the one cup button " * 25
CLEANING = (
    "CLEANING CYCLE " + "insert the disc and a cleaning tablet then lock the portafilter " * 25
)


def test_chunks_are_labelled_with_the_page_they_came_from() -> None:
    chunks = [
        ChunkText(0, "Espresso manual card"),
        ChunkText(1, "fill the water tank first use"),
        ChunkText(2, "cleaning cycle tablet disc group head"),
        ChunkText(3, "zzz qqq"),
    ]
    on_pages = [
        "FIRST USE fill the water tank before brewing",
        "TO PERFORM A CLEANING CYCLE use the tablet and disc in the group head",
    ]
    assert [c.page for c in chunker.assign_pages(chunks, on_pages)] == [None, 1, 2, None]
    assert [c.page for c in chunker.assign_pages(chunks[:2], ["one photo"])] == [None, 1]
    assert chunker.assign_pages(chunks, []) == chunks


def test_each_pages_text_is_read_from_the_pdf(tmp_path: Path) -> None:
    path = tmp_path / "manual.pdf"
    path.write_bytes(media.pdf_with_text(["FIRST USE fill the tank", "CLEANING CYCLE tablet"]))
    texts = pages.pdf_page_texts(path)
    assert len(texts) == 2 and "FIRST USE" in texts[0] and "CLEANING" in texts[1]


def test_indexing_a_manual_records_each_chunks_page(conn: sqlite3.Connection) -> None:
    vault = FakePaperless()
    doc = vault.add_document(
        "Manual",
        media.pdf_with_text([FIRST_USE, CLEANING]),
        mime="application/pdf",
        text=f"{FIRST_USE} {CLEANING}",
    )
    documents.ensure(conn, doc.id, "Manual")
    svc = Services(get_settings(), conn, vault.client(), FakeOllama().client())
    indexer.index_document(svc, doc.id)
    rows = conn.execute(
        "SELECT seq, page, text FROM chunks WHERE owner_kind = 'document' AND owner_id = ?"
        " ORDER BY seq",
        (doc.id,),
    ).fetchall()
    assert rows[0][1] is None and len(rows) > 3
    assert {
        page for _, page, text in rows if "one cup button" in text and "tablet" not in text
    } == {1}
    assert {
        page for _, page, text in rows if "cleaning tablet" in text and "max line" not in text
    } == {2}


def test_a_bad_pdf_still_indexes_without_pages(conn: sqlite3.Connection) -> None:
    vault = FakePaperless()
    doc = vault.add_document("Scan", b"not a pdf", mime="application/pdf", text=FIRST_USE)
    documents.ensure(conn, doc.id, "Scan")
    svc = Services(get_settings(), conn, vault.client(), FakeOllama().client())
    assert indexer.index_document(svc, doc.id) > 0
    pages_seen = conn.execute(
        "SELECT DISTINCT page FROM chunks WHERE owner_kind = 'document' AND owner_id = ?",
        (doc.id,),
    ).fetchall()
    assert [tuple(r) for r in pages_seen] == [(None,)]


def test_page_pictures_are_rendered_once_then_served_from_the_cache() -> None:
    vault = FakePaperless()
    doc = vault.add_document("Manual", media.pdf(pages=3), mime="application/pdf")
    settings = get_settings()
    full = page_images.page_jpeg(vault.client(), settings, doc.id, 2)
    thumb = page_images.page_jpeg(vault.client(), settings, doc.id, 2, thumb=True)
    assert full[:2] == thumb[:2] == b"\xff\xd8" and len(thumb) < len(full)
    vault.fail_next = [500, 500, 500]  # the vault is not asked again
    assert page_images.page_jpeg(vault.client(), settings, doc.id, 3)[:2] == b"\xff\xd8"
    with pytest.raises(LookupError):
        page_images.page_jpeg(vault.client(), settings, doc.id, 4)
    vault.fail_next = []
    photo = vault.add_document("Card", media.jpeg("front"), mime="image/jpeg")
    assert page_images.page_jpeg(vault.client(), settings, photo.id, 1)[:2] == b"\xff\xd8"
    with pytest.raises(LookupError):
        page_images.page_jpeg(vault.client(), settings, photo.id, 2)


def test_page_route(client: TestClient, server: FakePaperless) -> None:
    doc = server.add_document("Manual", media.pdf(pages=2), mime="application/pdf")
    page = client.get(f"/d/{doc.id}/page/2")
    assert page.status_code == 200 and page.headers["content-type"] == "image/jpeg"
    assert client.get(f"/d/{doc.id}/page/2", params={"thumb": 1}).status_code == 200
    assert client.get(f"/d/{doc.id}/page/7").status_code == 404
    sharp = client.get(f"/d/{doc.id}/page/2", params={"sharp": 1})
    assert sharp.status_code == 200 and len(sharp.content) > len(page.content)
    assert client.get(f"/d/{doc.id}/page/7", params={"sharp": 1}).status_code == 404

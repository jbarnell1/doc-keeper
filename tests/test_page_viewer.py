"""Full-screen page viewer (ADR-049): a sharp copy of a page for zooming, the page list the
viewer lays out from, and the places in the app that open it."""

from __future__ import annotations

import io
import json

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from doc_keeper.ask import loop
from doc_keeper.config import get_settings
from doc_keeper.db.connection import session
from doc_keeper.documents import page_images
from doc_keeper.documents import repo as documents
from doc_keeper.vision import pages
from tests import media
from tests.fakes import FakePaperless


def _size(jpeg: bytes) -> tuple[int, int]:
    return Image.open(io.BytesIO(jpeg)).size


def test_a_sharp_page_is_drawn_once_and_is_finer_than_the_reading_size() -> None:
    vault = FakePaperless()
    doc = vault.add_document("Manual", media.pdf(pages=3), mime="application/pdf")
    settings = get_settings()
    reading = page_images.page_jpeg(vault.client(), settings, doc.id, 2)
    sharp = page_images.page_jpeg(vault.client(), settings, doc.id, 2, sharp=True)
    assert max(_size(reading)) == pages.MODEL_MAX_SIDE
    assert max(_size(sharp)) == page_images.SHARP_SIDE
    # Same page shape, so the viewer can swap one picture for the other in place.
    assert _size(sharp)[0] / _size(sharp)[1] == pytest.approx(
        _size(reading)[0] / _size(reading)[1], abs=0.01
    )
    vault.fail_next = [500, 500, 500]  # the vault is not asked again
    assert page_images.page_jpeg(vault.client(), settings, doc.id, 2, sharp=True) == sharp
    vault.fail_next = []
    with pytest.raises(LookupError):
        page_images.page_jpeg(vault.client(), settings, doc.id, 4, sharp=True)


def test_a_sharp_photo_keeps_the_pixels_it_has() -> None:
    vault = FakePaperless()
    big = vault.add_document("Big", media.jpeg("front", size=(2400, 3000)), mime="image/jpeg")
    small = vault.add_document("Small", media.jpeg("front"), mime="image/jpeg")
    settings = get_settings()
    assert max(_size(page_images.page_jpeg(vault.client(), settings, big.id, 1))) == 1600
    assert _size(page_images.page_jpeg(vault.client(), settings, big.id, 1, sharp=True)) == (
        2400,
        3000,
    )
    # Never blown up past the original.
    assert _size(page_images.page_jpeg(vault.client(), settings, small.id, 1, sharp=True)) == (
        400,
        520,
    )
    with pytest.raises(LookupError):
        page_images.page_jpeg(vault.client(), settings, small.id, 2, sharp=True)


def test_page_sizes_list_every_page_in_order() -> None:
    vault = FakePaperless()
    settings = get_settings()
    manual = vault.add_document("Manual", media.pdf(pages=3), mime="application/pdf")
    sizes = page_images.page_sizes(vault.client(), settings, manual.id)
    assert sizes == [(1237, 1600)] * 3  # letter pages at the reading size
    photo = vault.add_document("Card", media.jpeg("front"), mime="image/jpeg")
    assert page_images.page_sizes(vault.client(), settings, photo.id) == [(400, 520)]
    vault.fail_next = [500, 500, 500]  # served from the cache from here on
    assert page_images.page_sizes(vault.client(), settings, manual.id) == sizes


def test_page_sizes_redraw_a_cache_that_lost_files() -> None:
    vault = FakePaperless()
    settings = get_settings()
    doc = vault.add_document("Manual", media.pdf(pages=2), mime="application/pdf")
    page_images.page_sizes(vault.client(), settings, doc.id)
    (settings.derived_dir / "pages" / str(doc.id) / "2.jpg").unlink()
    assert len(page_images.page_sizes(vault.client(), settings, doc.id)) == 2


def test_a_file_that_cannot_be_drawn_has_no_pages() -> None:
    vault = FakePaperless()
    settings = get_settings()
    broken = vault.add_document("Scan", b"not a pdf", mime="application/pdf")
    with pytest.raises(LookupError):
        page_images.page_sizes(vault.client(), settings, broken.id)
    with pytest.raises(LookupError):
        page_images.page_jpeg(vault.client(), settings, broken.id, 1)


def test_pages_route_tells_the_viewer_what_to_lay_out(
    client: TestClient, server: FakePaperless
) -> None:
    doc = server.add_document("Manual", media.pdf(pages=2), mime="application/pdf")
    reply = client.get(f"/d/{doc.id}/pages")
    assert reply.status_code == 200
    assert reply.json() == {
        "pages": [{"w": 1237, "h": 1600}, {"w": 1237, "h": 1600}],
        "limit": page_images.MAX_PAGES,
    }
    broken = server.add_document("Scan", b"not a pdf", mime="application/pdf")
    assert client.get(f"/d/{broken.id}/pages").status_code == 404
    assert client.get("/d/99999/pages").status_code == 404
    late = server.add_document("Late", media.pdf(), mime="application/pdf")
    server.fail_next = [503] * 8  # the vault is down: say so, do not call it missing
    assert client.get(f"/d/{late.id}/pages").status_code == 503


def test_every_page_carries_the_viewer(client: TestClient) -> None:
    home = client.get("/").text
    assert 'id="viewer"' in home and "data-viewer-close" in home
    assert "/docs/static/js/viewer.js?v=" in home
    script = client.get("/static/js/viewer.js").text
    assert "/pages" in script and "window.DK.base" in script
    assert "/static/js/viewer.js" in client.get("/sw.js").text  # works offline once installed


def test_document_pictures_open_the_viewer(client: TestClient, server: FakePaperless) -> None:
    doc = server.add_document("Espresso manual", media.pdf(pages=2), mime="application/pdf")
    with session(get_settings().db_path) as conn:
        documents.ensure(conn, doc.id, "Espresso manual")
    page = client.get(f"/d/{doc.id}").text
    # The picture and a button both open it; the download stays as the second choice.
    assert page.count(f'data-view-doc="{doc.id}"') == 2
    assert 'aria-label="View Espresso manual full screen"' in page
    assert "View full screen" in page
    assert f'href="/docs/d/{doc.id}/original"' in page and "Download original" in page
    listing = client.get("/documents").text
    assert f'data-view-doc="{doc.id}" data-view-title="Espresso manual"' in listing
    assert f'href="/docs/d/{doc.id}"' in listing  # the row itself still opens the document


def test_an_answer_shows_the_pages_it_quoted(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run(messages, **kwargs):  # type: ignore[no-untyped-def]
        messages.append({"role": "assistant", "content": "Run a cleaning cycle."})
        yield {"type": "model", "model": "quick-model", "deep": False}
        yield {"type": "token", "text": "Run a cleaning cycle."}
        yield {
            "type": "sources",
            "items": [
                {"id": 7, "title": "Espresso manual", "pages": [4, 5]},
                {"id": 9, "title": "Receipt"},
            ],
        }
        yield {"type": "done"}

    monkeypatch.setattr(loop, "run", run)
    reply = client.post("/ask/messages", json={"q": "How do I clean it?"}).text
    events = [json.loads(line[6:]) for line in reply.splitlines() if line.startswith("data: ")]
    cid = next(e["id"] for e in events if e["type"] == "conversation")
    page = client.get(f"/ask/c/{cid}").text
    assert 'data-view-doc="7" data-view-page="4" data-view-title="Espresso manual"' in page
    assert 'src="/docs/d/7/page/5?thumb=1"' in page
    assert 'data-view-doc="9"' not in page  # nothing quoted from it, so only its link
    assert 'href="/docs/d/9"' in page

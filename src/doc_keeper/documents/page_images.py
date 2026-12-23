"""Pictures of a document's pages (ADR-038, ADR-049).

Rendered from the untouched original (the photos as taken), once per document, into Keeper's
derived cache, at the size the vision model reads, which also fills a phone screen. A sharper
copy of one page is made the first time someone zooms into it. Originals never change, so the
cache never goes stale; deleting it only costs a re-render.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from doc_keeper.config import Settings
from doc_keeper.paperless import originals
from doc_keeper.paperless.client import PaperlessClient
from doc_keeper.vision import pages

MAX_PAGES = 60
THUMB_SIDE = 360  # small previews: a tenth of the bytes of a full page on mobile data
SHARP_SIDE = 3200  # zoomed in on a phone: small print and part numbers stay legible
SHARP_DPI = 400


def _folder(settings: Settings, paperless_id: int) -> Path:
    return settings.derived_dir / "pages" / str(paperless_id)


def _write(folder: Path, name: str, content: bytes) -> None:
    partial = folder / f".{name}.{os.getpid()}.tmp"
    partial.write_bytes(content)
    partial.replace(folder / name)  # atomic: readers never see half a file


def _render_all(paperless: PaperlessClient, folder: Path, paperless_id: int) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="dk-render-") as tmp:
        meta = paperless.metadata(paperless_id)
        original, mime = originals.renderable_copy(paperless, paperless_id, meta, Path(tmp))
        count = 0
        try:
            rendered = pages.iter_pages(original, mime, MAX_PAGES, max_side=pages.MODEL_MAX_SIDE)
            for count, image in enumerate(rendered, start=1):
                _write(folder, f"{count}.jpg", pages.to_jpeg(image, pages.MODEL_MAX_SIDE))
                _write(folder, f"{count}.thumb.jpg", pages.to_jpeg(image, THUMB_SIDE))
        except pages.UNREADABLE as exc:
            raise LookupError(f"document {paperless_id} cannot be shown as pictures") from exc
    (folder / "pages").write_text(str(count))


def _render_sharp(paperless: PaperlessClient, folder: Path, paperless_id: int, page: int) -> None:
    with tempfile.TemporaryDirectory(prefix="dk-render-") as tmp:
        meta = paperless.metadata(paperless_id)
        original, mime = originals.renderable_copy(paperless, paperless_id, meta, Path(tmp))
        try:
            image = pages.render_page(original, mime, page, max_side=SHARP_SIDE, dpi=SHARP_DPI)
        except (*pages.UNREADABLE, IndexError) as exc:
            raise LookupError(f"document {paperless_id} has no page {page}") from exc
        _write(folder, f"{page}.sharp.jpg", pages.to_jpeg(image, SHARP_SIDE))


def _ensure_rendered(paperless: PaperlessClient, folder: Path, paperless_id: int) -> int:
    """Render the document if it never was; the number of page pictures there are."""
    marker = folder / "pages"
    if not marker.exists():
        _render_all(paperless, folder, paperless_id)
    return int(marker.read_text() or 0)


def page_sizes(
    paperless: PaperlessClient, settings: Settings, paperless_id: int
) -> list[tuple[int, int]]:
    """(width, height) of each page picture, in page order, so a viewer can lay a page out
    before its picture arrives. LookupError if the document cannot be shown as pictures."""
    folder = _folder(settings, paperless_id)
    count = _ensure_rendered(paperless, folder, paperless_id)
    try:
        return [pages.image_size(folder / f"{n}.jpg") for n in range(1, count + 1)]
    except OSError:  # part of the cache was deleted: draw it again
        _render_all(paperless, folder, paperless_id)
        count = _ensure_rendered(paperless, folder, paperless_id)
        return [pages.image_size(folder / f"{n}.jpg") for n in range(1, count + 1)]


def page_jpeg(
    paperless: PaperlessClient,
    settings: Settings,
    paperless_id: int,
    page: int,
    *,
    thumb: bool = False,
    sharp: bool = False,
) -> bytes:
    """JPEG of one page (1-based): the reading size, a small thumbnail, or a sharp copy for
    zooming in. LookupError if the document has no such page."""
    if page < 1 or page > MAX_PAGES:
        raise LookupError(f"no page {page}")
    folder = _folder(settings, paperless_id)
    if page > _ensure_rendered(paperless, folder, paperless_id):
        raise LookupError(f"document {paperless_id} has no page {page}")
    path = folder / (f"{page}.thumb.jpg" if thumb else f"{page}.jpg")
    if sharp and not thumb:
        path = folder / f"{page}.sharp.jpg"
        if not path.exists():
            _render_sharp(paperless, folder, paperless_id, page)
    if not path.exists():
        raise LookupError(f"document {paperless_id} has no page {page}")
    return path.read_bytes()

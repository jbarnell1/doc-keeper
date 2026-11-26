"""Pictures of a document's pages (ADR-038).

Rendered from the untouched original (the photos as taken), once per document, into Keeper's
derived cache, at the size the vision model reads, which is also plenty on a phone. Originals
never change, so the cache never goes stale; deleting it only costs a re-render.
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


def _folder(settings: Settings, paperless_id: int) -> Path:
    return settings.derived_dir / "pages" / str(paperless_id)


def _render_all(paperless: PaperlessClient, folder: Path, paperless_id: int) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="dk-render-") as tmp:
        meta = paperless.metadata(paperless_id)
        original, mime = originals.renderable_copy(paperless, paperless_id, meta, Path(tmp))
        count = 0
        rendered = pages.iter_pages(original, mime, MAX_PAGES, max_side=pages.MODEL_MAX_SIDE)
        for count, image in enumerate(rendered, start=1):
            for name, side in (
                (f"{count}.jpg", pages.MODEL_MAX_SIDE),
                (f"{count}.thumb.jpg", THUMB_SIDE),
            ):
                partial = folder / f".{name}.{os.getpid()}.tmp"
                partial.write_bytes(pages.to_jpeg(image, side))
                partial.replace(folder / name)  # atomic: readers never see half a file
    (folder / "pages").write_text(str(count))


def page_jpeg(
    paperless: PaperlessClient,
    settings: Settings,
    paperless_id: int,
    page: int,
    *,
    thumb: bool = False,
) -> bytes:
    """JPEG of one page (1-based), full size or a small thumbnail. LookupError if the document
    has no such page."""
    if page < 1 or page > MAX_PAGES:
        raise LookupError(f"no page {page}")
    folder = _folder(settings, paperless_id)
    path = folder / (f"{page}.thumb.jpg" if thumb else f"{page}.jpg")
    if not path.exists() and not (folder / "pages").exists():  # never rendered yet
        _render_all(paperless, folder, paperless_id)
    if not path.exists():
        raise LookupError(f"document {paperless_id} has no page {page}")
    return path.read_bytes()

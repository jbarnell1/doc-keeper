"""Turn a stored original (photo or PDF) into upright page images for reading.

Photos: EXIF orientation applied, HEIC supported. PDFs: rendered with pdfium. Barcode reading wants
full resolution; the vision model wants about 1.5 to 2.5 MP (more pixels cost tokens and time
without helping), so both are offered.
"""

from __future__ import annotations

import base64
import io
from collections.abc import Iterator
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

register_heif_opener()

RENDER_DPI = 200
MODEL_MAX_SIDE = 1600
UNREADABLE = (pdfium.PdfiumError, OSError)  # a broken PDF, or a picture Pillow cannot open


def page_count(path: Path, mime: str) -> int:
    if mime == "application/pdf":
        with pdfium.PdfDocument(path) as pdf:
            return len(pdf)
    return 1


def iter_pages(
    path: Path, mime: str, max_pages: int, max_side: int | None = None
) -> Iterator[Image.Image]:
    """Upright RGB page images at reading resolution, one at a time (a long manual never sits in
    memory all at once). With ``max_side``, each page is rendered no larger than that: a PDF made
    from phone photos has pages several feet wide, so 200 DPI would mean huge bitmaps."""
    if mime == "application/pdf":
        with pdfium.PdfDocument(path) as pdf:
            for index in range(min(len(pdf), max_pages)):
                page = pdf[index]
                scale = RENDER_DPI / 72
                if max_side:
                    scale = min(scale, max_side / max(page.get_size()))
                yield page.render(scale=scale).to_pil().convert("RGB")
        return
    with Image.open(path) as img:
        if max_side:
            img.draft("RGB", (max_side, max_side))  # JPEG: decode at reduced size, much faster
        yield ImageOps.exif_transpose(img).convert("RGB")


def render_page(path: Path, mime: str, page: int, *, max_side: int, dpi: int) -> Image.Image:
    """One upright RGB page (1-based), no larger than ``max_side`` and, for a PDF, no finer than
    ``dpi``. IndexError if the file has no such page."""
    if mime == "application/pdf":
        with pdfium.PdfDocument(path) as pdf:
            if not 1 <= page <= len(pdf):
                raise IndexError(page)
            target = pdf[page - 1]
            scale = min(dpi / 72, max_side / max(target.get_size()))
            return target.render(scale=scale).to_pil().convert("RGB")
    if page != 1:
        raise IndexError(page)
    with Image.open(path) as img:
        upright = ImageOps.exif_transpose(img).convert("RGB")
    upright.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    return upright


def image_size(path: Path) -> tuple[int, int]:
    """(width, height) of a stored picture, read from its header."""
    with Image.open(path) as img:
        return img.size


def load_pages(path: Path, mime: str, max_pages: int) -> list[Image.Image]:
    """Up to ``max_pages`` upright RGB page images at reading resolution."""
    return list(iter_pages(path, mime, max_pages))


def to_jpeg(image: Image.Image, max_side: int = MODEL_MAX_SIDE) -> bytes:
    """JPEG no larger than ``max_side``: the size the vision model reads, and plenty for a phone."""
    scaled = image.copy()
    scaled.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    scaled.save(out, "JPEG", quality=88)
    return out.getvalue()


def for_model(image: Image.Image, max_side: int = MODEL_MAX_SIDE) -> str:
    """Base64 JPEG sized for the vision model."""
    return base64.b64encode(to_jpeg(image, max_side)).decode()


def pdf_page_texts(path: Path, max_pages: int = 60) -> list[str]:
    """The text layer of each page: a born-digital PDF's own text, or the OCR text Paperless
    puts in its archived copy of a scan."""
    with pdfium.PdfDocument(path) as pdf:
        return [pdf[i].get_textpage().get_text_range() for i in range(min(len(pdf), max_pages))]


def pdf_text(path: Path, max_pages: int = 50) -> str:
    """Embedded text layer of a born-digital PDF (empty for scans)."""
    return "\n".join(pdf_page_texts(path, max_pages)).strip()

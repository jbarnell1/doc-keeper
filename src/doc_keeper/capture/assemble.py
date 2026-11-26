"""Turn a staged capture into exactly one file for the vault (ADR-012).

- One file: uploaded unchanged.
- Several files: one PDF, pages in capture order. JPEG, PNG and TIFF pages are embedded by
  img2pdf without re-encoding (the photo bytes inside the PDF are the bytes the phone took).
  WebP, GIF and HEIC cannot be embedded losslessly, so they are converted to JPEG at quality 95;
  that is the only lossy step, and it only happens when such a file is part of a multi-page
  capture. PDFs are merged page-for-page.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import img2pdf
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener
from pypdf import PdfReader, PdfWriter

from doc_keeper import filetypes
from doc_keeper.capture.repo import CaptureFile

register_heif_opener()

_EMBEDDABLE = {"image/jpeg", "image/png", "image/tiff"}


@dataclass(frozen=True)
class UploadArtifact:
    path: Path
    filename: str
    mime: str
    sha256: str
    source_files: int


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _slug(text: str | None, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._ -]+", "", text or "").strip().replace(" ", "-")
    return cleaned[:80] or fallback


def _embeddable_image(f: CaptureFile, work_dir: Path) -> Path:
    """Path img2pdf can embed: the original when possible, else a faithful JPEG/PNG copy."""
    if f.mime in _EMBEDDABLE:
        if f.mime != "image/png":
            return f.path
        with Image.open(f.path) as img:  # img2pdf refuses PNG alpha channels
            if img.mode not in ("RGBA", "LA", "PA") and "transparency" not in img.info:
                return f.path
            flat = Image.new("RGB", img.size, "white")
            flat.paste(img.convert("RGBA"), mask=img.convert("RGBA").split()[-1])
            out = work_dir / f"page-{f.seq:03d}.png"
            flat.save(out, "PNG")
            return out
    with Image.open(f.path) as img:
        upright = ImageOps.exif_transpose(img).convert("RGB")
        out = work_dir / f"page-{f.seq:03d}.jpg"
        upright.save(out, "JPEG", quality=95, subsampling=0)
        return out


def build_upload(
    files: Sequence[CaptureFile], work_dir: Path, *, title: str | None = None
) -> UploadArtifact:
    if not files:
        raise ValueError("capture has no files")
    ordered = sorted(files, key=lambda f: f.seq)
    if len(ordered) == 1:
        only = ordered[0]
        name = _slug(
            title or (Path(only.original_name).stem if only.original_name else None), "capture"
        )
        ext = filetypes.EXTENSIONS.get(only.mime, "")
        return UploadArtifact(only.path, name + ext, only.mime, only.sha256, 1)

    if any(f.mime in filetypes.WHOLE_FILE_MIMES for f in ordered):
        raise ValueError("Office and email files are uploaded whole, one per document")
    work_dir.mkdir(parents=True, exist_ok=True)
    writer = PdfWriter()
    image_run: list[Path] = []

    def flush_images() -> None:
        if not image_run:
            return
        part = work_dir / f"images-{len(writer.pages):04d}.pdf"
        part.write_bytes(
            img2pdf.convert([str(p) for p in image_run], rotation=img2pdf.Rotation.ifvalid)
        )
        writer.append(PdfReader(part))
        image_run.clear()

    for f in ordered:
        if f.mime == "application/pdf":
            flush_images()
            writer.append(PdfReader(f.path))
        else:
            image_run.append(_embeddable_image(f, work_dir))
    flush_images()

    out = work_dir / "capture.pdf"
    with out.open("wb") as handle:
        writer.write(handle)
    return UploadArtifact(
        out, _slug(title, "capture") + ".pdf", "application/pdf", _sha256(out), len(ordered)
    )

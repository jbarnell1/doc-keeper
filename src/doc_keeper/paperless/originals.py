"""Getting a document out of the vault in a form Keeper can look at."""

from __future__ import annotations

from pathlib import Path

from doc_keeper import filetypes
from doc_keeper.paperless.client import PaperlessClient, PaperlessError
from doc_keeper.paperless.models import Metadata

RENDERABLE = frozenset(
    {
        "application/pdf",
        "image/jpeg",
        "image/png",
        "image/tiff",
        "image/webp",
        "image/gif",
        "image/heic",
    }
)


def renderable_copy(
    client: PaperlessClient, doc_id: int, meta: Metadata, dest_dir: Path
) -> tuple[Path, str]:
    """(path, mime) of something pages can be drawn from: the original when it is a PDF or a
    picture, otherwise the PDF Paperless made of it (Word, Excel and email files, ADR-041)."""
    mime = meta.original_mime_type or "application/pdf"
    if mime in RENDERABLE:
        target = dest_dir / f"original{filetypes.EXTENSIONS.get(mime, '')}"
        return client.download(doc_id, target), mime
    if not meta.has_archive_version:
        raise PaperlessError(f"document {doc_id} ({mime}) has no PDF copy to read", 422)
    return client.download(doc_id, dest_dir / "archive.pdf", original=False), "application/pdf"


def is_whole_file(meta: Metadata) -> bool:
    """A file the vault converted (Office, email): its text is exact, no need to read photos."""
    return (meta.original_mime_type or "") in filetypes.WHOLE_FILE_MIMES

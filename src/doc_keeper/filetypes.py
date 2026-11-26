"""Which files a capture may hold, told from their bytes (phones often send everything as
application/octet-stream, and a file name can lie).

Photos and PDFs are pages: several of them make one document. Word, Excel, PowerPoint,
OpenDocument, RTF and email files are converted by the vault (Paperless with Tika and Gotenberg,
ADR-041), so each is kept whole as its own document.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class FileType:
    mime: str
    ext: str
    whole: bool = False  # converted by the vault: never merged with other files


# (magic prefix, mime, extension) for page files.
_PAGE_SIGNATURES: tuple[tuple[bytes, str, str], ...] = (
    (b"\xff\xd8\xff", "image/jpeg", ".jpg"),
    (b"\x89PNG\r\n\x1a\n", "image/png", ".png"),
    (b"%PDF-", "application/pdf", ".pdf"),
    (b"GIF8", "image/gif", ".gif"),
    (b"II*\x00", "image/tiff", ".tif"),
    (b"MM\x00*", "image/tiff", ".tif"),
)
_HEIF_BRANDS = {b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1"}

_ZIP = b"PK\x03\x04"
_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # legacy Office: which one only the name tells
_OOXML = {
    "word/": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".docx"),
    "xl/": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"),
    "ppt/": ("application/vnd.openxmlformats-officedocument.presentationml.presentation", ".pptx"),
}
_ODF = {
    "application/vnd.oasis.opendocument.text": ".odt",
    "application/vnd.oasis.opendocument.spreadsheet": ".ods",
    "application/vnd.oasis.opendocument.presentation": ".odp",
}
_OLE_BY_EXT = {
    ".doc": "application/msword",
    ".xls": "application/vnd.ms-excel",
    ".ppt": "application/vnd.ms-powerpoint",
}
_MAIL_HEADER = re.compile(
    rb"^(received|return-path|delivered-to|from|to|subject|date|message-id|mime-version"
    rb"|dkim-signature|arc-[a-z-]+|authentication-results|x-[a-z0-9-]+):",
    re.IGNORECASE | re.MULTILINE,
)

# Every type the vault converts, for the capture screen and the share menu.
WHOLE_FILE_MIMES: dict[str, str] = {
    **dict(_OOXML.values()),
    **_ODF,
    **{mime: ext for ext, mime in _OLE_BY_EXT.items()},
    "text/rtf": ".rtf",
    "message/rfc822": ".eml",
}
EXTENSIONS: dict[str, str] = {
    **{mime: ext for _, mime, ext in _PAGE_SIGNATURES},
    "image/webp": ".webp",
    "image/heic": ".heic",
    **WHOLE_FILE_MIMES,
}


def _page_type(head: bytes) -> FileType | None:
    for magic, mime, ext in _PAGE_SIGNATURES:
        if head.startswith(magic):
            return FileType(mime, ext)
    if head[0:4] == b"RIFF" and head[8:12] == b"WEBP":
        return FileType("image/webp", ".webp")
    if head[4:8] == b"ftyp" and head[8:12] in _HEIF_BRANDS:
        return FileType("image/heic", ".heic")
    return None


def _zip_type(path: Path) -> FileType | None:
    """Office Open XML (Word, Excel, PowerPoint) or OpenDocument; any other zip is refused."""
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if "mimetype" in names:
                declared = archive.read("mimetype").decode("ascii", "ignore").strip()
                if declared in _ODF:
                    return FileType(declared, _ODF[declared], whole=True)
            if "[Content_Types].xml" in names:
                for folder, (mime, ext) in _OOXML.items():
                    if any(name.startswith(folder) for name in names):
                        return FileType(mime, ext, whole=True)
    except (zipfile.BadZipFile, OSError):
        return None
    return None


def _looks_like_email(head: bytes) -> bool:
    """An RFC 822 message: several header lines before the first blank line."""
    headers = re.split(rb"\r?\n\r?\n", head, maxsplit=1)[0]
    return len(_MAIL_HEADER.findall(headers)) >= 3


def identify(path: Path, filename: str | None = None) -> FileType | None:
    """The type of a staged file, or None when Keeper cannot archive it."""
    with path.open("rb") as handle:
        head = handle.read(1 << 16)
    if found := _page_type(head):
        return found
    if head.startswith(_ZIP):
        return _zip_type(path)
    if head.startswith(_OLE):
        ext = Path(filename or "").suffix.lower()
        return FileType(_OLE_BY_EXT[ext], ext, whole=True) if ext in _OLE_BY_EXT else None
    if head.lstrip().startswith(b"{\\rtf"):
        return FileType("text/rtf", ".rtf", whole=True)
    if _looks_like_email(head):
        return FileType("message/rfc822", ".eml", whole=True)
    return None


def sniff(head: bytes) -> tuple[str, str] | None:
    """(mime, extension) for a photo or PDF from its first bytes."""
    found = _page_type(head)
    return (found.mime, found.ext) if found else None


# What the capture screen's file picker and the Android Share menu offer: photos, PDFs and every
# whole-file type, by MIME type and by extension (some apps share with a generic type).
ACCEPT: tuple[str, ...] = (
    "image/*",
    "application/pdf",
    ".pdf",
    ".jpg",
    ".jpeg",
    ".png",
    ".heic",
    ".webp",
    *WHOLE_FILE_MIMES,
    *dict.fromkeys(WHOLE_FILE_MIMES.values()),
)

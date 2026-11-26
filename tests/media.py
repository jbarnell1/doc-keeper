"""Small real media files for tests (generated, so nothing binary is committed)."""

from __future__ import annotations

import io

from PIL import Image, ImageDraw
from pypdf import PdfWriter


def jpeg(text: str = "page", size: tuple[int, int] = (400, 520)) -> bytes:
    img = Image.new("RGB", size, "white")
    ImageDraw.Draw(img).text((20, 20), text, fill="black")
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return out.getvalue()


def png_with_alpha() -> bytes:
    img = Image.new("RGBA", (300, 300), (255, 255, 255, 0))
    ImageDraw.Draw(img).rectangle((50, 50, 250, 250), fill=(20, 20, 20, 255))
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def webp() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (200, 260), "white").save(out, "WEBP")
    return out.getvalue()


def pdf(pages: int = 1) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=612, height=792)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def pdf_with_text(pages: list[str], width: int = 90) -> bytes:
    """A born-digital PDF with real text on each page (wrapped lines), for page-text tests."""
    import textwrap

    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    font = writer._add_object(
        DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
    )
    for text in pages:
        page = writer.add_blank_page(width=612, height=792)
        lines = " T* ".join(f"({line}) Tj" for line in textwrap.wrap(text, width))
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 9 Tf 11 TL 36 760 Td {lines} ET".encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def office(kind: str = "docx", text: str = "Policy number HO-554-221") -> bytes:
    """A minimal Office Open XML (docx, xlsx, pptx) or OpenDocument (odt) file."""
    import zipfile

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        if kind == "odt":
            z.writestr("mimetype", "application/vnd.oasis.opendocument.text")
            z.writestr("content.xml", f"<office:document-content>{text}</office:document-content>")
        else:
            folder = {"docx": "word", "xlsx": "xl", "pptx": "ppt"}[kind]
            z.writestr("[Content_Types].xml", "<Types/>")
            z.writestr(f"{folder}/document.xml", f"<doc>{text}</doc>")
    return out.getvalue()


def eml(subject: str = "Your policy documents") -> bytes:
    headers = [
        "Received: from mail.example.com",
        "From: Insurer <docs@example.com>",
        "To: me@example.com",
        f"Subject: {subject}",
        "Date: Tue, 6 Oct 2026 09:00:00 -0500",
        "MIME-Version: 1.0",
        "Content-Type: text/plain",
    ]
    return ("\r\n".join(headers) + "\r\n\r\nYour renewal is attached.\r\n").encode()

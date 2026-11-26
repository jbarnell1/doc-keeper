"""Barcodes on document pages (zxing-cpp): AAMVA PDF417 on licenses, QR codes elsewhere."""

from __future__ import annotations

from dataclasses import dataclass

import zxingcpp
from PIL import Image, ImageOps

from doc_keeper.vision import aamva
from doc_keeper.vision.aamva import AamvaRecord

_FORMATS = zxingcpp.BarcodeFormat.PDF417 | zxingcpp.BarcodeFormat.QRCode


@dataclass(frozen=True)
class Barcode:
    format: str
    text: str


def read(image: Image.Image) -> list[Barcode]:
    """Decode barcodes, retrying on a grayscale, contrast-stretched copy for phone photos."""
    for candidate in (image, ImageOps.autocontrast(image.convert("L"))):
        # Plain mode keeps control characters (AAMVA uses LF/RS/CR as separators); the default
        # human-readable mode would turn them into "<LF>" placeholders.
        found = zxingcpp.read_barcodes(
            candidate, formats=_FORMATS, text_mode=zxingcpp.TextMode.Plain
        )
        if found:
            return [Barcode(str(b.format).split(".")[-1], b.text) for b in found if b.text]
    return []


def license_record(images: list[Image.Image]) -> AamvaRecord | None:
    for image in images:
        for barcode in read(image):
            if barcode.format.upper().startswith("PDF417"):
                record = aamva.parse(barcode.text)
                if record:
                    return record
    return None

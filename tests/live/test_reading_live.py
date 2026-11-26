"""Real-model evaluation on synthetic documents (fake vault, REAL Ollama on the GPU).

Opt-in: DK_LIVE_TESTS=1. Measures what matters: does the vision model read the key fields, and
does it copy a passport MRZ precisely enough for the check digits to pass?
"""

from __future__ import annotations

import io
import json
import os
import sqlite3
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from doc_keeper.config import Settings, get_settings
from doc_keeper.documents import repo
from doc_keeper.extract.enrich import read_document
from doc_keeper.llm.ollama import OllamaClient
from doc_keeper.services import Services
from tests.fakes import FakePaperless

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("DK_LIVE_TESTS") != "1", reason="set DK_LIVE_TESTS=1"),
]
FONTS = Path("/usr/share/fonts/truetype/dejavu")


def _font(size: int, mono: bool = False) -> ImageFont.FreeTypeFont:
    name = "DejaVuSansMono.ttf" if mono else "DejaVuSans.ttf"
    try:
        return ImageFont.truetype(str(FONTS / name), size)
    except OSError:
        pytest.skip("DejaVu fonts not installed")


def _page(lines: list[tuple[str, int, bool]], size: tuple[int, int]) -> bytes:
    img = Image.new("RGB", size, (250, 248, 242))
    draw = ImageDraw.Draw(img)
    y = 50
    for text, px, mono in lines:
        draw.text((60, y), text, fill=(20, 20, 20), font=_font(px, mono))
        y += int(px * 1.6)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=92)
    return out.getvalue()


@pytest.fixture
def live(conn: sqlite3.Connection) -> tuple[Services, FakePaperless]:
    vault = FakePaperless()
    real = Settings()
    svc = Services(
        settings=get_settings(),
        conn=conn,
        paperless=vault.client(),
        ollama=OllamaClient(real.ollama_url, keep_alive="2m"),
    )
    return svc, vault


def _read(live: tuple[Services, FakePaperless], image: bytes, tmp_path: Path) -> dict:
    svc, vault = live
    doc = vault.add_document(
        "IMG_0001", image, mime="image/jpeg", filename="IMG_0001.jpg", has_archive=True
    )
    read_document(svc, doc.id, tmp_path / f"w{doc.id}")
    row = repo.get(svc.conn, doc.id)
    facts = {f["key"]: (f["value"], f["source"]) for f in repo.fields(svc.conn, doc.id)}
    print(json.dumps({"row": row.__dict__, "facts": facts}, default=str, indent=1))
    return {"row": row, "facts": facts}


def test_passport_mrz_is_copied_exactly(live, tmp_path: Path) -> None:
    image = _page(
        [
            ("PASSPORT   PASSEPORT", 44, False),
            ("UTOPIA", 34, False),
            ("Surname: ERIKSSON", 30, False),
            ("Given names: ANNA MARIA", 30, False),
            ("Date of birth: 12 AUG 1974     Date of expiry: 15 APR 2012", 26, False),
            ("", 30, False),
            ("P<UTOERIKSSON<<ANNA<MARIA<<<<<<<<<<<<<<<<<<<", 30, True),
            ("L898902C36UTO7408122F1204159ZE184226B<<<<<10", 30, True),
        ],
        size=(1500, 700),
    )
    result = _read(live, image, tmp_path)
    assert result["row"].doc_type == "passport"
    assert result["facts"]["passport_number"] == ("L898902C3", "mrz")
    assert result["row"].expires_on == "2012-04-15"


def test_receipt_fields(live, tmp_path: Path) -> None:
    image = _page(
        [
            ("BEST BUY  #1407", 40, False),
            ("Anytown, OH 43001", 28, False),
            ("08/23/2026  6:41 PM", 28, False),
            ("", 20, False),
            ("LG 65in OLED TV  OLED65C5PUA", 28, False),
            ("  Serial: 123ABCD45678", 24, False),
            ("                         1,799.99", 28, False),
            ("Geek Squad Protection 4 yr        299.99", 28, False),
            ("", 20, False),
            ("SUBTOTAL  2,099.98", 28, False),
            ("TAX         157.50", 28, False),
            ("TOTAL     2,257.48", 34, False),
        ],
        size=(1100, 1100),
    )
    result = _read(live, image, tmp_path)
    row = result["row"]
    assert row.doc_type == "receipt" and row.amount_cents == 225748
    assert row.status == "ready", row.review_reason
    assert result["facts"]["document_date"][0] == "2026-08-23"


def test_insurance_card_fields(live, tmp_path: Path) -> None:
    image = _page(
        [
            ("Blue Cross Blue Shield", 40, False),
            ("", 16, False),
            ("Member: ALEX RIVERA", 30, False),
            ("Member ID: XZB123456789", 30, False),
            ("Group: 0012345", 30, False),
            ("Plan: PPO Blue 2026", 30, False),
            ("Effective: 01/01/2026", 30, False),
            ("Rx BIN 610014", 26, False),
        ],
        size=(1200, 700),
    )
    result = _read(live, image, tmp_path)
    assert result["row"].doc_type in ("insurance_card", "insurance_policy")
    assert any(value == "XZB123456789" for value, _source in result["facts"].values())

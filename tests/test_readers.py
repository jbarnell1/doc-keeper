"""Deterministic readers: AAMVA barcodes, MRZ, JSON repair, schema normalization."""

from __future__ import annotations

from datetime import date

import pytest
import zxingcpp
from PIL import Image

from doc_keeper.extract.schema import Extraction, normalize_date
from doc_keeper.llm.jsonparse import extract_json
from doc_keeper.vision import aamva, codes, mrz

AAMVA_SAMPLE = (
    "@\n\x1e\rANSI 636020090002DL00410278ZK03190024DLDAQK12-345-678\nDCSRIVERA\nDDEN\n"
    "DACALEX\nDDFN\nDADQ\nDDGN\nDCAC\nDCBNONE\nDCDNONE\nDBD03152022\nDBB03211988\n"
    "DBA03212028\nDBC1\nDAU071 IN\nDAG123 MAIN ST\nDAIANYTOWN\nDAJOH\nDAK430010000  \n"
    "DCF1234567890\nDCGUSA\nDDAF\nDDB12102021\n\r"
)


def test_aamva_parses_us_license() -> None:
    record = aamva.parse(AAMVA_SAMPLE)
    assert record.document == "DL" and record.number == "K12-345-678"
    assert record.full_name == "Alex Q Rivera"
    assert record.birth_date == date(1988, 3, 21)
    assert record.expiry_date == date(2028, 3, 21)
    assert record.issue_date == date(2022, 3, 15)
    assert (record.sex, record.state, record.postal_code) == ("M", "OH", "43001")


def test_aamva_canadian_dates_are_year_first() -> None:
    text = "@\n\x1e\rANSI 636012080002DL00410200DLDAQ1234\nDCSDOE\nDACJANE\nDBA20290131\nDCGCAN\n\r"
    assert aamva.parse(text).expiry_date == date(2029, 1, 31)


def test_aamva_rejects_other_barcodes() -> None:
    assert aamva.parse("https://example.com/warranty/register") is None


def test_license_barcode_is_read_from_an_image() -> None:
    barcode = zxingcpp.create_barcode(AAMVA_SAMPLE, zxingcpp.BarcodeFormat.PDF417)
    image = Image.fromarray(zxingcpp.write_barcode_to_image(barcode, scale=3)).convert("RGB")
    canvas = Image.new("RGB", (image.width + 200, image.height + 300), "white")
    canvas.paste(image, (100, 150))
    record = codes.license_record([canvas])
    assert record is not None and record.number == "K12-345-678"


# ICAO Doc 9303 specimen documents (Anna Maria Eriksson, Utopia).
TD3 = [
    "P<UTOERIKSSON<<ANNA<MARIA<<<<<<<<<<<<<<<<<<<",
    "L898902C36UTO7408122F1204159ZE184226B<<<<<10",
]
TD1 = [
    "I<UTOD231458907<<<<<<<<<<<<<<<",
    "7408122F1204159UTO<<<<<<<<<<<6",
    "ERIKSSON<<ANNA<MARIA<<<<<<<<<<",
]


def test_mrz_passport_specimen() -> None:
    record = mrz.find(["random header text", *TD3], today=date(2026, 10, 4))
    assert record.kind == "TD3" and record.number == "L898902C3" and record.valid_composite
    assert record.full_name == "Anna Maria Eriksson"
    assert record.birth_date == date(1974, 8, 12) and record.expiry_date == date(2012, 4, 15)
    assert record.sex == "F" and record.nationality == "UTO"


def test_mrz_id_card_specimen() -> None:
    record = mrz.find(TD1, today=date(2026, 10, 4))
    assert record.kind == "TD1" and record.number == "D23145890" and record.valid_composite


def test_mrz_repairs_ocr_confusions_only_when_check_digit_agrees() -> None:
    misread = [TD3[0], TD3[1].replace("L898902C3", "L8989O2C3")]  # zero read as letter O
    assert mrz.find(misread).number == "L898902C3"
    wrong = [TD3[0], TD3[1].replace("L898902C3", "L898912C3")]  # a real digit error
    assert mrz.find(wrong) is None


def test_mrz_tolerates_spaces_and_lowercase() -> None:
    spaced = [line.lower().replace("<<", "< <") for line in TD3]
    assert mrz.find(spaced) is not None


@pytest.mark.parametrize(
    "reply",
    [
        '```json\n{"a": 1}\n```',
        'Here are the fields:\n{"a": 1}\nHope that helps',
        '{"a": 1,}',
        '{"a": 1, "note": "braces } inside { strings"}',
    ],
)
def test_json_is_found_in_model_replies(reply: str) -> None:
    assert extract_json(reply)["a"] == 1


def test_no_json_raises() -> None:
    with pytest.raises(ValueError):
        extract_json("I could not read this document.")


def test_schema_normalizes_model_output() -> None:
    parsed = Extraction.model_validate(
        {
            "doc_type": "Driver's License",
            "title": "License",
            "issuer": "  ",
            "expires_on": "03/21/2028",
            "issued_on": "March 15, 2022",
            "document_date": "soon",
            "total": {"value": "", "currency": ""},
            "warranty": {"term_months": None, "until": None},
            "identifiers": [{"kind": "license_number", "value": "K12"}, "junk"],
            "people": ["Alex Rivera", "", None],
            "confidence": 7,
        }
    )
    assert parsed.doc_type == "drivers_license" and parsed.issuer is None
    assert (parsed.expires_on, parsed.issued_on, parsed.document_date) == (
        "2028-03-21",
        "2022-03-15",
        None,
    )
    assert parsed.total is None and parsed.warranty is None
    assert [i.value for i in parsed.identifiers] == ["K12"]
    assert parsed.people == ["Alex Rivera"] and parsed.confidence == 1.0


def test_normalize_date_rejects_nonsense() -> None:
    assert normalize_date("Sept 12, 2026") == "2026-09-12"
    assert normalize_date("13/45/2026") is None
    assert normalize_date(None) is None

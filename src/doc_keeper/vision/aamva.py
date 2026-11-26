"""Parse the AAMVA PDF417 barcode on the back of US/Canadian driver's licenses and ID cards.

The barcode text is a header ("@\\n\\x1e\\rANSI " + issuer id + versions + subfile table) then a
"DL" or "ID" subfile of elements, one per line, each a 3-letter code and a value (DAQ = license
number, DBA = expiry, ...). Element codes are from the AAMVA DL/ID Card Design Standard (2020).
Dates are MMDDCCYY in the US and CCYYMMDD in Canada. Written from the standard; test vectors
follow the public sample in the spec annex.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

_ELEMENT = re.compile(r"^(D[A-Z]{2})(.*)$")
_SUBFILE_START = re.compile(r"(?:DL|ID)(D[A-Z]{2}.*)$")


@dataclass(frozen=True)
class AamvaRecord:
    document: str  # "DL" or "ID"
    number: str | None
    family_name: str | None
    given_name: str | None
    middle_name: str | None
    birth_date: date | None
    issue_date: date | None
    expiry_date: date | None
    sex: str | None
    street: str | None
    city: str | None
    state: str | None
    postal_code: str | None
    country: str | None
    raw: dict[str, str]

    @property
    def full_name(self) -> str:
        return " ".join(
            p.title() for p in (self.given_name, self.middle_name, self.family_name) if p
        )


def _elements(text: str) -> tuple[str, dict[str, str]]:
    document = "ID" if "\nID" in text[:200] or text.lstrip("@\n\x1e\r ").startswith("ID") else "DL"
    found: dict[str, str] = {}
    for raw_line in re.split(r"[\r\n\x1e]+", text):
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("ANSI") or line.startswith("AAMVA"):
            match = _SUBFILE_START.search(line)
            if not match:
                continue
            document = line[match.start() : match.start() + 2]
            line = match.group(1)
        elif line[:2] in ("DL", "ID") and _ELEMENT.match(line[2:]):
            document = line[:2]
            line = line[2:]
        element = _ELEMENT.match(line)
        if element and element.group(1) not in found:
            found[element.group(1)] = element.group(2).strip()
    return document, found


def _date(value: str | None, country: str | None) -> date | None:
    if not value or not re.fullmatch(r"\d{8}", value):
        return None
    orders = ("ymd", "mdy") if country == "CAN" else ("mdy", "ymd")
    for order in orders:
        try:
            if order == "mdy":
                return date(int(value[4:]), int(value[:2]), int(value[2:4]))
            return date(int(value[:4]), int(value[4:6]), int(value[6:]))
        except ValueError:
            continue
    return None


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip().rstrip(",")
    return None if value in ("", "NONE", "unavl", "UNAVL") else value


def parse(text: str) -> AamvaRecord | None:
    """Parse barcode text. Returns None if it is not an AAMVA DL/ID payload."""
    if "ANSI" not in text[:40] and "AAMVA" not in text[:40] and "DAQ" not in text:
        return None
    document, el = _elements(text)
    if "DAQ" not in el and "DCS" not in el:
        return None
    country = _clean(el.get("DCG")) or "USA"
    sex = {"1": "M", "2": "F", "9": None}.get(el.get("DBC", ""), _clean(el.get("DBC")))
    postal = _clean(el.get("DAK"))
    return AamvaRecord(
        document=document,
        number=_clean(el.get("DAQ")),
        family_name=_clean(el.get("DCS")),
        given_name=_clean(el.get("DAC") or el.get("DCT")),
        middle_name=_clean(el.get("DAD")),
        birth_date=_date(el.get("DBB"), country),
        issue_date=_date(el.get("DBD"), country),
        expiry_date=_date(el.get("DBA"), country),
        sex=sex,
        street=_clean(el.get("DAG")),
        city=_clean(el.get("DAI")),
        state=_clean(el.get("DAJ")),
        postal_code=postal[:5] if postal and country == "USA" else postal,
        country=country,
        raw=el,
    )

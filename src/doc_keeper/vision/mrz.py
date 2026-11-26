"""Read and verify machine-readable zones (ICAO Doc 9303) on passports (TD3) and ID cards (TD1).

Every important field carries a check digit (weights 7-3-1), so a read is either provably right or
rejected. Common OCR confusions (O/0, I/1, B/8, S/5, Z/2, G/6) in numeric positions are repaired
only when the repair makes the check digit pass. Written from the ICAO specification.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from itertools import product

_WEIGHTS = (7, 3, 1)
_TO_DIGIT = {
    "O": "0",
    "Q": "0",
    "D": "0",
    "I": "1",
    "L": "1",
    "Z": "2",
    "S": "5",
    "G": "6",
    "B": "8",
    "T": "7",
}
_LINE = re.compile(r"^[A-Z0-9<]+$")


def _value(char: str) -> int:
    if char.isdigit():
        return int(char)
    if char == "<":
        return 0
    return ord(char) - 55  # A=10 ... Z=35


def check_digit(field: str) -> str:
    return str(sum(_value(c) * _WEIGHTS[i % 3] for i, c in enumerate(field)) % 10)


def _repair_numeric(field: str, check: str, max_fixes: int = 3) -> str | None:
    """Return the field (possibly repaired) whose check digit matches, or None."""
    check = _TO_DIGIT.get(check, check)
    if check_digit(field) == check:
        return field
    spots = [i for i, c in enumerate(field) if c in _TO_DIGIT]
    if not spots or len(spots) > max_fixes:
        return None
    for choice in product((False, True), repeat=len(spots)):
        chars = list(field)
        for flip, spot in zip(choice, spots, strict=True):
            if flip:
                chars[spot] = _TO_DIGIT[chars[spot]]
        candidate = "".join(chars)
        if check_digit(candidate) == check:
            return candidate
    return None


def _yymmdd(value: str, *, expiry: bool, today: date) -> date | None:
    if not re.fullmatch(r"\d{6}", value):
        return None
    yy, mm, dd = int(value[:2]), int(value[2:4]), int(value[4:])
    century = 2000 if expiry or yy <= today.year % 100 else 1900
    try:
        return date(century + yy, mm, dd)
    except ValueError:
        return None


def normalize(line: str) -> str:
    cleaned = (
        line.upper().replace(" ", "").replace("«", "<").replace("‹", "<").replace("K<<", "<<<")
    )
    return cleaned if _LINE.match(cleaned) else ""


@dataclass(frozen=True)
class MrzRecord:
    kind: str  # "TD3" passport or "TD1" ID card
    document_code: str
    issuer: str
    number: str
    family_name: str
    given_names: str
    nationality: str
    birth_date: date | None
    sex: str | None
    expiry_date: date | None
    valid_composite: bool

    @property
    def full_name(self) -> str:
        return f"{self.given_names} {self.family_name}".strip().title()


def _names(field: str) -> tuple[str, str]:
    family, _, given = field.partition("<<")
    return family.replace("<", " ").strip(), given.replace("<", " ").strip()


def _sex(char: str) -> str | None:
    return char if char in ("M", "F") else None


def parse_td3(line1: str, line2: str, today: date | None = None) -> MrzRecord | None:
    today = today or date.today()
    if len(line1) != 44 or len(line2) != 44 or not line1.startswith("P"):
        return None
    number = _repair_numeric(line2[0:9], line2[9]) or None
    birth = _repair_numeric(line2[13:19], line2[19])
    expiry = _repair_numeric(line2[21:27], line2[27])
    if number is None or birth is None or expiry is None:
        return None
    composite_src = number + line2[9] + line2[13:20] + line2[21:43]
    family, given = _names(line1[5:44])
    return MrzRecord(
        "TD3",
        line1[0:2].replace("<", ""),
        line1[2:5].replace("<", ""),
        number.replace("<", ""),
        family,
        given,
        line2[10:13].replace("<", ""),
        _yymmdd(birth, expiry=False, today=today),
        _sex(line2[20]),
        _yymmdd(expiry, expiry=True, today=today),
        check_digit(composite_src) == line2[43],
    )


def parse_td1(line1: str, line2: str, line3: str, today: date | None = None) -> MrzRecord | None:
    today = today or date.today()
    if not (len(line1) == len(line2) == len(line3) == 30):
        return None
    number = _repair_numeric(line1[5:14], line1[14])
    birth = _repair_numeric(line2[0:6], line2[6])
    expiry = _repair_numeric(line2[8:14], line2[14])
    if number is None or birth is None or expiry is None:
        return None
    composite_src = line1[5:30] + line2[0:7] + line2[8:15] + line2[18:29]
    family, given = _names(line3)
    return MrzRecord(
        "TD1",
        line1[0:2].replace("<", ""),
        line1[2:5].replace("<", ""),
        number.replace("<", ""),
        family,
        given,
        line2[15:18].replace("<", ""),
        _yymmdd(birth, expiry=False, today=today),
        _sex(line2[7]),
        _yymmdd(expiry, expiry=True, today=today),
        check_digit(composite_src) == line2[29],
    )


def find(lines: list[str], today: date | None = None) -> MrzRecord | None:
    """Find and parse an MRZ among text lines (OCR output or a model's transcription)."""
    clean = [n for n in (normalize(line) for line in lines) if len(n) >= 28]
    for i in range(len(clean) - 1):
        if len(clean[i]) >= 43 and len(clean[i + 1]) >= 43:
            record = parse_td3(
                clean[i][:44].ljust(44, "<"), clean[i + 1][:44].ljust(44, "<"), today
            )
            if record:
                return record
    for i in range(len(clean) - 2):
        if all(29 <= len(clean[i + k]) <= 31 for k in range(3)):
            record = parse_td1(*(clean[i + k][:30].ljust(30, "<") for k in range(3)), today=today)
            if record:
                return record
    return None

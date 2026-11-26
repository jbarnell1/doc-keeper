"""Money is stored as integer cents. One parser and one formatter for the whole app."""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

_NOT_NUMBER = re.compile(r"[^0-9.\-]")


def parse_cents(value: object) -> int | None:
    """'$1,799.99' / '1799.99' / 1799.99 -> 179999. Empty or invalid -> None."""
    if value is None:
        return None
    text = str(value) if isinstance(value, int | float) else _NOT_NUMBER.sub("", str(value))
    if text in ("", "-", ".", "-."):
        return None
    try:
        amount = Decimal(text).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None
    return int(amount * 100)


def to_cents(value: object) -> int | None:
    """Model input: an int is already cents (code); text or a float is dollars (forms)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return parse_cents(value)


def fmt(cents: int | None, currency: str = "USD") -> str:
    if cents is None:
        return ""
    sign = "-" if cents < 0 else ""
    dollars = f"{abs(cents) / 100:,.2f}"
    return f"{sign}${dollars}" if currency.upper() == "USD" else f"{sign}{dollars} {currency}"

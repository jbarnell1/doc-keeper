"""Lenient JSON extraction from model replies (ADR-004).

Local models wrap JSON in ```json fences, add a sentence before it, or leave a trailing comma.
This returns the first complete top-level JSON object and nothing else.
"""

from __future__ import annotations

import json
import re
from typing import Any

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_TRAILING_COMMA = re.compile(r",\s*([}\]])")


def _first_object(text: str) -> str | None:
    """The first balanced {...} span, respecting strings and escapes."""
    start = text.find("{")
    while start != -1:
        depth, in_string, escaped = 0, False, False
        for index in range(start, len(text)):
            char = text[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
            elif char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return text[start : index + 1]
        start = text.find("{", start + 1)
    return None


def extract_json(reply: str) -> dict[str, Any]:
    """Parse the JSON object in a model reply. Raises ValueError if there is none."""
    candidates = [m.group(1) for m in _FENCE.finditer(reply)] + [reply]
    for candidate in candidates:
        span = _first_object(candidate)
        if span is None:
            continue
        for attempt in (span, _TRAILING_COMMA.sub(r"\1", span)):
            try:
                value = json.loads(attempt)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                return value
    raise ValueError("no JSON object found in model reply")

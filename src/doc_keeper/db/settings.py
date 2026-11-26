"""Owner-tunable settings, editable from the Settings page without a restart.

The registry is the single list of knobs: key, type (taken from the default), bounds, and help
text. Readers call ``get`` at use time, so a change made in the web process is seen by the worker
on its next job. Unknown keys are rejected rather than silently stored.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

Value = int | float | str | bool


@dataclass(frozen=True)
class Tunable:
    key: str
    default: Value
    label: str
    help: str
    group: str
    minimum: float | None = None
    maximum: float | None = None
    choices: tuple[str, ...] = ()
    unit: str = ""

    def coerce(self, raw: object) -> Value:
        """Convert a stored or submitted value to this knob's type, clamped to its bounds."""
        kind = type(self.default)
        if kind is bool:
            value: Value = str(raw).strip().lower() in {"1", "true", "on", "yes"}
        elif kind is int:
            value = int(float(str(raw)))
        elif kind is float:
            value = float(str(raw))
        else:
            value = str(raw).strip()
            if self.choices and value not in self.choices:
                raise ValueError(f"{self.key}: {value!r} is not one of {self.choices}")
        if isinstance(value, int | float) and not isinstance(value, bool):
            if self.minimum is not None:
                value = max(value, kind(self.minimum))
            if self.maximum is not None:
                value = min(value, kind(self.maximum))
        return value


_TUNABLES = (
    Tunable(
        "vision_model",
        "qwen3.5:9b",
        "Reading model",
        "Ollama model that reads document photos.",
        "AI",
    ),
    Tunable(
        "ask_quick_model",
        "qwen3.5:9b",
        "Ask: quick model",
        "Answers everyday questions on the Ask page (ADR-048).",
        "AI",
    ),
    Tunable(
        "ask_deep_model",
        "qwen3.6:35b",
        "Ask: deep model",
        "Answers questions that need more thought. Slower, and fills the GPU.",
        "AI",
    ),
    Tunable(
        "ask_router_model",
        "qwen3.5:9b",
        "Ask: router model",
        "Picks quick or deep for each question. The quick model routes best (ADR-048).",
        "AI",
    ),
    Tunable(
        "ask_sees_pages",
        True,
        "Ask looks at pages",
        "Show the model the manual or document page it quotes, so it can read diagrams."
        " Adds a few seconds.",
        "AI",
    ),
    Tunable(
        "model_keep_alive_min",
        3,
        "Keep model loaded",
        "Minutes a model stays in GPU memory after use.",
        "AI",
        0,
        60,
        unit="min",
    ),
    Tunable(
        "gpu_util_max",
        40,
        "GPU busy above",
        "Reading waits while GPU use is above this (games, Listener).",
        "AI",
        5,
        100,
        unit="%",
    ),
    Tunable(
        "gpu_free_min_mib",
        2048,
        "Minimum free GPU memory",
        "Reading waits while less than this is free and our model is not loaded.",
        "AI",
        0,
        12288,
        unit="MiB",
    ),
    Tunable(
        "review_confidence",
        0.75,
        "Ask me below",
        "Documents read with less confidence than this go to the review list.",
        "Reading",
        0.0,
        1.0,
    ),
    Tunable(
        "replace_ocr_text",
        True,
        "Replace weak OCR text",
        "Use the model's transcription when the vault's OCR of a photo is poor.",
        "Reading",
    ),
    Tunable(
        "sync_interval_min",
        2,
        "Check the vault every",
        "How often Keeper looks for new or edited documents.",
        "Vault",
        1,
        60,
        unit="min",
    ),
    Tunable(
        "reminder_lead_days",
        30,
        "Remind me ahead",
        "Days before an expiry or renewal it appears as coming up.",
        "Reminders",
        1,
        365,
        unit="days",
    ),
    Tunable(
        "digest_weekday",
        "sun",
        "Weekly email day",
        "Day the weekly digest is sent.",
        "Reminders",
        choices=("mon", "tue", "wed", "thu", "fri", "sat", "sun"),
    ),
    Tunable(
        "digest_hour", 8, "Weekly email hour", "Local hour the digest is sent.", "Reminders", 0, 23
    ),
    Tunable(
        "email_enabled", True, "Send email", "Weekly digest and urgent reminders.", "Reminders"
    ),
)

REGISTRY: dict[str, Tunable] = {t.key: t for t in _TUNABLES}


def _spec(key: str) -> Tunable:
    try:
        return REGISTRY[key]
    except KeyError:
        raise KeyError(f"unknown setting {key!r}") from None


def get(conn: sqlite3.Connection, key: str) -> Value:
    spec = _spec(key)
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return spec.default
    try:
        return spec.coerce(row[0])
    except (ValueError, TypeError):
        return spec.default


def set_value(conn: sqlite3.Connection, key: str, raw: object) -> Value:
    """Store a value (coerced and clamped). Storing the default clears the override."""
    spec = _spec(key)
    value = spec.coerce(raw)
    if value == spec.default:
        conn.execute("DELETE FROM settings WHERE key = ?", (key,))
    else:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE"
            " SET value = excluded.value, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')",
            (key, str(value)),
        )
    return value


def reset(conn: sqlite3.Connection, key: str) -> None:
    _spec(key)
    conn.execute("DELETE FROM settings WHERE key = ?", (key,))


def snapshot(conn: sqlite3.Connection) -> dict[str, Value]:
    return {key: get(conn, key) for key in REGISTRY}

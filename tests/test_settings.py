from __future__ import annotations

import sqlite3

import pytest

from doc_keeper.db import settings


def test_defaults_until_overridden(conn: sqlite3.Connection) -> None:
    assert settings.get(conn, "gpu_util_max") == 40
    assert settings.set_value(conn, "gpu_util_max", "55") == 55
    assert settings.get(conn, "gpu_util_max") == 55


def test_values_are_clamped_and_typed(conn: sqlite3.Connection) -> None:
    assert settings.set_value(conn, "gpu_util_max", 500) == 100
    assert settings.set_value(conn, "review_confidence", "-3") == 0.0
    assert settings.set_value(conn, "email_enabled", "off") is False
    assert settings.get(conn, "email_enabled") is False


def test_setting_the_default_clears_the_override(conn: sqlite3.Connection) -> None:
    settings.set_value(conn, "digest_hour", 9)
    settings.set_value(conn, "digest_hour", 8)
    assert conn.execute("SELECT count(*) FROM settings").fetchone()[0] == 0


def test_choices_and_unknown_keys_are_rejected(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValueError):
        settings.set_value(conn, "digest_weekday", "someday")
    with pytest.raises(KeyError):
        settings.get(conn, "no_such_knob")


def test_corrupt_stored_value_falls_back_to_default(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO settings (key, value) VALUES ('digest_hour', 'noon')")
    assert settings.get(conn, "digest_hour") == 8


def test_friendly_times_read_in_local_time() -> None:
    from datetime import date

    from doc_keeper.clock import friendly

    today = date(2026, 10, 4)
    assert friendly("2026-10-04T20:51:00.000Z", today=today) == "Today 3:51 PM"
    assert friendly("2026-10-03T14:02:00.000Z", today=today) == "Yesterday 9:02 AM"
    assert friendly("2026-09-12T21:10:00.000Z", today=today) == "Sep 12, 4:10 PM"
    assert friendly("2025-09-12T21:10:00.000Z", today=today) == "Sep 12, 2025"
    assert friendly(None) == ""

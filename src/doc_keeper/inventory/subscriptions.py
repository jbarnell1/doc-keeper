"""Plans: insurance policies, subscriptions, memberships, utilities, loans and accounts.

Renewal dates roll forward automatically for plans that auto-renew, so "renews on" is always the
next renewal. Bank and card account numbers are stored as the last four digits only; policy and
member numbers are kept whole (the owner needs them for claims).
"""

from __future__ import annotations

import calendar
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from doc_keeper import money
from doc_keeper.clock import iso_now, local_today
from doc_keeper.extract.schema import normalize_date

KINDS = {
    "insurance": "Insurance",
    "subscription": "Subscription",
    "membership": "Membership",
    "utility": "Utility",
    "loan": "Loan",
    "account": "Account",
    "other": "Other",
}
PERIODS = {
    "weekly": "Weekly",
    "monthly": "Monthly",
    "quarterly": "Every 3 months",
    "semiannual": "Every 6 months",
    "yearly": "Yearly",
    "one_time": "One time",
}
_MONTHS = {"monthly": 1, "quarterly": 3, "semiannual": 6, "yearly": 12}
_PER_YEAR = {"weekly": 52, "monthly": 12, "quarterly": 4, "semiannual": 2, "yearly": 1}
ROLES = {
    "policy": "Policy",
    "statement": "Statement",
    "contract": "Contract",
    "receipt": "Receipt",
    "other": "Other",
}
_MASK_KINDS = {"account", "loan", "utility"}


def _add_months(start: date, months: int) -> date:
    index = start.month - 1 + months
    year, month = start.year + index // 12, index % 12 + 1
    return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))


def mask(value: str | None) -> str | None:
    digits = re.sub(r"\D", "", value or "")
    return f"•••• {digits[-4:]}" if len(digits) >= 4 else value


class PlanInput(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str
    kind: str = "subscription"
    provider: str | None = None
    account_hint: str | None = None
    cost_cents: int | None = None
    period: str | None = "monthly"
    renews_on: str | None = None
    auto_renew: bool = True
    status: str = "active"
    item_id: int | None = None
    person_id: int | None = None
    notes: str | None = None

    @field_validator("*", mode="before")
    @classmethod
    def _blanks(cls, value: Any) -> Any:
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value

    @field_validator("cost_cents", mode="before")
    @classmethod
    def _money(cls, value: Any) -> int | None:
        return money.to_cents(value)

    @field_validator("renews_on", mode="after")
    @classmethod
    def _date(cls, value: str | None) -> str | None:
        return normalize_date(value)

    @field_validator("auto_renew", mode="before")
    @classmethod
    def _flag(cls, value: Any) -> bool:
        return str(value).lower() in ("1", "true", "on", "yes") if value is not None else False

    @model_validator(mode="after")
    def _check(self) -> PlanInput:
        if not self.name:
            raise ValueError("a name is required")
        if self.kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        if self.period is not None and self.period not in PERIODS:
            raise ValueError(f"period must be one of {', '.join(PERIODS)}")
        if self.status not in ("active", "cancelled", "expired"):
            raise ValueError("status must be active, cancelled or expired")
        if self.kind in _MASK_KINDS:
            self.account_hint = mask(self.account_hint)
        return self


@dataclass(frozen=True)
class Plan:
    id: int
    name: str
    kind: str
    provider: str | None
    account_hint: str | None
    cost_cents: int | None
    period: str | None
    renews_on: str | None
    auto_renew: bool
    status: str
    item_id: int | None
    person_id: int | None
    notes: str | None

    @property
    def yearly_cents(self) -> int | None:
        if self.cost_cents is None or self.period not in _PER_YEAR:
            return None
        return self.cost_cents * _PER_YEAR[self.period]

    def as_input(self) -> dict[str, Any]:
        data = dict(self.__dict__)
        data.pop("id")
        return data


_COLUMNS = (
    "name",
    "kind",
    "provider",
    "account_hint",
    "cost_cents",
    "period",
    "renews_on",
    "auto_renew",
    "status",
    "item_id",
    "person_id",
    "notes",
)


def _from_row(row: sqlite3.Row) -> Plan:
    return Plan(
        row["id"],
        *(row[c] for c in _COLUMNS[:7]),
        bool(row["auto_renew"]),
        *(row[c] for c in _COLUMNS[8:]),
    )


def create(conn: sqlite3.Connection, data: PlanInput) -> int:
    values = data.model_dump()
    cur = conn.execute(
        f"INSERT INTO subscriptions ({', '.join(_COLUMNS)})"  # noqa: S608 - fixed names
        f" VALUES ({', '.join('?' * len(_COLUMNS))})",
        [values[c] for c in _COLUMNS],
    )
    return int(cur.lastrowid or 0)


def update(conn: sqlite3.Connection, plan_id: int, data: PlanInput) -> None:
    values = data.model_dump()
    conn.execute(
        f"UPDATE subscriptions SET {', '.join(f'{c} = ?' for c in _COLUMNS)},"  # noqa: S608
        " updated_at = ? WHERE id = ?",
        (*[values[c] for c in _COLUMNS], iso_now(), plan_id),
    )


def get(conn: sqlite3.Connection, plan_id: int) -> Plan | None:
    row = conn.execute("SELECT * FROM subscriptions WHERE id = ?", (plan_id,)).fetchone()
    return _from_row(row) if row else None


def delete(conn: sqlite3.Connection, plan_id: int) -> None:
    conn.execute("DELETE FROM subscriptions WHERE id = ?", (plan_id,))


def list_plans(conn: sqlite3.Connection, *, status: str | None = "active") -> list[Plan]:
    rows = conn.execute(
        "SELECT * FROM subscriptions WHERE (? IS NULL OR status = ?)"
        " ORDER BY renews_on IS NULL, renews_on, name COLLATE NOCASE",
        (status, status),
    ).fetchall()
    return [_from_row(r) for r in rows]


def find(conn: sqlite3.Connection, *, provider: str | None, kind: str) -> Plan | None:
    if not provider:
        return None
    row = conn.execute(
        "SELECT * FROM subscriptions WHERE kind = ? AND provider = ? COLLATE NOCASE"
        " AND status = 'active' LIMIT 1",
        (kind, provider),
    ).fetchone()
    return _from_row(row) if row else None


def yearly_total(plans: list[Plan]) -> int:
    return sum(p.yearly_cents or 0 for p in plans if p.status == "active")


def roll_forward(conn: sqlite3.Connection, today: date | None = None) -> int:
    """Advance passed renewal dates of auto-renewing plans to the next one. Returns count."""
    today = today or local_today()
    rows = conn.execute(
        "SELECT id, renews_on, period FROM subscriptions WHERE status = 'active' AND auto_renew = 1"
        " AND renews_on IS NOT NULL AND renews_on < ? AND period IS NOT NULL"
        " AND period != 'one_time'",
        (today.isoformat(),),
    ).fetchall()
    for plan_id, renews_on, period in rows:
        anchor = date.fromisoformat(renews_on)
        when, step = anchor, 0
        while when < today:  # count from the anchor so a 31st stays the month end
            step += 1
            when = (
                anchor + timedelta(days=7 * step)
                if period == "weekly"
                else _add_months(anchor, _MONTHS.get(period, 12) * step)
            )
        conn.execute(
            "UPDATE subscriptions SET renews_on = ? WHERE id = ?", (when.isoformat(), plan_id)
        )
    return len(rows)


def link_document(conn: sqlite3.Connection, plan_id: int, paperless_id: int, role: str) -> None:
    if role not in ROLES:
        raise ValueError(f"unknown role {role!r}")
    conn.execute(
        "INSERT INTO documents (paperless_id) VALUES (?) ON CONFLICT DO NOTHING", (paperless_id,)
    )
    conn.execute(
        "INSERT INTO subscription_documents (subscription_id, paperless_id, role)"
        " VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
        (plan_id, paperless_id, role),
    )


def unlink_document(conn: sqlite3.Connection, plan_id: int, paperless_id: int, role: str) -> None:
    conn.execute(
        "DELETE FROM subscription_documents WHERE subscription_id = ? AND"
        " paperless_id = ? AND role = ?",
        (plan_id, paperless_id, role),
    )


def documents_for(conn: sqlite3.Connection, plan_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT d.paperless_id, d.title, d.doc_type, d.created_date, l.role"
        " FROM subscription_documents l JOIN documents d ON d.paperless_id = l.paperless_id"
        " WHERE l.subscription_id = ? AND d.status != 'deleted' ORDER BY d.created_date DESC",
        (plan_id,),
    ).fetchall()


def for_document(conn: sqlite3.Connection, paperless_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT s.id, s.name, s.kind, l.role FROM subscription_documents l"
        " JOIN subscriptions s ON s.id = l.subscription_id WHERE l.paperless_id = ?",
        (paperless_id,),
    ).fetchall()

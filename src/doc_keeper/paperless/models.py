"""Typed views of the Paperless-ngx REST API (v10) payloads Keeper uses.

Only fields Keeper reads are declared; unknown fields are ignored so a Paperless upgrade that adds
fields cannot break parsing.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

TaskState = Literal["pending", "started", "success", "failure", "revoked"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class CustomFieldValue(_Model):
    field: int
    value: Any = None


class Document(_Model):
    id: int
    title: str = ""
    content: str = ""
    created: str | None = None  # date (YYYY-MM-DD) in API v10
    modified: str | None = None
    added: str | None = None
    document_type: int | None = None
    correspondent: int | None = None
    tags: list[int] = Field(default_factory=list)
    custom_fields: list[CustomFieldValue] = Field(default_factory=list)
    page_count: int | None = None
    mime_type: str | None = None
    original_file_name: str | None = None

    def custom_value(self, field_id: int) -> Any:
        for cf in self.custom_fields:
            if cf.field == field_id:
                return cf.value
        return None


class Metadata(_Model):
    original_checksum: str
    original_size: int | None = None
    original_mime_type: str | None = None
    archive_checksum: str | None = None
    has_archive_version: bool = False


class Task(_Model):
    task_id: str
    status: TaskState
    result_data: dict[str, Any] | None = None
    related_document_ids: list[int] = Field(default_factory=list)

    @property
    def finished(self) -> bool:
        return self.status in ("success", "failure", "revoked")

    @property
    def document_id(self) -> int | None:
        data = self.result_data or {}
        if isinstance(data.get("document_id"), int):
            return data["document_id"]
        if self.status == "success" and self.related_document_ids:
            return self.related_document_ids[0]
        return None

    @property
    def duplicate_of(self) -> int | None:
        value = (self.result_data or {}).get("duplicate_of")
        return value if isinstance(value, int) else None

    @property
    def error(self) -> str | None:
        data = self.result_data or {}
        return data.get("error_message") or data.get("reason")


class Named(_Model):
    """Tag, document type or correspondent."""

    id: int
    name: str


class CustomField(_Model):
    id: int
    name: str
    data_type: str

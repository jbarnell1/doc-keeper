"""Paperless-ngx REST client (API v10). The only code in Keeper that speaks HTTP to Paperless.

Errors are split so callers can decide what to retry:
- ``PaperlessUnavailable``: connection refused, timeouts, 5xx. The vault is down or restarting;
  jobs should retry later.
- ``PaperlessError``: the request itself was rejected (4xx). Retrying will not help.
"""

from __future__ import annotations

import builtins
import json
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import httpx

from doc_keeper.paperless.models import CustomField, Document, Metadata, Named, Task

API_VERSION = 10
NamedKind = Literal["tags", "document_types", "correspondents"]
# Paperless MatchingModel.MATCH_NONE: Keeper assigns these itself, Paperless must not auto-match.
MATCH_NONE = 0


class PaperlessError(Exception):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class PaperlessUnavailable(PaperlessError):
    pass


class PaperlessClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = 30,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={
                "Authorization": f"Token {token}",
                "Accept": f"application/json; version={API_VERSION}",
            },
            timeout=timeout,
            transport=transport,
            follow_redirects=False,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> PaperlessClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- plumbing -----------------------------------------------------------------------------

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            response = self._http.request(method, path, **kwargs)
        except httpx.TransportError as exc:
            raise PaperlessUnavailable(f"{method} {path}: {exc}") from exc
        if response.status_code >= 500:
            raise PaperlessUnavailable(
                f"{method} {path}: HTTP {response.status_code}", response.status_code
            )
        if response.status_code >= 400:
            detail = response.text[:500]
            raise PaperlessError(
                f"{method} {path}: HTTP {response.status_code} {detail}", response.status_code
            )
        return response

    def _paginate(self, path: str, params: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
        page = 1
        while True:
            body = self._request("GET", path, params={**params, "page": page}).json()
            yield from body.get("results", [])
            if not body.get("next"):
                return
            page += 1

    # -- health -------------------------------------------------------------------------------

    def ping(self) -> bool:
        try:
            self._request("GET", "/api/documents/", params={"page_size": 1, "fields": "id"})
        except PaperlessError:
            return False
        return True

    # -- documents ----------------------------------------------------------------------------

    def upload(
        self,
        path: Path,
        *,
        filename: str,
        mime: str,
        title: str | None = None,
        created: str | None = None,
        document_type: int | None = None,
        correspondent: int | None = None,
        tags: Sequence[int] = (),
        custom_fields: Mapping[int, Any] | None = None,
    ) -> str:
        """Start consumption of a file; returns the Paperless task id."""
        # httpx sends a list value as repeated form fields, which is how Paperless takes tags.
        data: dict[str, str | list[str]] = {}
        if tags:
            data["tags"] = [str(t) for t in tags]
        for key, value in (
            ("title", title),
            ("created", created),
            ("document_type", document_type),
            ("correspondent", correspondent),
        ):
            if value is not None:
                data[key] = str(value)
        if custom_fields:
            data["custom_fields"] = json.dumps({str(k): v for k, v in custom_fields.items()})
        with path.open("rb") as handle:
            response = self._request(
                "POST",
                "/api/documents/post_document/",
                data=data,
                files={"document": (filename, handle, mime)},
                timeout=300,
            )
        task_id = response.json()
        if not isinstance(task_id, str):
            raise PaperlessError(f"unexpected upload response: {task_id!r}")
        return task_id

    def task(self, task_id: str) -> Task | None:
        body = self._request("GET", "/api/tasks/", params={"task_id": task_id}).json()
        results = body.get("results", body) if isinstance(body, dict) else body
        return Task.model_validate(results[0]) if results else None

    def document(self, doc_id: int) -> Document:
        return Document.model_validate(self._request("GET", f"/api/documents/{doc_id}/").json())

    def documents_modified_since(self, since_iso: str | None) -> Iterator[Document]:
        """All documents modified after ``since_iso`` (or all documents), oldest change first."""
        params: dict[str, Any] = {"ordering": "modified", "page_size": 100}
        if since_iso:
            params["modified__gt"] = since_iso
        for raw in self._paginate("/api/documents/", params):
            yield Document.model_validate(raw)

    def all_document_ids(self) -> builtins.list[int]:
        return [
            int(r["id"])
            for r in self._paginate(
                "/api/documents/", {"fields": "id", "page_size": 1000, "ordering": "id"}
            )
        ]

    def find_by_checksum(self, sha256: str) -> builtins.list[int]:
        body = self._request(
            "GET", "/api/documents/", params={"checksum__iexact": sha256, "fields": "id"}
        ).json()
        return [int(r["id"]) for r in body.get("results", [])]

    def metadata(self, doc_id: int) -> Metadata:
        return Metadata.model_validate(
            self._request("GET", f"/api/documents/{doc_id}/metadata/").json()
        )

    def download(self, doc_id: int, dest: Path, *, original: bool = True) -> Path:
        """Stream the original (or archive PDF) to ``dest``."""
        params = {"original": "true"} if original else {}
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self._http.stream(
                "GET", f"/api/documents/{doc_id}/download/", params=params, timeout=300
            ) as response:
                if response.status_code >= 400:
                    response.read()
                    raise (PaperlessUnavailable if response.status_code >= 500 else PaperlessError)(
                        f"download {doc_id}: HTTP {response.status_code}", response.status_code
                    )
                with dest.open("wb") as out:
                    for chunk in response.iter_bytes(1 << 16):
                        out.write(chunk)
        except httpx.TransportError as exc:
            raise PaperlessUnavailable(f"download {doc_id}: {exc}") from exc
        return dest

    def thumbnail(self, doc_id: int) -> tuple[bytes, str]:
        response = self._request("GET", f"/api/documents/{doc_id}/thumb/")
        return response.content, response.headers.get("content-type", "image/webp")

    def add_note(self, doc_id: int, text: str) -> None:
        self._request("POST", f"/api/documents/{doc_id}/notes/", json={"note": text})

    def update_document(self, doc_id: int, fields: Mapping[str, Any]) -> Document:
        return Document.model_validate(
            self._request("PATCH", f"/api/documents/{doc_id}/", json=dict(fields)).json()
        )

    # -- taxonomy -----------------------------------------------------------------------------

    def list_named(self, kind: NamedKind) -> builtins.list[Named]:
        return [
            Named.model_validate(r) for r in self._paginate(f"/api/{kind}/", {"page_size": 100})
        ]

    def create_named(self, kind: NamedKind, name: str, **extra: Any) -> Named:
        payload = {"name": name, "matching_algorithm": MATCH_NONE, **extra}
        return Named.model_validate(self._request("POST", f"/api/{kind}/", json=payload).json())

    def list_custom_fields(self) -> builtins.list[CustomField]:
        return [
            CustomField.model_validate(r)
            for r in self._paginate("/api/custom_fields/", {"page_size": 100})
        ]

    def create_custom_field(self, name: str, data_type: str) -> CustomField:
        return CustomField.model_validate(
            self._request(
                "POST", "/api/custom_fields/", json={"name": name, "data_type": data_type}
            ).json()
        )

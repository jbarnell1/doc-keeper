"""In-memory Paperless-ngx API used through the real PaperlessClient via httpx.MockTransport.

Implements only the endpoints Keeper calls, with Paperless's v10 response shapes, auth check,
pagination, duplicate rejection, 400 on duplicate names, and injectable 5xx failures.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from doc_keeper.paperless.client import PaperlessClient

TOKEN = "test-token"  # fake credential for the fake server


@dataclass
class FakeDoc:
    id: int
    title: str
    content: bytes
    mime: str
    filename: str
    modified: str
    created: str = "2026-10-04"
    text: str = ""
    document_type: int | None = None
    correspondent: int | None = None
    tags: list[int] = field(default_factory=list)
    custom_fields: list[dict[str, Any]] = field(default_factory=list)
    has_archive: bool = False
    archive: bytes | None = None  # the PDF Paperless made (Office and email files)

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.content).hexdigest()

    def as_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "content": self.text,
            "created": self.created,
            "modified": self.modified,
            "added": self.modified,
            "document_type": self.document_type,
            "correspondent": self.correspondent,
            "tags": list(self.tags),
            "custom_fields": list(self.custom_fields),
            "page_count": 1,
            "mime_type": self.mime,
            "original_file_name": self.filename,
        }


class FakePaperless:
    def __init__(self, *, auto_consume: bool = True) -> None:
        self.auto_consume = auto_consume
        self.docs: dict[int, FakeDoc] = {}
        self.tasks: dict[str, dict[str, Any]] = {}
        self.named: dict[str, dict[int, str]] = {
            "tags": {},
            "document_types": {},
            "correspondents": {},
        }
        self.custom_fields: dict[int, dict[str, Any]] = {}
        self.uploads: list[dict[str, Any]] = []
        self.notes: dict[int, list[str]] = {}
        self.fail_next: list[int] = []
        self._ids = iter(range(1, 10_000))
        self._clock = 0

    # -- helpers for tests --------------------------------------------------------------------

    def client(self) -> PaperlessClient:
        return PaperlessClient("http://paperless.test", TOKEN, transport=httpx.MockTransport(self))

    def _tick(self) -> str:
        self._clock += 1
        moment = datetime(2026, 10, 4, 12, tzinfo=UTC) + timedelta(seconds=self._clock)
        return moment.isoformat()

    def add_document(self, title: str, content: bytes = b"x", **kw: Any) -> FakeDoc:
        doc = FakeDoc(
            next(self._ids),
            title,
            content,
            kw.pop("mime", "application/pdf"),
            kw.pop("filename", f"{title}.pdf"),
            self._tick(),
            **kw,
        )
        self.docs[doc.id] = doc
        return doc

    def consume(self, task_id: str) -> None:
        task = self.tasks[task_id]
        upload = task["_upload"]
        sha = hashlib.sha256(upload["content"]).hexdigest()
        dup = next((d for d in self.docs.values() if d.checksum == sha), None)
        if dup is not None:
            task.update(
                status="failure",
                result_data={
                    "duplicate_of": dup.id,
                    "error_message": f"Not consuming {upload['filename']}: duplicate",
                },
            )
            return
        doc = self.add_document(
            upload["title"] or upload["filename"],
            upload["content"],
            mime=upload["mime"],
            filename=upload["filename"],
        )
        doc.tags = [int(t) for t in upload["tags"]]
        task.update(
            status="success", result_data={"document_id": doc.id}, related_document_ids=[doc.id]
        )

    # -- transport ----------------------------------------------------------------------------

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization") != f"Token {TOKEN}":
            return httpx.Response(401, json={"detail": "Invalid token."})
        if self.fail_next:
            return httpx.Response(self.fail_next.pop(0), text="boom")
        path, method = request.url.path, request.method
        params = dict(request.url.params)
        routes = [
            ("POST", r"/api/documents/post_document/", self._upload),
            ("GET", r"/api/documents/", self._list_docs),
            ("GET", r"/api/documents/(\d+)/", self._get_doc),
            ("PATCH", r"/api/documents/(\d+)/", self._patch_doc),
            ("GET", r"/api/documents/(\d+)/metadata/", self._metadata),
            ("GET", r"/api/documents/(\d+)/download/", self._download),
            ("GET", r"/api/documents/(\d+)/thumb/", self._thumb),
            ("POST", r"/api/documents/(\d+)/notes/", self._add_note),
            ("GET", r"/api/tasks/", self._tasks),
            ("GET", r"/api/custom_fields/", self._list_fields),
            ("POST", r"/api/custom_fields/", self._create_field),
            ("GET", r"/api/(tags|document_types|correspondents)/", self._list_named),
            ("POST", r"/api/(tags|document_types|correspondents)/", self._create_named),
        ]
        for verb, pattern, handler in routes:
            match = re.fullmatch(pattern, path)
            if verb == method and match:
                return handler(request, params, *match.groups())
        return httpx.Response(404, json={"detail": "Not found."})

    @staticmethod
    def _page(items: list[dict[str, Any]], params: dict[str, str]) -> httpx.Response:
        size = int(params.get("page_size", 25))
        page = int(params.get("page", 1))
        chunk = items[(page - 1) * size : page * size]
        nxt = "next" if page * size < len(items) else None
        return httpx.Response(200, json={"count": len(items), "next": nxt, "results": chunk})

    def _upload(self, request: httpx.Request, params: dict[str, str]) -> httpx.Response:
        body = request.read()
        boundary = request.headers["content-type"].split("boundary=")[1].encode()
        fields: dict[str, list[str]] = {}
        upload: dict[str, Any] = {}
        for part in body.split(b"--" + boundary):
            if b"\r\n\r\n" not in part:
                continue
            head, _, value = part.partition(b"\r\n\r\n")
            value = value.removesuffix(b"\r\n")
            name = re.search(rb'name="([^"]+)"', head).group(1).decode()
            if name == "document":
                upload["filename"] = re.search(rb'filename="([^"]+)"', head).group(1).decode()
                upload["mime"] = re.search(rb"Content-Type: (\S+)", head).group(1).decode()
                upload["content"] = value
            else:
                fields.setdefault(name, []).append(value.decode())
        upload["title"] = (fields.get("title") or [None])[0]
        upload["tags"] = fields.get("tags", [])
        upload["custom_fields"] = (
            json.loads(fields["custom_fields"][0]) if "custom_fields" in fields else None
        )
        self.uploads.append(upload)
        task_id = str(uuid.uuid4())
        self.tasks[task_id] = {
            "task_id": task_id,
            "status": "pending",
            "result_data": None,
            "related_document_ids": [],
            "_upload": upload,
        }
        if self.auto_consume:
            self.consume(task_id)
        return httpx.Response(200, json=task_id)

    def _tasks(self, request: httpx.Request, params: dict[str, str]) -> httpx.Response:
        task = self.tasks.get(params.get("task_id", ""))
        public = [{k: v for k, v in task.items() if not k.startswith("_")}] if task else []
        return self._page(public, params)

    def _list_docs(self, request: httpx.Request, params: dict[str, str]) -> httpx.Response:
        docs = sorted(self.docs.values(), key=lambda d: d.modified)
        if "modified__gt" in params:
            docs = [d for d in docs if d.modified > params["modified__gt"]]
        if "checksum__iexact" in params:
            docs = [d for d in docs if d.checksum == params["checksum__iexact"].lower()]
        return self._page([d.as_json() for d in docs], params)

    def _doc(self, doc_id: str) -> FakeDoc | None:
        return self.docs.get(int(doc_id))

    def _get_doc(
        self, request: httpx.Request, params: dict[str, str], doc_id: str
    ) -> httpx.Response:
        doc = self._doc(doc_id)
        return httpx.Response(200, json=doc.as_json()) if doc else httpx.Response(404)

    def _patch_doc(
        self, request: httpx.Request, params: dict[str, str], doc_id: str
    ) -> httpx.Response:
        doc = self._doc(doc_id)
        if doc is None:
            return httpx.Response(404)
        for key, value in json.loads(request.read()).items():
            setattr(doc, "text" if key == "content" else key, value)
        doc.modified = self._tick()
        return httpx.Response(200, json=doc.as_json())

    def _metadata(
        self, request: httpx.Request, params: dict[str, str], doc_id: str
    ) -> httpx.Response:
        doc = self._doc(doc_id)
        if doc is None:
            return httpx.Response(404)
        return httpx.Response(
            200,
            json={
                "original_checksum": doc.checksum,
                "original_size": len(doc.content),
                "original_mime_type": doc.mime,
                "archive_checksum": None,
                "has_archive_version": doc.has_archive,
            },
        )

    def _download(
        self, request: httpx.Request, params: dict[str, str], doc_id: str
    ) -> httpx.Response:
        doc = self._doc(doc_id)
        if doc is None:
            return httpx.Response(404)
        if params.get("original") != "true" and doc.archive is not None:
            return httpx.Response(
                200, content=doc.archive, headers={"content-type": "application/pdf"}
            )
        return httpx.Response(200, content=doc.content, headers={"content-type": doc.mime})

    def _add_note(
        self, request: httpx.Request, params: dict[str, str], doc_id: str
    ) -> httpx.Response:
        doc = self._doc(doc_id)
        if doc is None:
            return httpx.Response(404)
        self.notes.setdefault(doc.id, []).append(json.loads(request.read())["note"])
        return httpx.Response(200, json=[{"note": n} for n in self.notes[doc.id]])

    def _thumb(self, request: httpx.Request, params: dict[str, str], doc_id: str) -> httpx.Response:
        return httpx.Response(200, content=b"WEBP", headers={"content-type": "image/webp"})

    def _list_named(
        self, request: httpx.Request, params: dict[str, str], kind: str
    ) -> httpx.Response:
        items = [{"id": i, "name": n} for i, n in self.named[kind].items()]
        return self._page(items, params)

    def _create_named(
        self, request: httpx.Request, params: dict[str, str], kind: str
    ) -> httpx.Response:
        name = json.loads(request.read())["name"]
        if name.lower() in {n.lower() for n in self.named[kind].values()}:
            return httpx.Response(400, json={"name": ["already exists"]})
        new_id = next(self._ids)
        self.named[kind][new_id] = name
        return httpx.Response(201, json={"id": new_id, "name": name})

    def _list_fields(self, request: httpx.Request, params: dict[str, str]) -> httpx.Response:
        return self._page(list(self.custom_fields.values()), params)

    def _create_field(self, request: httpx.Request, params: dict[str, str]) -> httpx.Response:
        body = json.loads(request.read())
        new_id = next(self._ids)
        self.custom_fields[new_id] = {
            "id": new_id,
            "name": body["name"],
            "data_type": body["data_type"],
        }
        return httpx.Response(201, json=self.custom_fields[new_id])


class FakeOllama:
    """Scripted Ollama: transcription and extraction replies come from queues (or defaults)."""

    def __init__(self) -> None:
        self.transcripts: list[str] = []
        self.extractions: list[str] = []
        self.default_transcript = ""
        self.default_extraction = '{"doc_type": "other", "title": "Document", "confidence": 0.9}'
        self.loaded: list[str] = []
        self.calls: list[dict[str, Any]] = []
        self.fail_next: list[int] = []
        self.fail_text = "model error"

    def client(self) -> Any:
        from doc_keeper.llm.ollama import OllamaClient

        return OllamaClient("http://ollama.test", transport=httpx.MockTransport(self))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.fail_next:
            return httpx.Response(self.fail_next.pop(0), text=self.fail_text)
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": m} for m in self.loaded]})
        body = json.loads(request.read())
        self.calls.append(body)
        if request.url.path == "/api/embed":
            vectors = []
            for text in body["input"]:
                digest = hashlib.sha256(text.encode()).digest()
                vectors.append([(digest[i % 32] - 128) / 128 for i in range(1024)])
            return httpx.Response(200, json={"embeddings": vectors})
        system = body["messages"][0]["content"] if body["messages"] else ""
        from doc_keeper.extract.prompts import TRANSCRIBE_SYSTEM

        if system == TRANSCRIBE_SYSTEM:
            content = self.transcripts.pop(0) if self.transcripts else self.default_transcript
        else:
            content = self.extractions.pop(0) if self.extractions else self.default_extraction
        return httpx.Response(
            200,
            json={
                "message": {"role": "assistant", "content": content},
                "total_duration": 1_000_000,
            },
        )

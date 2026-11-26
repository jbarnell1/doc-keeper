"""Job ``index``: rebuild one document's search chunks and embeddings (ADR-015).

Text indexes update immediately (triggers); vectors follow from the embedding model. If the model
server is unavailable the chunks stay searchable by text, and a later ``embed_backlog`` run fills
the vectors in.
"""

from __future__ import annotations

import logging
import sqlite3
import tempfile
from pathlib import Path

from doc_keeper.clock import iso_now
from doc_keeper.documents import repo as documents
from doc_keeper.index import chunker, store
from doc_keeper.jobs import queue
from doc_keeper.jobs.queue import Job
from doc_keeper.jobs.runner import Registry, RetryLater
from doc_keeper.llm.ollama import OllamaUnavailable
from doc_keeper.paperless.client import PaperlessError, PaperlessUnavailable
from doc_keeper.services import Services
from doc_keeper.vision import pages

log = logging.getLogger(__name__)
EMBED_BATCH = 16


def embed_chunks(svc: Services, chunks: list[tuple[int, str]]) -> int:
    model, dims = svc.settings.embed_model, svc.settings.embed_dims
    done = 0
    for start in range(0, len(chunks), EMBED_BATCH):
        batch = chunks[start : start + EMBED_BATCH]
        vectors = svc.ollama.embed(model, [text for _, text in batch], dimensions=dims)
        store.store_vectors(
            svc.conn, model, [(cid, vec) for (cid, _), vec in zip(batch, vectors, strict=True)]
        )
        done += len(batch)
    return done


def page_texts(svc: Services, paperless_id: int) -> list[str]:
    """Each page's text from the vault's PDF (its OCR'd archive copy, or a born-digital
    original), so chunks can be labelled with their page (ADR-038). A photo is one page. Empty
    when it cannot be read: page labels are a nicety and never stop indexing."""
    try:
        meta = svc.paperless.metadata(paperless_id)
        if not meta.has_archive_version and meta.original_mime_type != "application/pdf":
            return [""]
        with tempfile.TemporaryDirectory(prefix="dk-pages-") as tmp:
            path = svc.paperless.download(
                paperless_id, Path(tmp) / "doc.pdf", original=not meta.has_archive_version
            )
            return pages.pdf_page_texts(path)
    except Exception as exc:  # unreadable PDF, vault hiccup: index without page labels
        log.warning("no page texts for document %s: %s", paperless_id, exc)
        return []


def index_document(svc: Services, paperless_id: int) -> int:
    row = documents.get(svc.conn, paperless_id)
    if row is None or row.status == "deleted":
        store.remove_owner(svc.conn, "document", paperless_id)
        return 0
    try:
        content = svc.paperless.document(paperless_id).content
    except PaperlessError as exc:
        if exc.status == 404:
            store.remove_owner(svc.conn, "document", paperless_id)
            return 0
        raise
    facts = [(f["key"], f["value"]) for f in documents.fields(svc.conn, paperless_id)]
    chunks = chunker.assign_pages(
        chunker.document_chunks(
            row, content, facts, documents.latest_extraction(svc.conn, paperless_id)
        ),
        page_texts(svc, paperless_id),
    )
    ids = store.replace_chunks(svc.conn, "document", paperless_id, chunks)
    svc.conn.execute(
        "UPDATE documents SET indexed_at = ? WHERE paperless_id = ?", (iso_now(), paperless_id)
    )
    return embed_chunks(svc, ids)


def index_item(svc: Services, item_id: int) -> int:
    from doc_keeper.inventory import items, locations, people

    item = items.get(svc.conn, item_id)
    if item is None:
        store.remove_owner(svc.conn, "item", item_id)
        return 0
    owner = people.get(svc.conn, item.owner_person_id) if item.owner_person_id else None
    docs = [
        f"{items.ROLES.get(d['role'], d['role'])}: {d['title']}"
        for d in items.documents_for(svc.conn, item_id)
    ]
    text = chunker.item_card_text(
        item, locations.path_of(svc.conn, item.location_id), owner.name if owner else None, docs
    )
    ids = store.replace_chunks(svc.conn, "item", item_id, [chunker.ChunkText(0, text)])
    return embed_chunks(svc, ids)


def handle_index_item(svc: Services, job: Job) -> None:
    try:
        index_item(svc, int(job.payload["item_id"]))
    except OllamaUnavailable as exc:
        log.warning("item %s indexed without vectors: %s", job.payload["item_id"], exc)


def request_item_index(conn: sqlite3.Connection, item_id: int) -> None:
    queue.enqueue(
        conn, "index_item", {"item_id": item_id}, dedupe_key=f"index_item:{item_id}", priority=70
    )


def handle_index(svc: Services, job: Job) -> None:
    paperless_id = int(job.payload["paperless_id"])
    try:
        embedded = index_document(svc, paperless_id)
    except PaperlessUnavailable as exc:
        raise RetryLater(120, f"vault unavailable: {exc}") from exc
    except OllamaUnavailable as exc:
        # Text search already works; vectors are filled in by the backlog job later.
        log.warning("document %s indexed without vectors: %s", paperless_id, exc)
        return
    log.info("indexed document %s (%d chunks embedded)", paperless_id, embedded)


def handle_embed_backlog(svc: Services, job: Job) -> None:
    backlog = store.unembedded(svc.conn)
    if not backlog:
        return
    try:
        log.info("embedded %d backlog chunks", embed_chunks(svc, backlog))
    except OllamaUnavailable as exc:
        raise RetryLater(600, f"model server unavailable: {exc}") from exc


def register(registry: Registry[Services]) -> None:
    registry.register("index", needs_gpu=True)(handle_index)
    registry.register("embed_backlog", needs_gpu=True)(handle_embed_backlog)
    registry.register("index_item", needs_gpu=True)(handle_index_item)

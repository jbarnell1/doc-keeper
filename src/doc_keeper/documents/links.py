"""Linking documents to household members and things.

A person link also tags the vault document ``person:<Name>`` so the Paperless UI can filter by
person. A thing link re-indexes the thing so search sees its documents.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from doc_keeper import activity
from doc_keeper.documents import repo as documents
from doc_keeper.index.indexer import request_item_index
from doc_keeper.inventory import items, people
from doc_keeper.paperless.client import PaperlessClient
from doc_keeper.paperless.taxonomy import Taxonomy


def _set_tag(paperless: PaperlessClient, paperless_id: int, tag: int, present: bool) -> None:
    doc = paperless.document(paperless_id)
    tags = set(doc.tags)
    wanted = tags | {tag} if present else tags - {tag}
    if wanted != tags:
        paperless.update_document(paperless_id, {"tags": sorted(wanted)})


def link_person(
    conn: sqlite3.Connection,
    paperless: PaperlessClient,
    taxonomy: Taxonomy,
    paperless_id: int,
    person_id: int,
) -> None:
    person = people.get(conn, person_id)
    if person is None:
        raise ValueError("unknown person")
    documents.ensure(conn, paperless_id)
    people.link_document(conn, paperless_id, person_id)
    _set_tag(paperless, paperless_id, taxonomy.person_tag(person.name), True)


def unlink_person(
    conn: sqlite3.Connection,
    paperless: PaperlessClient,
    taxonomy: Taxonomy,
    paperless_id: int,
    person_id: int,
) -> None:
    person = people.get(conn, person_id)
    people.unlink_document(conn, paperless_id, person_id)
    if person:
        _set_tag(paperless, paperless_id, taxonomy.person_tag(person.name), False)


def link_item(conn: sqlite3.Connection, paperless_id: int, item_id: int, role: str) -> None:
    items.link_document(conn, item_id, paperless_id, role)
    request_item_index(conn, item_id)
    item = items.get(conn, item_id)
    activity.add(
        conn, "linked", f"Linked a document to {item.name if item else 'a thing'}", "item", item_id
    )


def unlink_item(conn: sqlite3.Connection, paperless_id: int, item_id: int, role: str) -> None:
    items.unlink_document(conn, item_id, paperless_id, role)
    request_item_index(conn, item_id)


def role_for(doc_type: str | None) -> str:
    return items.ROLE_FOR_DOC_TYPE.get(doc_type or "", "other")


def apply_capture_links(
    conn: sqlite3.Connection,
    paperless: PaperlessClient,
    taxonomy: Taxonomy,
    paperless_id: int,
    hints: dict[str, Any],
) -> None:
    """Links the owner chose on the capture screen, applied once the vault has the document."""
    if person_id := hints.get("person_id"):
        link_person(conn, paperless, taxonomy, paperless_id, int(person_id))
    item_id = hints.get("item_id")
    if item_id and items.get(conn, int(item_id)):
        link_item(conn, paperless_id, int(item_id), role_for(hints.get("doc_type")))


def auto_link_people(
    conn: sqlite3.Connection,
    paperless: PaperlessClient,
    taxonomy: Taxonomy,
    paperless_id: int,
    names: list[str],
) -> list[str]:
    """Link household members whose names appear on the document. Returns the names linked."""
    linked = []
    for name in names:
        person = people.find_by_name(conn, name)
        if person:
            link_person(conn, paperless, taxonomy, paperless_id, person.id)
            linked.append(person.name)
    return linked

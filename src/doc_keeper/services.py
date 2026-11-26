"""Composition root: builds the clients a process needs from settings, in one place.

Handlers and routes receive a ``Services`` instead of constructing clients themselves, so tests
swap in fakes by passing them here (CLAUDE.md layering rule).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from doc_keeper.config import Settings, get_settings
from doc_keeper.db.connection import connect
from doc_keeper.llm.ollama import OllamaClient
from doc_keeper.paperless.client import PaperlessClient
from doc_keeper.paperless.taxonomy import Taxonomy


@dataclass
class Services:
    settings: Settings
    conn: sqlite3.Connection
    paperless: PaperlessClient
    ollama: OllamaClient
    taxonomy: Taxonomy = field(init=False)

    def __post_init__(self) -> None:
        self.taxonomy = Taxonomy(self.paperless)

    @classmethod
    def build(
        cls,
        settings: Settings | None = None,
        *,
        conn: sqlite3.Connection | None = None,
        paperless: PaperlessClient | None = None,
        ollama: OllamaClient | None = None,
    ) -> Services:
        settings = settings or get_settings()
        return cls(
            settings=settings,
            conn=conn or connect(settings.db_path),
            paperless=paperless
            or PaperlessClient(settings.paperless_url, settings.paperless_token.get_secret_value()),
            ollama=ollama or OllamaClient(settings.ollama_url),
        )

    def close(self) -> None:
        self.paperless.close()
        self.ollama.close()
        self.conn.close()

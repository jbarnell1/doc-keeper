"""FastAPI dependencies: per-request database connection and app-wide services."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

from fastapi import Request

from doc_keeper.config import Settings
from doc_keeper.db.connection import session
from doc_keeper.paperless.client import PaperlessClient
from doc_keeper.paperless.taxonomy import Taxonomy


def get_conn(request: Request) -> Iterator[sqlite3.Connection]:
    with session(request.app.state.settings.db_path) as conn:
        yield conn


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_paperless(request: Request) -> PaperlessClient:
    return request.app.state.paperless


def get_taxonomy(request: Request) -> Taxonomy:
    return request.app.state.taxonomy

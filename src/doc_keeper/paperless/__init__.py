"""Paperless-ngx integration: typed REST client, taxonomy mapping, sync."""

from __future__ import annotations

from doc_keeper.config import get_settings
from doc_keeper.paperless.client import PaperlessClient


def open_client() -> PaperlessClient:
    """A client configured from settings (DK_PAPERLESS_URL / DK_PAPERLESS_TOKEN)."""
    settings = get_settings()
    return PaperlessClient(settings.paperless_url, settings.paperless_token.get_secret_value())

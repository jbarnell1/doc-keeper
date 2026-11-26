"""Round trip against the real vault. Opt-in: DK_LIVE_TESTS=1 (needs Paperless + token).

Uploads a synthetic image, waits for consumption, checks Paperless stored exactly our bytes, then
moves the test document to the Paperless trash (Keeper itself never deletes documents).
"""

from __future__ import annotations

import hashlib
import io
import os
import time
from pathlib import Path

import httpx
import pytest
from PIL import Image, ImageDraw

from doc_keeper.config import Settings
from doc_keeper.paperless.client import PaperlessClient
from doc_keeper.paperless.taxonomy import Taxonomy

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("DK_LIVE_TESTS") != "1", reason="set DK_LIVE_TESTS=1"),
]


@pytest.fixture
def live_client() -> PaperlessClient:
    settings = Settings()  # reads ~/.doc-keeper.env, not the isolated test env
    token = os.environ.get("DK_LIVE_PAPERLESS_TOKEN") or settings.paperless_token.get_secret_value()
    return PaperlessClient(settings.paperless_url, token)


def _synthetic_receipt() -> bytes:
    image = Image.new("RGB", (800, 1000), "white")
    draw = ImageDraw.Draw(image)
    stamp = f"DOC KEEPER LIVE TEST {time.time_ns()}"
    for i, line in enumerate([stamp, "ACME HARDWARE", "Hammer 12.99", "TOTAL 12.99"]):
        draw.text((40, 40 + 40 * i), line, fill="black")
    out = io.BytesIO()
    image.save(out, "JPEG", quality=90)
    return out.getvalue()


def test_upload_is_stored_byte_for_byte(live_client: PaperlessClient, tmp_path: Path) -> None:
    Taxonomy(live_client).bootstrap()
    payload = _synthetic_receipt()
    path = tmp_path / "live-test.jpg"
    path.write_bytes(payload)
    inbox = Taxonomy(live_client).tag("inbox")

    task_id = live_client.upload(
        path,
        filename="live-test.jpg",
        mime="image/jpeg",
        title="Doc Keeper live test",
        tags=[inbox],
    )
    deadline = time.monotonic() + 180
    task = live_client.task(task_id)
    while task is None or not task.finished:
        assert time.monotonic() < deadline, "consumption did not finish in 3 minutes"
        time.sleep(2)
        task = live_client.task(task_id)
    assert task.status == "success", task.error
    doc_id = task.document_id
    try:
        meta = live_client.metadata(doc_id)
        assert meta.original_checksum == hashlib.sha256(payload).hexdigest()
        assert inbox in live_client.document(doc_id).tags
    finally:
        settings = Settings()
        httpx.delete(
            f"{settings.paperless_url}/api/documents/{doc_id}/",
            headers={"Authorization": f"Token {settings.paperless_token.get_secret_value()}"},
            timeout=30,
        )

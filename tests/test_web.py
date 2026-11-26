from __future__ import annotations

import hashlib
import json
import uuid

from fastapi.testclient import TestClient

from doc_keeper.config import get_settings
from tests import media
from tests.fakes import FakePaperless


def _post_capture(
    client: TestClient,
    pages: list[bytes],
    client_id: str | None = None,
    checksums: bool = True,
    hints: dict | None = None,
):
    data = {
        "client_id": client_id or str(uuid.uuid4()),
        "source": "camera",
        "hints": json.dumps(hints or {}),
    }
    if checksums:
        data["sha256"] = [hashlib.sha256(p).hexdigest() for p in pages]
    files = [("files", (f"p{i}.jpg", p, "image/jpeg")) for i, p in enumerate(pages)]
    return client.post("/api/captures", data=data, files=files)


def test_pages_render_with_the_mount_prefix(client: TestClient) -> None:
    for path in ("/", "/capture", "/status"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.headers["cache-control"] == "no-store"
        # every in-app link and asset must carry /docs (ADR-002)
        assert 'href="/static' not in response.text and 'src="/static' not in response.text
        assert "/docs/static/css/app.css" in response.text


def test_capture_offers_the_photo_picker_and_a_split_option(client: TestClient) -> None:
    from doc_keeper.capture.staging import MAX_FILES

    page = client.get("/capture").text
    # images only, several at once, no capture attribute: Chrome on Android opens the Photo Picker
    assert '<input id="photo-input" type="file" accept="image/*" multiple hidden>' in page
    assert 'id="pick-photos"' in page and 'href="#i-photos"' in page
    assert f'data-max-pages="{MAX_FILES}"' in page
    assert 'id="split"' in page
    assert 'id="drop-overlay"' in page  # desktop: drop files anywhere, or paste


def test_manifest_scope_and_share_target(client: TestClient) -> None:
    manifest = client.get("/manifest.webmanifest").json()
    assert manifest["id"] == "doc-keeper"
    assert manifest["scope"] == "/docs/" and manifest["start_url"].startswith("/docs/")
    assert manifest["share_target"]["action"] == "/docs/share-target"
    assert manifest["share_target"]["params"]["files"][0]["name"] == "files"
    assert all(icon["src"].startswith("/docs/static/icons/") for icon in manifest["icons"])


def test_service_worker_scope_header(client: TestClient) -> None:
    response = client.get("/sw.js")
    assert response.headers["service-worker-allowed"] == "/docs/"
    assert response.headers["cache-control"] == "no-cache"
    assert "importScripts" in response.text


def test_static_assets_are_long_cached(client: TestClient) -> None:
    response = client.get("/static/css/app.css")
    assert response.status_code == 200 and "immutable" in response.headers["cache-control"]


def test_capture_api_is_idempotent_and_validates(client: TestClient) -> None:
    pages = [media.jpeg("a"), media.jpeg("b")]
    cid = str(uuid.uuid4())
    first = _post_capture(client, pages, cid, hints={"doc_type": "receipt", "bogus": "x"})
    assert first.status_code == 201 and first.json()["status"] == "staged"
    again = _post_capture(client, pages, cid)
    assert again.status_code == 200 and again.json()["capture_id"] == first.json()["capture_id"]

    status = client.get(f"/api/captures/{cid}").json()
    assert status["label"] == "Received"
    assert client.get(f"/api/captures/{uuid.uuid4()}").status_code == 404

    bad = client.post(
        "/api/captures",
        data={"client_id": str(uuid.uuid4()), "source": "camera", "sha256": ["0" * 64]},
        files=[("files", ("x.jpg", media.jpeg(), "image/jpeg"))],
    )
    assert bad.status_code == 422 and "damaged" in bad.json()["error"]


def test_share_target_fallback_stages_and_redirects_with_prefix(client: TestClient) -> None:
    response = client.post(
        "/share-target",
        data={"title": "Insurance card"},
        files=[("files", ("card.pdf", media.pdf(), "application/pdf"))],
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/docs/?shared=")


def test_home_lists_captures_and_polls_while_in_progress(client: TestClient) -> None:
    _post_capture(client, [media.jpeg()], hints={"title": "Dishwasher receipt"})
    page = client.get("/")
    assert "Dishwasher receipt" in page.text and "Received" in page.text
    assert 'hx-trigger="every 3s"' in page.text


def _known_document(client: TestClient, server: FakePaperless, **row) -> int:
    from doc_keeper.db.connection import session
    from doc_keeper.documents import repo

    doc = server.add_document("Insurance card", b"%PDF-1.7 card", filename="card.pdf")
    with session(get_settings().db_path) as conn:
        repo.ensure(conn, doc.id, "Insurance card")
        repo.save_enrichment(
            conn,
            doc.id,
            doc_type="insurance_card",
            title="Insurance card",
            summary="Health plan member card.",
            issued_on=None,
            expires_on="2027-12-31",
            amount_cents=None,
            currency=None,
            status=row.get("status", "ready"),
            review_reason=row.get("reason"),
            enrich_version=1,
            keeper_written={},
        )
        repo.replace_model_fields(conn, doc.id, [("member_id", "XZ123456", "id", "model", 0.7)])
    return doc.id


def test_document_page_shows_the_reading(client: TestClient, server: FakePaperless) -> None:
    doc_id = _known_document(client, server)
    page = client.get(f"/d/{doc_id}")
    assert page.status_code == 200
    for text in ("Insurance card", "2027-12-31", "XZ123456", "Read by AI", "Insurance Card"):
        assert text in page.text
    assert f'src="/docs/d/{doc_id}/thumb"' in page.text
    assert client.get("/d/99999").status_code == 404


def test_review_clears_the_flag_here_and_in_the_vault(
    client: TestClient, server: FakePaperless
) -> None:
    from doc_keeper.paperless.taxonomy import Taxonomy

    doc_id = _known_document(
        client, server, status="needs_review", reason="Could not confirm: total"
    )
    review_tag = Taxonomy(server.client()).tag("needs-review")
    server.docs[doc_id].tags = [review_tag, 42]
    assert "Needs a look" in client.get("/").text
    response = client.post(f"/d/{doc_id}/reviewed", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == f"/docs/d/{doc_id}"
    assert server.docs[doc_id].tags == [42]
    assert "Needs a look" not in client.get("/").text
    assert "checked" in client.get(f"/d/{doc_id}").text


def test_thumbnail_and_original_are_proxied(client: TestClient, server: FakePaperless) -> None:
    doc_id = _known_document(client, server)
    thumb = client.get(f"/d/{doc_id}/thumb")
    assert thumb.status_code == 200 and thumb.headers["content-type"] == "image/webp"
    original = client.get(f"/d/{doc_id}/original")
    assert original.content == b"%PDF-1.7 card"
    assert 'filename="card.pdf"' in original.headers["content-disposition"]

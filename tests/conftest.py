from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from doc_keeper.config import Settings, get_settings
from doc_keeper.db.connection import connect
from doc_keeper.db.migrate import migrate


@pytest.fixture(autouse=True)
def isolated_settings(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """Point every path at a temp dir and ignore the developer's ~/.doc-keeper.env.

    Live tests (marked ``live``) talk to the real services and keep the real settings.
    """
    if request.node.get_closest_marker("live"):
        yield
        return
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.setenv("DK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("DK_RECOVERY_DIR", str(tmp_path / "recovery"))
    monkeypatch.setenv("DK_PAPERLESS_TOKEN", "test-token")
    monkeypatch.setenv("DK_RESTIC_PASSWORD_FILE", str(tmp_path / "restic-password"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = connect(tmp_path / "keeper.db")
    migrate(connection)
    yield connection
    connection.close()


@pytest.fixture
def server():
    from tests.fakes import FakePaperless

    return FakePaperless()


@pytest.fixture
def client(server) -> Iterator:
    from fastapi.testclient import TestClient

    from doc_keeper.web.app import create_app
    from tests.fakes import FakeOllama

    app = create_app(
        get_settings(),
        paperless=server.client(),
        ollama=FakeOllama().client(),
        start_children=False,
    )
    # Mirror production: tailscale strips /docs, uvicorn --root-path puts it back into the path.
    with TestClient(app, root_path="/docs", base_url="http://testserver/docs") as test_client:
        yield test_client

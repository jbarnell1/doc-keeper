from __future__ import annotations

import sqlite3
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from doc_keeper import vocab
from doc_keeper.documents import repo
from doc_keeper.index import chunker, indexer, store
from doc_keeper.jobs.queue import Job
from doc_keeper.search import hybrid
from doc_keeper.search import query as q
from doc_keeper.services import Services
from tests.fakes import FakeOllama, FakePaperless

DIMS = 1024


def _axis(i: int) -> list[float]:
    v = [0.0] * DIMS
    v[i] = 1.0
    return v


def _doc(
    conn: sqlite3.Connection,
    pid: int,
    title: str,
    doc_type: str,
    text: str,
    vector_axis: int,
    **extra,
) -> None:
    repo.ensure(conn, pid, title)
    repo.save_enrichment(
        conn,
        pid,
        doc_type=doc_type,
        title=title,
        summary="",
        issued_on=None,
        expires_on=extra.get("expires_on"),
        amount_cents=None,
        currency=None,
        status="ready",
        review_reason=None,
        enrich_version=1,
        keeper_written={},
    )
    ids = store.replace_chunks(conn, "document", pid, [chunker.ChunkText(0, text)])
    store.store_vectors(conn, "test", [(ids[0][0], _axis(vector_axis))])


@pytest.fixture
def corpus(conn: sqlite3.Connection) -> sqlite3.Connection:
    _doc(
        conn,
        1,
        "Home Depot receipt",
        "receipt",
        "Whirlpool dishwasher WDT750SAKZ purchased at The Home Depot",
        0,
    )
    _doc(
        conn,
        2,
        "Ohio driver's license",
        "drivers_license",
        "Ohio driver's license for Alex, license number K12-345-678",
        1,
        expires_on=(date.today() + timedelta(days=365)).isoformat(),
    )
    _doc(conn, 3, "Lease agreement", "lease", "Apartment lease, monthly rent and deposit terms", 2)
    return conn


def test_query_terms_drop_stopwords_and_quote_safely() -> None:
    assert q.terms("When does my CAR warranty expire?") == ["car", "warranty"]
    assert q.fts_expression('dishwasher" OR (') == '"dishwasher"*'
    assert q.trigram_expression("serial WDT750 please") == '"wdt750"'
    assert q.fts_expression("the of and") is None


def test_words_numbers_and_meaning_all_find_documents(corpus: sqlite3.Connection) -> None:
    by_words = hybrid.search(corpus, "dishwashers")  # stemmed
    assert [h.paperless_id for h in by_words] == [1]
    by_partial_serial = hybrid.search(corpus, "T750SA")  # inside a model number
    assert by_partial_serial[0].paperless_id == 1 and "numbers" in by_partial_serial[0].matched_by

    def embed_like_appliance(_: str) -> list[float]:
        return _axis(0)

    by_meaning = hybrid.search(corpus, "kitchen appliance", embed=embed_like_appliance)
    assert by_meaning[0].paperless_id == 1 and by_meaning[0].matched_by == {"meaning"}


def test_unrelated_vectors_are_not_returned(corpus: sqlite3.Connection) -> None:
    assert hybrid.search(corpus, "zzqx", embed=lambda _: _axis(500)) == []


def test_failing_embedder_falls_back_to_text(corpus: sqlite3.Connection) -> None:
    def down(_: str) -> list[float]:
        raise ConnectionError("ollama is down")

    assert [h.paperless_id for h in hybrid.search(corpus, "lease", embed=down)] == [3]


def test_filters_and_snippets(corpus: sqlite3.Connection) -> None:
    hits = hybrid.search(corpus, "license", filters=hybrid.Filters(group="Identity"))
    assert [h.paperless_id for h in hits] == [2]
    assert ("license", True) in [(t.lower(), m) for t, m in hits[0].snippet]
    assert hybrid.search(corpus, "license", filters=hybrid.Filters(group="Home")) == []
    expiring = hybrid.browse(corpus, hybrid.Filters(expiring_days=3650))
    assert [r["paperless_id"] for r in expiring] == [2]


def test_pick_list_leaves_out_already_linked_documents(corpus: sqlite3.Connection) -> None:
    newest = [r["paperless_id"] for r in hybrid.pick_list(corpus, "")]
    assert sorted(newest) == [1, 2, 3]
    assert 1 not in [r["paperless_id"] for r in hybrid.pick_list(corpus, "", exclude={1})]
    assert hybrid.pick_list(corpus, "dishwasher", exclude={1}) == []
    assert [r["paperless_id"] for r in hybrid.pick_list(corpus, "dishwasher")] == [1]
    assert len(hybrid.pick_list(corpus, "", exclude={1}, limit=1)) == 1
    assert vocab.type_label("receipt") == "Receipt" and vocab.type_label(None) == "Document"


def test_passages_rank_one_documents_parts_by_words_and_meaning(conn: sqlite3.Connection) -> None:
    repo.ensure(conn, 7, "Espresso manual")
    texts = ["Fill the tank", "Grind and tamp", "Cleaning cycle with a tablet", "Descale it"]
    ids = store.replace_chunks(
        conn, "document", 7, [chunker.ChunkText(i, t) for i, t in enumerate(texts, start=1)]
    )
    store.store_vectors(conn, "test", [(cid, _axis(i)) for i, (cid, _) in enumerate(ids)])
    by_words = hybrid.passages(conn, 7, "cleaning", limit=1)
    assert by_words == [(3, None, "Cleaning cycle with a tablet")]
    by_meaning = hybrid.passages(conn, 7, "remove limescale", embed=lambda _: _axis(3), limit=1)
    assert by_meaning == [(4, None, "Descale it")]
    both = hybrid.passages(conn, 7, "cleaning", embed=lambda _: _axis(3), limit=2)
    assert [seq for seq, _, _ in both] == [3, 4]  # best first: words and meaning agree on 3
    meaning_first = hybrid.passages(conn, 7, "limescale", embed=lambda _: _axis(3), limit=2)
    assert meaning_first[0][0] == 4  # the closest meaning leads, not the lowest page
    assert hybrid.passages(conn, 99, "cleaning") == []


def test_hostile_input_never_crashes(corpus: sqlite3.Connection) -> None:
    for text in ['"', "AND", "NEAR(", "*", "a' OR '1'='1", "\x00", "🧾 receipt"]:
        hybrid.search(corpus, text)


def test_long_text_is_windowed_with_overlap() -> None:
    words = " ".join(f"word{i}" for i in range(1000))
    windows = chunker.text_windows(words)
    assert len(windows) > 3 and all(len(w) <= chunker.WINDOW_CHARS for w in windows)
    assert windows[0].split()[-1] in windows[1]  # overlap keeps phrases intact
    assert chunker.text_windows("   ") == []


def test_index_job_builds_chunks_and_vectors(conn: sqlite3.Connection) -> None:
    from doc_keeper.config import get_settings

    vault, model = FakePaperless(), FakeOllama()
    doc = vault.add_document("Manual", text="Dishwasher manual. " * 300)
    repo.ensure(conn, doc.id, "Dishwasher manual")
    svc = Services(
        settings=get_settings(), conn=conn, paperless=vault.client(), ollama=model.client()
    )
    indexer.handle_index(svc, Job(1, "index", {"paperless_id": doc.id}, 1, 3, None))
    chunks = conn.execute("SELECT count(*), count(embed_model) FROM chunks").fetchone()
    vectors = conn.execute("SELECT count(*) FROM chunks_vec").fetchone()[0]
    assert chunks[0] > 1 and chunks[0] == chunks[1] == vectors
    assert repo.get(conn, doc.id) is not None
    assert conn.execute("SELECT indexed_at FROM documents").fetchone()[0]

    repo.mark_deleted(conn, [doc.id])
    indexer.handle_index(svc, Job(2, "index", {"paperless_id": doc.id}, 1, 3, None))
    assert conn.execute("SELECT count(*) FROM chunks_vec").fetchone()[0] == 0


def test_index_without_model_keeps_text_search(conn: sqlite3.Connection) -> None:
    from doc_keeper.config import get_settings

    vault, model = FakePaperless(), FakeOllama()
    doc = vault.add_document("Policy", text="State Farm auto policy")
    repo.ensure(conn, doc.id, "Auto policy")
    model.fail_next = [503] * 3
    svc = Services(
        settings=get_settings(), conn=conn, paperless=vault.client(), ollama=model.client()
    )
    indexer.handle_index(svc, Job(1, "index", {"paperless_id": doc.id}, 1, 3, None))
    assert [h.paperless_id for h in hybrid.search(conn, "state farm")] == [doc.id]
    assert store.unembedded(conn)  # vectors come later from the backlog job


def test_documents_tab(client: TestClient, server: FakePaperless) -> None:
    from doc_keeper.config import get_settings
    from doc_keeper.db.connection import session

    with session(get_settings().db_path) as conn:
        _doc(conn, 41, "Furnace manual", "manual", "Carrier furnace maintenance filter", 3)
    page = client.get("/documents")
    assert page.status_code == 200 and "Furnace manual" in page.text
    found = client.get("/partials/documents", params={"q": "furnace filter"})
    assert "Furnace manual" in found.text and "<mark>" in found.text
    none = client.get("/partials/documents", params={"q": "spaceship"})
    assert "Nothing matches" in none.text
    grouped = client.get("/documents", params={"group": "Identity"})
    assert "Furnace manual" not in grouped.text

"""P2 fixes: related tables (P1-7), query contract (P2-4/5), client reuse (P2-10)."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api.deps import get_current_user
from app.config import get_settings
from app.db import get_engine
from app.main import create_app
from app.services import standards_search_service as service
from app.services.auth import SessionUser
from app.services.standards_search_service import (
    InvalidSearchInput,
    _attach_related_tables,
    _escape_like,
    _shared_embedding_client,
    _vector_candidates,
    _vector_types,
    has_ready_standards_index,
    resolve_standards_index,
    search_standards_hybrid,
)

DIM = 1024


class FakeClient:
    def __init__(self):
        self.close_calls = 0

    def embed_query(self, _text: str) -> list[float]:
        return [0.01] * DIM

    def close(self) -> None:
        self.close_calls += 1


@pytest.fixture(scope="module")
def engine():
    eng = get_engine()
    try:
        with eng.connect() as conn:
            conn.scalar(text("SELECT 1"))
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"PostgreSQL is unavailable: {exc}")
    return eng


@pytest.fixture(scope="module")
def hybrid_engine(engine):
    with engine.connect() as conn:
        if not has_ready_standards_index(conn):
            pytest.skip("no ready standards vector index")
    return engine


def _client_with_auth():
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: SessionUser(
        1, "test", "test-org", "admin"
    )
    return TestClient(app)


# --------------------------------------------------------------------------- #
# P1-7 related tables
# --------------------------------------------------------------------------- #

def test_attach_related_tables_inserts_after_parent_clause():
    clause = {
        "row": {"chunk_id": 1, "view": "clause", "edition_id": "E", "clause_no": "1.1"},
        "matched": {"lexical"},
        "score": 1.0,
    }
    related = {
        "row": {"chunk_id": 2, "view": "table", "edition_id": "E",
                "clause_no": "1.1", "parent_clause_no": "1.1"},
        "matched": {"related_table"},
        "score": 0.004,
    }
    direct = {
        "row": {"chunk_id": 3, "view": "clause", "edition_id": "E", "clause_no": "2.2"},
        "matched": {"vector"},
        "score": 0.01,
    }
    ordered = _attach_related_tables(
        [clause, direct, related],
        {("E", "1.1"): [related]},
        top_k=3,
    )
    assert [item["row"]["chunk_id"] for item in ordered] == [1, 2, 3]
    assert "related_table" in ordered[1]["matched"]
    # top_k is still respected
    assert len(_attach_related_tables(
        [clause, direct, related], {("E", "1.1"): [related]}, top_k=2
    )) == 2


def test_clause_hit_attaches_related_table(hybrid_engine):
    with hybrid_engine.connect() as conn:
        trans = conn.begin()
        try:
            result = search_standards_hybrid(
                conn, org_code="test", q="5.2.10", top_k=10, client=FakeClient(),
            )
        finally:
            trans.rollback()
    related = [
        item for item in result["items"]
        if "related_table" in item.get("matched_by", [])
    ]
    assert related, "expected the clause hit to attach its related table"
    assert all(item["view"] == "table" for item in related)
    assert all(item["parent_clause_no"] == "5.2.10" for item in related)
    assert len(result["items"]) == 10


# --------------------------------------------------------------------------- #
# P2-4 / P2-5 query contract and stopword queries
# --------------------------------------------------------------------------- #

def test_blank_query_is_rejected_by_service(hybrid_engine):
    with hybrid_engine.connect() as conn:
        with pytest.raises(InvalidSearchInput):
            search_standards_hybrid(conn, org_code="test", q="   ", client=FakeClient())


def test_blank_query_returns_400_for_all_modes():
    with _client_with_auth() as client:
        for mode in ("auto", "hybrid", "clause"):
            response = client.get(
                "/api/v1/search/standards", params={"q": "   ", "mode": mode}
            )
            assert response.status_code == 400, mode
            assert "检索词不能为空" in response.json()["detail"]


def test_nul_input_returns_400_not_500(hybrid_engine):
    with _client_with_auth() as client:
        response = client.get(
            "/api/v1/search/standards", params={"q": "a\x00b", "mode": "clause"}
        )
    assert response.status_code == 400
    assert "控制字符" in response.json()["detail"]


def test_overlong_query_returns_400(hybrid_engine):
    too_long = "汉" * (get_settings().standards_query_max_chars + 1)
    with _client_with_auth() as client:
        response = client.get(
            "/api/v1/search/standards", params={"q": too_long, "mode": "clause"}
        )
    assert response.status_code == 400


def test_stopword_and_punctuation_queries_return_empty(hybrid_engine):
    with hybrid_engine.connect() as conn:
        trans = conn.begin()
        try:
            for query in ("的了吗", "---", "%_'"):
                client = FakeClient()
                result = search_standards_hybrid(
                    conn, org_code="test", q=query, client=client
                )
                assert result["items"] == [], query
                assert client.close_calls == 0
        finally:
            trans.rollback()


def test_like_wildcards_are_escaped():
    assert _escape_like("%_'\\") == "\\%\\_'\\\\"


# --------------------------------------------------------------------------- #
# P2-1 ef_search sizing and P2-10 client reuse
# --------------------------------------------------------------------------- #

def test_ann_ef_search_scales_with_recall_limit(hybrid_engine, monkeypatch):
    with hybrid_engine.connect() as conn:
        trans = conn.begin()
        try:
            index_version, model = resolve_standards_index(conn)
            halfvec, vec_ns = _vector_types(conn)
            recorded: list[tuple[str, str]] = []
            real_set = service._set_local_guc

            def spy(connection, name, value):
                recorded.append((name, value))
                return real_set(connection, name, value)

            monkeypatch.setattr(service, "_set_local_guc", spy)
            _vector_candidates(
                conn,
                q_vec=json.dumps([0.01] * DIM),
                halfvec=halfvec,
                vec_ns=vec_ns,
                index_version=index_version,
                model=model,
                view=None,
                citable_only=False,
                track=None,
                edition_ids=[],
                limit=120,
            )
        finally:
            trans.rollback()
    assert ("hnsw.ef_search", "240") in recorded
    assert ("hnsw.iterative_scan", "relaxed_order") in recorded


def test_shared_embedding_client_is_reused(monkeypatch):
    created: list[object] = []

    class Dummy:
        def __init__(self, *args, **kwargs):
            created.append(self)

        def close(self):
            pass

    monkeypatch.setattr(service, "EmbeddingClient", Dummy)
    service._reset_embedding_client_cache()
    settings = get_settings()
    first = _shared_embedding_client(settings)
    second = _shared_embedding_client(settings)
    assert first is second
    assert len(created) == 1
    service._reset_embedding_client_cache()


def test_hybrid_does_not_close_caller_client(hybrid_engine):
    client = FakeClient()
    with hybrid_engine.connect() as conn:
        trans = conn.begin()
        try:
            search_standards_hybrid(
                conn, org_code="test", q="标准条文怎么规定", client=client,
            )
        finally:
            trans.rollback()
    assert client.close_calls == 0


def test_filter_only_browse_without_query_is_allowed(hybrid_engine):
    """A query-less request with an edition filter is a legitimate browse.

    Wave04's S6 diagnostics test uses ``/search/standards?edition_id=...`` to
    list an abolished edition's notices; the empty-query 400 contract must not
    block filter-only browsing.
    """
    with _client_with_auth() as client:
        response = client.get(
            "/api/v1/search/standards", params={"edition_id": "DB11/ 637-2015"}
        )
    assert response.status_code == 200, response.text
    assert response.json().get("abolished_notices")


def test_spaced_query_keeps_lexical_signal(hybrid_engine):
    """``房屋 安全`` must not degrade to a whitespace lexeme.

    Before the btrim filter, jieba emitted ``' '`` as a lexeme which matched the
    whole corpus; Top-10 overlap with ``房屋安全`` was 0. Assert both content
    words survive and no blank lexeme remains (real-engine overlap is 9/10).
    """
    from app.services.standards_search_service import _jieba_config, _query_lexemes

    with hybrid_engine.connect() as conn:
        lexemes = _query_lexemes(
            conn, q_text="房屋 安全", jieba_cfg=_jieba_config(conn)
        )
    assert lexemes
    assert all(lexeme.strip() for lexeme in lexemes)
    assert any("房屋" in lexeme for lexeme in lexemes)
    assert any("安全" in lexeme for lexeme in lexemes)

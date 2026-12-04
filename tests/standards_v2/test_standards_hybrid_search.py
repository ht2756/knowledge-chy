"""M2.4 hybrid standards search: RRF, status weighting, folding, citable gate, fail-fast."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api.deps import get_current_user
from app.db import get_engine
from app.main import create_app
from app.services.auth import SessionUser
from app.services.standards_search_service import (
    StandardsIndexUnavailable,
    _fold_candidates,
    _fuse_candidates,
    has_ready_standards_index,
    resolve_standards_index,
    search_standards_hybrid,
)
from core.retrieval.embedding_client import EmbeddingServiceUnavailable

DIM = 1024


class FakeClient:
    """Small embed_query double; the service validates length/finiteness itself."""

    def __init__(self, vector: list[float] | None = None, error: Exception | None = None):
        self.vector = vector or [0.5] * DIM
        self.error = error

    def embed_query(self, _text: str) -> list[float]:
        if self.error is not None:
            raise self.error
        return self.vector


def _row(chunk_id: int, status: str, *, view: str = "clause", table_id=None,
         page_from=10, page_to=11) -> dict:
    return {
        "chunk_id": chunk_id,
        "view": view,
        "edition_id": "TEST-2024",
        "edition_status": status,
        "clause_id": f"cl-{chunk_id}",
        "clause_no": "1.0.1",
        "table_id": table_id,
        "page_from": page_from,
        "page_to": page_to,
    }


def _candidate(chunk_id: int, page_from: int, page_to: int, score: float) -> dict:
    return {
        "row": _row(chunk_id, "unknown", view="table", table_id="E.5",
                    page_from=page_from, page_to=page_to),
        "score": score,
        "matched": {"vector"},
    }


def test_three_tier_status_weights_order_current_unknown_abolished():
    scores = {
        status: _fuse_candidates([_row(1, status)], [])[0]["score"]
        for status in ("现行", "unknown", "废止")
    }
    assert scores["现行"] > scores["unknown"] > scores["废止"]
    assert scores["现行"] == pytest.approx(1.0 / 61)
    assert scores["unknown"] == pytest.approx(0.85 / 61)
    assert scores["废止"] == pytest.approx(0.50 / 61)


def test_same_table_fragments_are_folded_with_page_range():
    kept = _fold_candidates(
        [
            _candidate(1, 114, 115, 0.9),
            _candidate(2, 116, 117, 0.8),
            _candidate(3, 118, 119, 0.7),
        ],
        group_limit=1,
    )

    assert len(kept) == 1
    assert kept[0]["collapsed_count"] == 2
    assert kept[0]["folded_pages"] == [[116, 117], [118, 119]]
    assert kept[0]["folded_page_from"] == 116
    assert kept[0]["folded_page_to"] == 119


@pytest.fixture(scope="module")
def db_engine():
    engine = get_engine()
    try:
        with engine.connect() as conn:
            conn.scalar(text("SELECT 1"))
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"PostgreSQL is unavailable: {exc}")
    return engine


@pytest.fixture(scope="module")
def hybrid_engine(db_engine):
    with db_engine.connect() as conn:
        if not has_ready_standards_index(conn):
            pytest.skip("no ready standards vector index")
    return db_engine


def test_hybrid_citable_only_and_full_locator(hybrid_engine):
    query = "现浇钢筋混凝土楼板出现贯穿裂缝时应如何评定？"
    with hybrid_engine.connect() as conn:
        with conn.begin():
            public = search_standards_hybrid(
                conn, org_code="test", q=query, top_k=3, client=FakeClient(),
            )
    assert public["search_mode"] == "hybrid"
    assert public["index_version"]
    assert public["items"]
    assert all(item["citable"] is False for item in public["items"])
    assert all(item["reference_only"] is True for item in public["items"])
    assert any(item["page_from"] is not None and item["page_to"] is not None
               for item in public["items"])

    with hybrid_engine.connect() as conn:
        with conn.begin():
            formal = search_standards_hybrid(
                conn, org_code="test", q=query, top_k=3, citable_only=True,
                client=FakeClient(),
            )
    assert formal["items"] == []
    assert formal["total"] == 0


def test_hybrid_fail_fast_on_embedding_failure(hybrid_engine):
    with hybrid_engine.connect() as conn:
        with conn.begin():
            with pytest.raises(EmbeddingServiceUnavailable):
                search_standards_hybrid(
                    conn, org_code="test", q="标准条文怎么规定",
                    client=FakeClient(error=EmbeddingServiceUnavailable("down")),
                )


def test_dynamic_index_resolution_rejects_explicit_missing_index(hybrid_engine):
    with hybrid_engine.connect() as conn:
        with pytest.raises(StandardsIndexUnavailable):
            resolve_standards_index(conn, index_version="index-does-not-exist")


def test_dynamic_index_resolution_reports_no_ready_index(hybrid_engine):
    with hybrid_engine.connect() as conn:
        trans = conn.begin()
        try:
            conn.execute(text("UPDATE wave03_index SET status='draft' WHERE status='ready'"))
            with pytest.raises(StandardsIndexUnavailable):
                resolve_standards_index(conn)
        finally:
            trans.rollback()


def test_api_maps_embedding_failure_to_503(monkeypatch, hybrid_engine):
    import app.api.standards as standards_api

    def _raise(*_args, **_kwargs):
        raise EmbeddingServiceUnavailable("down")

    monkeypatch.setattr(standards_api, "search_standards_hybrid", _raise)
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: SessionUser(1, "test", "test-org", "admin")
    with TestClient(app) as client:
        response = client.get(
            "/api/v1/search/standards",
            params={"q": "现浇楼板裂缝如何评定", "mode": "hybrid"},
        )
    assert response.status_code == 503


def test_api_supports_citable_only_and_table_view(monkeypatch, hybrid_engine):
    import app.api.standards as standards_api
    from app.services.standards_search_service import search_standards_hybrid as real

    def _hybrid(conn, **kwargs):
        return real(conn, client=FakeClient(), **kwargs)

    monkeypatch.setattr(standards_api, "search_standards_hybrid", _hybrid)
    monkeypatch.setattr(standards_api, "attach_search_evidence_tokens", lambda *_a, **_k: None)
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: SessionUser(1, "test", "test-org", "admin")
    with TestClient(app) as client:
        public = client.get(
            "/api/v1/search/standards",
            params={"q": "雪荷载准永久值系数分区", "mode": "hybrid", "view": "table", "top_k": 3},
        )
        formal = client.get(
            "/api/v1/search/standards",
            params={"q": "雪荷载准永久值系数分区", "mode": "hybrid",
                    "citable_only": True, "top_k": 3},
        )
    assert public.status_code == 200
    body = public.json()
    assert body["search_mode"] == "hybrid"
    assert body["items"] and all(item["view"] == "table" for item in body["items"])
    assert all(item["citable"] is False for item in body["items"])
    assert all(item["locator"] for item in body["items"])
    assert formal.status_code == 200
    assert formal.json()["items"] == []


def test_s3_reference_helper_marks_unverified(monkeypatch):
    import app.services.s3_qa as s3

    fake_item = {
        "heading": "表 E.5 全国各城市的雪压、凤压和基本气温",
        "text": "雪荷载 准永久值 系数分区",
        "edition_id": "GB 50009-2012",
        "edition_status": "unknown",
        "view": "table",
        "clause_no": "E.4.3",
        "table_no": "E.5",
        "parent_clause_no": "E.4.3",
        "page_from": 114,
        "page_to": 161,
        "locator": {"table_id": "GB 50009-2012::附录::E.5::114"},
        "score": 0.01,
    }
    monkeypatch.setattr(s3, "has_ready_standards_index", lambda _conn: True)
    monkeypatch.setattr(s3, "search_standards_hybrid", lambda *_a, **_k: {"items": [fake_item]})

    class _Savepoint:
        def rollback(self):
            pass

        def commit(self):
            pass

    class _Conn:
        def begin_nested(self):
            return _Savepoint()

    items, timed_out = s3._build_standard_reference_evidence(
        _Conn(), org_code="test", query="雪荷载标准值怎么取值", track=None, edition_ids=None,
    )
    assert timed_out is False
    assert len(items) == 1
    assert items[0]["kind"] == "standard_reference"
    assert items[0]["citable"] is False
    assert items[0]["reference_only"] is True
    assert items[0]["page_from"] == 114 and items[0]["page_to"] == 161
    assert items[0]["locator"]
    assert s3._build_standard_reference_evidence(
        None, org_code="test", query="你好", track=None, edition_ids=None,
    ) == ([], False)


def test_s3_turn_output_surfaces_reference_section():
    import app.services.s3_qa as s3

    output = s3._build_turn_output(
        status="ok",
        intent="new_case",
        emergency_active=False,
        warning=None,
        answer="",
        building_alias="测试楼幢",
        short_alias="测试楼",
        history_items=[],
        report_clauses=[],
        all_evidence=[
            {
                "kind": "standard_reference",
                "edition_code": "GB 50009-2012",
                "view": "table",
                "clause_no": "E.4.3",
                "table_no": "E.5",
                "parent_clause_no": "E.4.3",
                "edition_status": "unknown",
                "citable": False,
                "page_from": 114,
                "page_to": 161,
                "summary": "雪荷载准永久值系数分区",
                "locator": {"table_id": "GB 50009-2012::附录::E.5::114"},
            }
        ],
        facts=[],
        pending_qs=[],
        self_report_lines=[],
        risk_conclusions=[],
        missing_materials=[],
        boundary_notes=[],
        recommendations=[],
    )

    section = output.report_sections["reference_clauses"]
    assert section["items"][0]["citable"] is False
    assert section["items"][0]["page_from"] == 114
    assert section["items"][0]["page_to"] == 161
    assert output.sections_preview["reference_clauses"] == section


def test_global_503_handlers_cover_non_search_endpoints():
    app = create_app()

    def _embedding_down():
        raise EmbeddingServiceUnavailable("down")

    def _index_down():
        raise StandardsIndexUnavailable("no ready index")

    app.add_api_route("/_test/embedding-down", _embedding_down, methods=["GET"])
    app.add_api_route("/_test/index-down", _index_down, methods=["GET"])
    with TestClient(app) as client:
        embedding_response = client.get("/_test/embedding-down")
        index_response = client.get("/_test/index-down")

    assert embedding_response.status_code == 503
    assert "标准向量检索服务不可用" in embedding_response.json()["detail"]
    assert index_response.status_code == 503
    assert "标准向量索引不可用" in index_response.json()["detail"]

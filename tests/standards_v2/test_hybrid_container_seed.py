"""Core hybrid-retrieval behaviours on a one-shot container + fixed seed.

Plan 2 Phase 3.2: these tests must run (not skip) in CI. They use the
``seeded_standards_pg`` fixture from ``conftest.py`` (ephemeral PG16 container,
``alembic upgrade head`` -> 0012, 8 standard chunks with deterministic vectors)
and a fake embedding client, so no local database or TEI service is needed.

Run with ``STANDARDS_V2_CONTAINER_REQUIRED=1`` to make a missing Docker/image a
hard failure instead of a skip.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import text

from app.services.standards_search_service import (
    StandardsIndexUnavailable,
    _fold_candidates,
    _fuse_candidates,
    _vector_candidates,
    _vector_types,
    search_standards_hybrid,
)
from core.retrieval.embedding_client import EmbeddingServiceUnavailable

DIM = 1024


class FakeClient:
    def __init__(self, vector: list[float] | None = None, error: Exception | None = None):
        self.vector = vector or [0.01] * DIM
        self.error = error

    def embed_query(self, _text: str) -> list[float]:
        if self.error is not None:
            raise self.error
        return self.vector


@pytest.fixture(scope="module")
def ctx(seeded_standards_pg):
    engine = seeded_standards_pg["engine"]
    with engine.connect() as conn:
        halfvec, vec_ns = _vector_types(conn)
    return {
        **seeded_standards_pg,
        "halfvec": halfvec,
        "vec_ns": vec_ns,
        "q_vec": json.dumps([0.01] * DIM),
    }


def _candidates(ctx, **overrides):
    params = {
        "q_vec": ctx["q_vec"],
        "halfvec": ctx["halfvec"],
        "vec_ns": ctx["vec_ns"],
        "index_version": ctx["index_version"],
        "model": ctx["model"],
        "view": None,
        "citable_only": False,
        "track": None,
        "edition_ids": [],
        "limit": 50,
    }
    params.update(overrides)
    engine = ctx["engine"]
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            return _vector_candidates(conn, **params)
        finally:
            trans.rollback()


def test_seed_container_has_fixed_corpus(ctx):
    with ctx["engine"].connect() as conn:
        chunks = conn.scalar(
            text("SELECT count(*) FROM kb_chunk WHERE index_version = :iv"),
            {"iv": ctx["index_version"]},
        )
        embeddings = conn.scalar(
            text("SELECT count(*) FROM kb_embedding WHERE model = :model"),
            {"model": ctx["model"]},
        )
    assert chunks == 8
    assert embeddings == 8


def test_unfiltered_vector_recall_returns_all_candidates(ctx):
    rows = _candidates(ctx)
    assert len(rows) == 8
    assert {row["edition_id"] for row in rows} == {
        ctx["current_edition"],
        ctx["abolished_edition"],
    }


def test_track_filter_uses_exact_recall_without_truncation(ctx):
    rows = _candidates(ctx, track="repair_fund")
    assert len(rows) == 6
    assert {row["edition_id"] for row in rows} == {ctx["current_edition"]}


def test_table_view_filter_recalls_all_table_fragments(ctx):
    rows = _candidates(ctx, view="table")
    assert len(rows) == 4
    assert all(row["view"] == "table" for row in rows)
    assert {row["table_id"] for row in rows} == {"TAB-1", "TAB-2", "TAB-3"}


def test_hybrid_rrf_folding_and_status_weights(ctx):
    engine = ctx["engine"]
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            result = search_standards_hybrid(
                conn,
                org_code="test",
                q="裂缝评定",
                top_k=10,
                client=FakeClient(),
            )
        finally:
            trans.rollback()

    assert result["search_mode"] == "hybrid"
    assert result["index_version"] == ctx["index_version"]
    assert result["items"]
    assert len(result["items"]) <= 10
    assert {item["edition_id"] for item in result["items"]} <= {
        ctx["current_edition"],
        ctx["abolished_edition"],
    }
    assert all(item["matched_by"] for item in result["items"])

    # Two fragments of the same table fold into one item.
    fragments = ctx["chunk_ids"]["T3"]
    kept = _fold_candidates(
        [
            {
                "row": {
                    "chunk_id": chunk_id,
                    "view": "table",
                    "table_id": "TAB-3",
                    "page_from": 8 + index,
                    "page_to": 8 + index,
                },
                "score": 1.0,
                "matched": {"vector"},
            }
            for index, chunk_id in enumerate(fragments)
        ],
        group_limit=1,
    )
    assert len(kept) == 1
    assert kept[0]["collapsed_count"] == 1

    def weighted(status: str, chunk_id: int) -> float:
        row = {
            "chunk_id": chunk_id,
            "edition_status": status,
            "edition_id": "X",
            "view": "clause",
            "clause_no": "1",
            "distance": None,
        }
        return _fuse_candidates([row], [])[0]["score"]

    assert weighted("现行", 1) > weighted("unknown", 2) > weighted("废止", 3)


def test_citable_gate_excludes_unverified_rows(ctx):
    rows = _candidates(ctx, citable_only=True)
    assert len(rows) == 2
    assert all(row["citable"] is True for row in rows)

    engine = ctx["engine"]
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            result = search_standards_hybrid(
                conn,
                org_code="test",
                q="裂缝评定",
                citable_only=True,
                top_k=10,
                client=FakeClient(),
            )
        finally:
            trans.rollback()
    assert result["items"]
    assert all(item["citable"] is True for item in result["items"])


def test_missing_index_fails_fast(ctx):
    engine = ctx["engine"]
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            with pytest.raises(StandardsIndexUnavailable):
                search_standards_hybrid(
                    conn,
                    org_code="test",
                    q="裂缝评定",
                    index_version="does-not-exist",
                    client=FakeClient(),
                )
        finally:
            trans.rollback()


def test_embedding_failure_is_not_swallowed(ctx):
    engine = ctx["engine"]
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            with pytest.raises(EmbeddingServiceUnavailable):
                search_standards_hybrid(
                    conn,
                    org_code="test",
                    q="裂缝评定",
                    client=FakeClient(error=EmbeddingServiceUnavailable("down")),
                )
        finally:
            trans.rollback()

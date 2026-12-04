"""Phase -1 regression: selective-filter recall and exact/ANN routing.

The post-filtered HNSW query silently returned 0 rows for
``track='repair_fund'`` (31 of 25,040 chunks) and 5 rows for
``view='table'``. These tests pin the routing behaviour and the plans:

* small filtered sets -> materialized exact scan (CTE Scan, no HNSW);
* wide/unfiltered sets -> HNSW index, no sequential scan on kb_embedding;
* HNSW GUCs are restored after the query.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import text

from app.config import get_settings
from app.db import get_engine
from app.services.standards_search_service import (
    _ann_vector_sql,
    _count_filtered_candidates,
    _exact_vector_sql,
    _resolve_filter_editions,
    _vector_candidates,
    _vector_types,
    has_ready_standards_index,
    resolve_standards_index,
)

DIM = 1024
FAKE_VEC = json.dumps([0.01] * DIM)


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
def ctx(engine):
    with engine.connect() as conn:
        if not has_ready_standards_index(conn):
            pytest.skip("no ready standards vector index")
        index_version, model = resolve_standards_index(conn)
        halfvec, vec_ns = _vector_types(conn)
        hnsw_indexes = set(
            conn.execute(
                text(
                    """SELECT indexname FROM pg_indexes
                       WHERE tablename = 'kb_embedding'
                         AND indexdef ILIKE '%USING hnsw%'"""
                )
            ).scalars()
        )
    return {
        "index_version": index_version,
        "model": model,
        "halfvec": halfvec,
        "vec_ns": vec_ns,
        "hnsw_indexes": hnsw_indexes,
    }


def _plan_nodes(plan_json) -> list[dict]:
    root = plan_json[0]["Plan"] if isinstance(plan_json, list) else plan_json["Plan"]

    def walk(node):
        yield node
        for child in node.get("Plans") or []:
            yield from walk(child)

    return list(walk(root))


def _explain(conn, sql: str, params: dict):
    return conn.scalar(
        text("EXPLAIN (ANALYZE, FORMAT JSON) " + sql), params
    )


def _vector_params(ctx, *, limit: int, edition_ids=None, view=None) -> dict:
    return {
        "q_vec": FAKE_VEC,
        "index_version": ctx["index_version"],
        "model": ctx["model"],
        "view": view,
        "citable_only": False,
        "filter_editions": bool(edition_ids),
        "edition_ids": list(edition_ids or []),
        "vec_limit": limit,
    }


def test_resolve_filter_editions_intersects_track_and_edition(engine):
    with engine.connect() as conn:
        track_editions, empty = _resolve_filter_editions(
            conn, track="repair_fund", edition_ids=[]
        )
        assert empty is False
        assert track_editions
        narrowed, _ = _resolve_filter_editions(
            conn, track="repair_fund", edition_ids=[track_editions[0]]
        )
        assert narrowed == [track_editions[0]]
        unknown, unknown_empty = _resolve_filter_editions(
            conn, track="__no_such_track__", edition_ids=[]
        )
        assert unknown == [] and unknown_empty is True


def test_repair_fund_filter_recalls_all_31_candidates(engine, ctx):
    with engine.connect() as conn:
        editions, empty = _resolve_filter_editions(
            conn, track="repair_fund", edition_ids=[]
        )
        assert not empty
        filtered = _count_filtered_candidates(
            conn,
            index_version=ctx["index_version"],
            view=None,
            citable_only=False,
            edition_ids=editions,
        )
        assert filtered == 31
        rows = _vector_candidates(
            conn,
            q_vec=FAKE_VEC,
            halfvec=ctx["halfvec"],
            vec_ns=ctx["vec_ns"],
            index_version=ctx["index_version"],
            model=ctx["model"],
            view=None,
            citable_only=False,
            track="repair_fund",
            edition_ids=[],
            limit=50,
        )
        assert len(rows) == min(50, filtered)
        assert {row["edition_id"] for row in rows} == set(editions)


def test_table_view_filter_recalls_50_candidates(engine, ctx):
    with engine.connect() as conn:
        filtered = _count_filtered_candidates(
            conn,
            index_version=ctx["index_version"],
            view="table",
            citable_only=False,
            edition_ids=[],
        )
        assert filtered >= 50
        rows = _vector_candidates(
            conn,
            q_vec=FAKE_VEC,
            halfvec=ctx["halfvec"],
            vec_ns=ctx["vec_ns"],
            index_version=ctx["index_version"],
            model=ctx["model"],
            view="table",
            citable_only=False,
            track=None,
            edition_ids=[],
            limit=50,
        )
        assert len(rows) == 50
        assert all(row["view"] == "table" for row in rows)


def test_small_filter_uses_materialized_exact_plan(engine, ctx):
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            sql = _exact_vector_sql(halfvec=ctx["halfvec"], vec_ns=ctx["vec_ns"])
            plan = _explain(
                conn,
                sql,
                _vector_params(ctx, limit=50, edition_ids=["GB 50017-2017"]),
            )
            nodes = _plan_nodes(plan)
            node_types = [node.get("Node Type") for node in nodes]
            index_names = {node.get("Index Name") for node in nodes}
            assert "CTE Scan" in node_types
            assert "kbc_standard_filter" in index_names
            assert not (index_names & ctx["hnsw_indexes"])
        finally:
            trans.rollback()


def test_wide_filter_uses_hnsw_plan(engine, ctx):
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            conn.execute(text("SELECT set_config('enable_seqscan', 'off', true)"))
            conn.execute(text("SELECT set_config('hnsw.ef_search', '100', true)"))
            conn.execute(text("SELECT set_config('hnsw.iterative_scan', 'relaxed_order', true)"))
            conn.execute(text("SELECT set_config('hnsw.max_scan_tuples', '40000', true)"))
            sql = _ann_vector_sql(halfvec=ctx["halfvec"], vec_ns=ctx["vec_ns"])
            plan = _explain(conn, sql, _vector_params(ctx, limit=50))
            nodes = _plan_nodes(plan)
            index_names = {node.get("Index Name") for node in nodes}
            assert index_names & ctx["hnsw_indexes"]
            assert not any(
                node.get("Node Type") == "Seq Scan"
                and node.get("Relation Name") == "kb_embedding"
                for node in nodes
            )
        finally:
            trans.rollback()


def test_hnsw_gucs_are_restored_after_query(engine, ctx):
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            conn.execute(text("SELECT set_config('hnsw.ef_search', '40', true)"))
            conn.execute(text("SELECT set_config('hnsw.iterative_scan', 'off', true)"))
            conn.execute(text("SELECT set_config('hnsw.max_scan_tuples', '20000', true)"))
            conn.execute(text("SELECT set_config('enable_seqscan', 'on', true)"))
            _vector_candidates(
                conn,
                q_vec=FAKE_VEC,
                halfvec=ctx["halfvec"],
                vec_ns=ctx["vec_ns"],
                index_version=ctx["index_version"],
                model=ctx["model"],
                view=None,
                citable_only=False,
                track=None,
                edition_ids=[],
                limit=50,
            )
            restored = conn.execute(
                text(
                    """SELECT current_setting('hnsw.ef_search'),
                              current_setting('hnsw.iterative_scan'),
                              current_setting('hnsw.max_scan_tuples'),
                              current_setting('enable_seqscan')"""
                )
            ).one()
            assert tuple(restored) == ("40", "off", "20000", "on")
        finally:
            trans.rollback()


def test_exact_threshold_setting_is_positive():
    assert get_settings().standards_exact_scan_max_rows > 0

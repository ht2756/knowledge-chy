"""Track-, edition-, and authorization-aware standard clause search service."""

from __future__ import annotations

import json
import logging
import math
import re
import threading
from typing import Any, Iterable, Sequence

from sqlalchemy import Connection, text

from app.config import get_settings
from app.repo.evidence_repo import (
    _CLAUSE_REVIEW_SQL,
    _PAGES_READABLE_SQL,
    ensure_clause_evidence_token,
    evaluate_clause_row,
)
from core.report import resolve_abolished_edition_notices
from core.retrieval.embedding_client import EmbeddingClient, EmbeddingServiceUnavailable

logger = logging.getLogger(__name__)

# NUL and other C0 controls never belong in a search query; letting them reach
# PostgreSQL raises psycopg.DataError and used to surface as a 500.
_C0_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


class InvalidSearchInput(ValueError):
    """User input is invalid (NUL/C0 controls, overlong, or blank)."""


def _validate_search_text(value: str | None, *, field: str = "q") -> str:
    """Strip and reject NUL/C0 controls or overlong search text.

    Blank text is allowed here (the legacy clause search treats it as "list
    everything"); callers that require a query check emptiness themselves.
    """
    cleaned = (value or "").strip()
    if _C0_CONTROL_RE.search(cleaned):
        raise InvalidSearchInput(f"{field} 包含非法控制字符")
    max_chars = get_settings().standards_query_max_chars
    if len(cleaned) > max_chars:
        raise InvalidSearchInput(f"{field} 长度不能超过 {max_chars} 个字符")
    return cleaned


def _escape_like(value: str) -> str:
    """Escape LIKE wildcards so user text is matched literally (ESCAPE '\\')."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")



def search_standards_clauses(
    conn: Connection,
    *,
    org_code: str,
    q: str = "",
    track: str | None = None,
    edition_id: str | None = None,
    include_unverified: bool = True,
    limit: int = 30,
) -> dict[str, Any]:
    """Search standard clauses filtered by track, edition, and text while enforcing G3-04 redaction."""
    del org_code  # Standards catalog is shared; evidence tokens issued on demand are org-scoped below
    q_clean = _validate_search_text(q)
    track_clean = track.strip() if track and track.strip() and track.strip().lower() != "all" else None
    ed_clean = edition_id.strip() if edition_id and edition_id.strip() else None

    where_clauses = ["1=1"]
    params: dict[str, Any] = {"limit": max(1, min(int(limit), 100))}

    if track_clean:
        where_clauses.append(
            """
            EXISTS (
                SELECT 1
                FROM track_standard_rule tsr_f
                WHERE tsr_f.edition_id = c.edition_id
                  AND tsr_f.track = :track
            )
            """
        )
        params["track"] = track_clean

    if ed_clean:
        where_clauses.append("c.edition_id = :edition_id")
        params["edition_id"] = ed_clean

    if q_clean:
        where_clauses.append(
            """
            (
                c.clause_no ILIKE :q_like ESCAPE '\\'
                OR c.edition_id ILIKE :q_like ESCAPE '\\'
                OR s.name ILIKE :q_like ESCAPE '\\'
                OR s.code ILIKE :q_like ESCAPE '\\'
                OR (c.transcription_verified = true AND c.text_part = '正文' AND c.text ILIKE :q_like ESCAPE '\\')
            )
            """
        )
        params["q_like"] = f"%{_escape_like(q_clean)}%"

    if not include_unverified:
        where_clauses.append("c.transcription_verified = true AND c.text_part = '正文'")

    where_sql = " AND ".join(where_clauses)
    rows = conn.execute(
        text(
            f"""
            SELECT
                c.clause_id,
                c.edition_id,
                c.clause_no,
                c.text_part,
                c.level,
                c.text,
                c.page_from,
                c.page_to,
                c.download_verified,
                c.transcription_verified,
                {_PAGES_READABLE_SQL},
                {_CLAUSE_REVIEW_SQL},
                se.version AS edition_version,
                se.status AS edition_status,
                se.doc_sha256,
                se.pdf_path,
                s.code AS standard_code,
                s.name AS standard_name,
                COALESCE(
                    (
                        SELECT array_agg(DISTINCT tsr.track ORDER BY tsr.track)
                        FROM track_standard_rule tsr
                        WHERE tsr.edition_id = c.edition_id
                    ),
                    ARRAY[]::text[]
                ) AS tracks
            FROM clauses c
            JOIN standard_edition se ON se.edition_id = c.edition_id
            JOIN standards s ON s.standard_id = se.standard_id
            WHERE {where_sql}
            ORDER BY
                (c.transcription_verified AND c.text_part = '正文') DESC,
                (c.clause_no = :exact_q) DESC,
                c.edition_id ASC,
                c.page_from NULLS LAST,
                c.clause_no ASC
            LIMIT :limit
            """
        ),
        {**params, "exact_q": q_clean},
    ).mappings().all()

    abolished_ed_ids = [
        str(r["edition_id"])
        for r in rows
        if str(r.get("edition_status") or "") == "废止"
    ]
    notices_list = resolve_abolished_edition_notices(abolished_ed_ids)
    notices_by_ed = {n["edition_id"]: n for n in notices_list}

    items: list[dict[str, Any]] = []
    for r in rows:
        evaluated = evaluate_clause_row(r)
        ed_id = str(r["edition_id"])
        ed_status = str(r.get("edition_status") or "现行")
        pdf_ok = bool(evaluated["pdf_available"])
        trans_ok = bool(evaluated["transcription_verified"])
        text_part_ok = evaluated["text_part"] == "正文"
        citable = bool(trans_ok and text_part_ok and pdf_ok)
        if not include_unverified and not citable:
            continue
        # A stale stored boolean must not allow a text-only search to reveal an
        # unreviewed transcription. Metadata remains available for navigation.
        if q_clean and not citable and not any(
            q_clean.casefold() in str(r.get(key) or '').casefold()
            for key in ('clause_no', 'edition_id', 'standard_name', 'standard_code')
        ):
            continue

        notice = notices_by_ed.get(ed_id)
        if ed_status == "废止" and notice is None:
            notice = {
                "edition_id": ed_id,
                "status": "废止",
                "warning": "已废止，仅作历史说明",
                "current_edition_id": "待核",
            }
            notices_by_ed[ed_id] = notice
            notices_list.append(notice)

        items.append(
            {
                "evidence_id": None,  # Populated by API route with org-scoped token when requested
                "edition_id": ed_id,
                "standard_code": str(r["standard_code"]),
                "standard_name": str(r["standard_name"]),
                "version": str(r.get("edition_version") or ""),
                "edition_status": ed_status,
                "abolished_notice": notice["warning"] if notice else None,
                "current_edition_id": notice["current_edition_id"] if notice else None,
                "tracks": list(r.get("tracks") or []),
                "clause_no": str(r["clause_no"]),
                "text_part": str(evaluated["text_part"]),
                "heading": evaluated["heading"] if citable else f"第 {r['clause_no']} 条（未核验）",
                "text": evaluated["text"] if (trans_ok and text_part_ok) else None,
                "citable": citable,
                "transcription_verified": trans_ok,
                "pdf_available": pdf_ok,
                "page_from": evaluated["page_from"] if pdf_ok else None,
                "page_to": evaluated["page_to"] if pdf_ok else None,
                "pdf_url": None,
                "reason": evaluated["reason"],
            }
        )

    return {
        "items": items,
        "total": len(items),
        "abolished_notices": notices_list,
    }


def attach_search_evidence_tokens(
    conn: Connection,
    *,
    search_result: dict[str, Any],
    org_code: str,
) -> dict[str, Any]:
    """Issue org-scoped clause evidence tokens for returned search items (preserving G3-04 redaction)."""
    for item in search_result.get("items") or []:
        if item.get("view") == "table" or not item.get("clause_no"):
            # Table fragments are reference-only; clause evidence tokens require
            # a real clause number and must not be fabricated for a table.
            item["evidence_id"] = None
            item["pdf_url"] = None
            continue
        ev_id = ensure_clause_evidence_token(
            conn,
            org_code=org_code,
            building_id=None,
            case_id=None,
            edition_id=item["edition_id"],
            clause_no=item["clause_no"],
            citation_label="主动标准检索" if item["citable"] else "未核条文（不可作依据）",
        )
        item["evidence_id"] = ev_id
        if item["pdf_available"] and item["page_from"] is not None:
            item["pdf_url"] = f"/api/v1/evidence/{ev_id}/pdf#page={item['page_from']}"
        else:
            item["pdf_url"] = None
    return search_result


# --------------------------------------------------------------------------- #
# M2.4 hybrid retrieval (vector + lexical RRF, citable gate, table folding)
# --------------------------------------------------------------------------- #

RRF_K = 60
VECTOR_RRF_WEIGHT = 1.0
LEXICAL_RRF_WEIGHT = 0.8
# Tables attached because a clause hit points at them are supporting evidence,
# not primary hits: keep their RRF contribution well below vector/lexical.
RELATED_TABLE_RRF_WEIGHT = 0.3
RELATED_TABLE_SOURCE_LIMIT = 10
RELATED_TABLE_ROW_LIMIT = 20
DEFAULT_RECALL_LIMIT = 50
_STATUS_WEIGHTS = {"现行": 1.0, "unknown": 0.85, "废止": 0.50}

# Reuse one httpx connection pool per process instead of creating and closing a
# client on every query. Tests can reset the cache via
# ``_reset_embedding_client_cache``.
_EMBEDDING_CLIENT_CACHE: dict[tuple[str, float, int, int], EmbeddingClient] = {}
_EMBEDDING_CLIENT_LOCK = threading.Lock()


def _shared_embedding_client(settings) -> EmbeddingClient:
    key = (
        str(settings.tei_base_url),
        float(settings.embed_timeout_sec),
        int(settings.embed_expected_dim),
        int(settings.embed_batch_size),
    )
    with _EMBEDDING_CLIENT_LOCK:
        client = _EMBEDDING_CLIENT_CACHE.get(key)
        if client is None:
            client = EmbeddingClient(
                settings.tei_base_url,
                timeout=settings.embed_timeout_sec,
                expected_dim=settings.embed_expected_dim,
                batch_size=settings.embed_batch_size,
            )
            _EMBEDDING_CLIENT_CACHE[key] = client
        return client


def _reset_embedding_client_cache() -> None:
    """Drop cached clients (tests / configuration changes)."""
    with _EMBEDDING_CLIENT_LOCK:
        for client in _EMBEDDING_CLIENT_CACHE.values():
            try:
                client.close()
            except Exception:  # pragma: no cover - defensive
                pass
        _EMBEDDING_CLIENT_CACHE.clear()

_COMMON_SELECT = """
    c.chunk_id,
    c.view,
    c.edition_id,
    c.clause_id,
    c.clause_no,
    c.parent_id,
    c.text_part,
    c.citable,
    c.content,
    c.locator,
    CAST(NULLIF(c.locator->>'page_from', '') AS integer) AS page_from,
    CAST(NULLIF(c.locator->>'page_to', '') AS integer) AS page_to,
    c.locator->>'table_id' AS table_id,
    c.locator->>'table_no' AS table_no,
    c.locator->>'parent_clause_no' AS parent_clause_no,
    c.locator->>'title' AS title,
    se.version AS edition_version,
    se.status AS edition_status,
    s.code AS standard_code,
    s.name AS standard_name
"""

_COMMON_WHERE = """
    c.index_version = :index_version
    AND c.corpus = 'standard'
    AND c.active
    AND (CAST(:view AS text) IS NULL OR c.view = CAST(:view AS text))
    AND (NOT :citable_only OR c.citable = true)
    AND (NOT :filter_editions OR c.edition_id = ANY(CAST(:edition_ids AS text[])))
"""

# GUCs the retrieval path may touch. Every value is snapshotted before the
# query and restored in ``finally`` so a failed query cannot leak planner or
# HNSW state into the next statement on the same pooled connection.
_HNSW_GUCS = ("hnsw.ef_search", "hnsw.iterative_scan", "hnsw.max_scan_tuples", "enable_seqscan")
_RETRIEVAL_GUCS = _HNSW_GUCS + ("statement_timeout",)


def _snapshot_gucs(conn: Connection, names: Sequence[str] = _RETRIEVAL_GUCS) -> dict[str, str | None]:
    return {
        name: conn.scalar(text("SELECT current_setting(:n, true)"), {"n": name})
        for name in names
    }


def _set_local_guc(conn: Connection, name: str, value: str) -> None:
    conn.execute(text("SELECT set_config(:n, :v, true)"), {"n": name, "v": value})


def _restore_gucs(conn: Connection, snapshot: dict[str, str | None]) -> None:
    for name, value in snapshot.items():
        if value is None:
            # The GUC was not registered when snapshotted (pgvector registers
            # its hnsw.* settings on first use). We may have created a
            # placeholder via set_config, so RESET it to the extension default.
            try:
                conn.execute(text(f"RESET {name}"))
            except Exception:  # pragma: no cover - defensive
                pass
        else:
            _set_local_guc(conn, name, value)



class StandardsIndexUnavailable(RuntimeError):
    """No ready, published standards vector index can serve the query."""


def _vector_types(conn: Connection) -> tuple[str, str]:
    """Return (schema-qualified halfvec type, quoted extension schema).

    The distance operator must be schema-qualified as ``OPERATOR(ext.<=>)``:
    a bare ``<=>`` fails with UndefinedFunction when pgvector lives in a
    schema outside the connection's search_path (e.g. Supabase ``extensions``).
    """
    row = conn.execute(
        text(
            """SELECT format('%I.halfvec(%s)', n.nspname, :dim) AS halfvec,
                      format('%I', n.nspname) AS vec_ns
               FROM pg_catalog.pg_extension e
               JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
               WHERE e.extname = 'vector'"""
        ),
        {"dim": int(get_settings().embed_expected_dim)},
    ).mappings().one_or_none()
    if row is None or not row.get("halfvec"):
        raise StandardsIndexUnavailable("pgvector extension is missing")
    return str(row["halfvec"]), str(row["vec_ns"])


def _jieba_config(conn: Connection) -> str:
    """Return a schema-qualified jieba text-search config.

    The pg_jieba extension namespace need not be visible on the application's
    search_path (the kb_chunk generated column is likewise built with a
    qualified config), so never rely on a bare ``jiebacfg`` lookup.
    """
    value = conn.scalar(
        text(
            """SELECT format('%I.jiebacfg', n.nspname)
               FROM pg_catalog.pg_extension e
               JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
               WHERE e.extname = 'pg_jieba'"""
        )
    )
    if not isinstance(value, str) or not value:
        raise StandardsIndexUnavailable("pg_jieba extension is missing")
    return value


def resolve_standards_index(
    conn: Connection,
    *,
    index_version: str | None = None,
    model: str | None = None,
) -> tuple[str, str]:
    """Resolve the latest ready/published index containing standard chunks.

    Explicit overrides are validated; when absent, the newest ready index is
    selected by publication time. No hardcoded ``wave02-standards-v1`` or
    model pin lives in the service.
    """
    where = [
        "i.status = 'ready'",
        "p.status = 'published'",
        "EXISTS (SELECT 1 FROM kb_chunk c "
        "WHERE c.index_version = i.index_version AND c.corpus = 'standard')",
    ]
    params: dict[str, Any] = {}
    if index_version:
        where.append("i.index_version = :index_version")
        params["index_version"] = index_version.strip()
    if model:
        where.append("i.model = :model")
        params["model"] = model.strip()
    row = conn.execute(
        text(
            f"""SELECT i.index_version, i.model
                FROM wave03_index i
                JOIN governance_publish p USING (publish_id)
                WHERE {' AND '.join(where)}
                ORDER BY p.published_at DESC, i.index_version DESC
                LIMIT 1"""
        ),
        params,
    ).mappings().one_or_none()
    if row is None:
        detail = "ready standards index not found"
        if index_version:
            detail = f"ready standards index {index_version!r} not found"
        raise StandardsIndexUnavailable(detail)
    return str(row["index_version"]), str(row["model"])


def has_ready_standards_index(conn: Connection) -> bool:
    """Cheap capability check used before attaching optional QA references."""
    return bool(
        conn.scalar(
            text(
                """SELECT 1
                   FROM wave03_index i
                   JOIN governance_publish p USING (publish_id)
                   WHERE i.status = 'ready'
                     AND p.status = 'published'
                     AND EXISTS (
                         SELECT 1 FROM kb_chunk c
                         WHERE c.index_version = i.index_version
                           AND c.corpus = 'standard'
                     )
                   LIMIT 1"""
            )
        )
    )


def _status_weight(status: Any) -> float:
    return _STATUS_WEIGHTS.get(str(status or "unknown").strip(), 0.85)


def _parse_clause_query(q: str) -> tuple[str | None, str | None]:
    """Extract one clause number and the remaining standard token from a query."""
    tokens = [token for token in q.split() if token]
    clause_tokens = [token for token in tokens if re.fullmatch(r"\d+(?:\.\d+)+", token)]
    if len(clause_tokens) != 1:
        return None, None
    clause = clause_tokens[0]
    standard = " ".join(token for token in tokens if token != clause).strip()
    return clause, (standard or None)


def _resolve_filter_editions(
    conn: Connection,
    *,
    track: str | None,
    edition_ids: Sequence[str],
) -> tuple[list[str], bool]:
    """Resolve a track (and optional edition filter) to concrete edition ids.

    Returns ``(editions, empty)``. ``empty=True`` means the combination cannot
    match anything; callers must return an empty result instead of passing an
    empty array to ``= ANY`` (which would silently match nothing anyway).
    """
    requested = [value for value in edition_ids if value]
    if not track:
        return list(dict.fromkeys(requested)), False
    track_editions = {
        str(value)
        for value in conn.execute(
            text("SELECT DISTINCT edition_id FROM track_standard_rule WHERE track = :t"),
            {"t": track},
        ).scalars().all()
    }
    if requested:
        matched = sorted(track_editions.intersection(requested))
    else:
        matched = sorted(track_editions)
    return matched, len(matched) == 0


def _count_filtered_candidates(
    conn: Connection,
    *,
    index_version: str,
    view: str | None,
    citable_only: bool,
    edition_ids: Sequence[str],
) -> int:
    """Cheap selectivity probe; drives exact-vs-ANN routing (not the planner)."""
    return int(
        conn.scalar(
            text(
                """SELECT count(*)
                   FROM kb_chunk c
                   WHERE c.index_version = :index_version
                     AND c.corpus = 'standard'
                     AND c.active
                     AND (CAST(:view AS text) IS NULL OR c.view = CAST(:view AS text))
                     AND (NOT :citable_only OR c.citable = true)
                     AND (NOT :filter_editions
                          OR c.edition_id = ANY(CAST(:edition_ids AS text[])))"""
            ),
            {
                "index_version": index_version,
                "view": view,
                "citable_only": bool(citable_only),
                "filter_editions": bool(edition_ids),
                "edition_ids": list(edition_ids),
            },
        )
    )


def _corpus_row_count(conn: Connection, *, index_version: str, model: str) -> int:
    """Embedding rows served by an index; scales ``hnsw.max_scan_tuples``."""
    return int(
        conn.scalar(
            text(
                """SELECT count(*)
                   FROM kb_chunk c
                   JOIN kb_embedding b ON b.chunk_id = c.chunk_id AND b.corpus = 'standard'
                   WHERE c.index_version = :index_version
                     AND c.corpus = 'standard'
                     AND c.active
                     AND b.model = :model"""
            ),
            {"index_version": index_version, "model": model},
        )
    )


def _vector_candidates(
    conn: Connection,
    *,
    q_vec: str,
    halfvec: str,
    vec_ns: str,
    index_version: str,
    model: str,
    view: str | None,
    citable_only: bool,
    track: str | None,
    edition_ids: Sequence[str],
    limit: int,
) -> list[dict[str, Any]]:
    """Route between exact filtering and HNSW ANN based on selectivity.

    A post-filtered HNSW query silently truncates selective filters: with
    ``track='repair_fund'`` (31 of 25,040 chunks) it returned 0 rows. Resolve
    the filter to concrete edition ids first, count the filtered rows cheaply,
    then use a materialized exact scan for small filters and iterative HNSW
    for wide ones.
    """
    resolved_editions, empty = _resolve_filter_editions(
        conn, track=track, edition_ids=edition_ids
    )
    if empty:
        return []
    filtered_count = _count_filtered_candidates(
        conn,
        index_version=index_version,
        view=view,
        citable_only=citable_only,
        edition_ids=resolved_editions,
    )
    if filtered_count == 0:
        return []
    settings = get_settings()
    exact = filtered_count <= settings.standards_exact_scan_max_rows
    snapshot = _snapshot_gucs(conn, _HNSW_GUCS)
    try:
        if exact:
            logger.debug(
                "standards vector route=exact filtered=%s limit=%s",
                filtered_count,
                limit,
            )
            return _vector_candidates_exact(
                conn,
                q_vec=q_vec,
                halfvec=halfvec,
                vec_ns=vec_ns,
                index_version=index_version,
                model=model,
                view=view,
                citable_only=citable_only,
                edition_ids=resolved_editions,
                limit=limit,
            )
        corpus_rows = _corpus_row_count(conn, index_version=index_version, model=model)
        logger.debug(
            "standards vector route=ann filtered=%s corpus=%s limit=%s",
            filtered_count,
            corpus_rows,
            limit,
        )
        _set_local_guc(conn, "enable_seqscan", "off")
        _set_local_guc(conn, "hnsw.ef_search", str(max(100, int(limit) * 2)))
        _set_local_guc(conn, "hnsw.iterative_scan", "relaxed_order")
        _set_local_guc(conn, "hnsw.max_scan_tuples", str(max(40000, corpus_rows * 2)))
        return _vector_candidates_ann(
            conn,
            q_vec=q_vec,
            halfvec=halfvec,
            vec_ns=vec_ns,
            index_version=index_version,
            model=model,
            view=view,
            citable_only=citable_only,
            edition_ids=resolved_editions,
            limit=limit,
        )
    finally:
        _restore_gucs(conn, snapshot)


def _exact_vector_sql(*, halfvec: str, vec_ns: str) -> str:
    """Exact top-k SQL: materialize the filtered set, then sort by distance."""
    return f"""WITH filtered AS MATERIALIZED (
                    SELECT c.chunk_id
                    FROM kb_chunk c
                    WHERE c.index_version = :index_version
                      AND c.corpus = 'standard'
                      AND c.active
                      AND (CAST(:view AS text) IS NULL OR c.view = CAST(:view AS text))
                      AND (NOT :citable_only OR c.citable = true)
                      AND (NOT :filter_editions
                           OR c.edition_id = ANY(CAST(:edition_ids AS text[])))
                )
                SELECT {_COMMON_SELECT},
                       b.emb OPERATOR({vec_ns}.<=>) CAST(:q_vec AS {halfvec}) AS distance
                FROM filtered f
                JOIN kb_embedding b ON b.chunk_id = f.chunk_id AND b.corpus = 'standard'
                JOIN kb_chunk c ON c.chunk_id = f.chunk_id
                JOIN standard_edition se ON se.edition_id = c.edition_id
                JOIN standards s ON s.standard_id = se.standard_id
                WHERE b.model = :model
                ORDER BY distance
                LIMIT :vec_limit"""


def _ann_vector_sql(*, halfvec: str, vec_ns: str) -> str:
    """HNSW SQL; requires ``hnsw.iterative_scan`` for selective filters."""
    return f"""SELECT {_COMMON_SELECT},
                       b.emb OPERATOR({vec_ns}.<=>) CAST(:q_vec AS {halfvec}) AS distance
                FROM kb_embedding b
                JOIN kb_chunk c ON c.chunk_id = b.chunk_id
                JOIN standard_edition se ON se.edition_id = c.edition_id
                JOIN standards s ON s.standard_id = se.standard_id
                WHERE {_COMMON_WHERE}
                  AND b.corpus = 'standard'
                  AND b.model = :model
                ORDER BY b.emb OPERATOR({vec_ns}.<=>) CAST(:q_vec AS {halfvec})
                LIMIT :vec_limit"""


def _vector_candidates_exact(
    conn: Connection,
    *,
    q_vec: str,
    halfvec: str,
    vec_ns: str,
    index_version: str,
    model: str,
    view: str | None,
    citable_only: bool,
    edition_ids: Sequence[str],
    limit: int,
) -> list[dict[str, Any]]:
    """Exact top-k: materialize the filtered set first, then sort by distance.

    ``MATERIALIZED`` is what keeps the planner from turning this back into an
    HNSW scan with a post-filter that truncates the result.
    """
    rows = conn.execute(
        text(_exact_vector_sql(halfvec=halfvec, vec_ns=vec_ns)),
        {
            "q_vec": q_vec,
            "index_version": index_version,
            "model": model,
            "view": view,
            "citable_only": bool(citable_only),
            "filter_editions": bool(edition_ids),
            "edition_ids": list(edition_ids),
            "vec_limit": int(limit),
        },
    ).mappings().all()
    return [dict(row) for row in rows]


def _vector_candidates_ann(
    conn: Connection,
    *,
    q_vec: str,
    halfvec: str,
    vec_ns: str,
    index_version: str,
    model: str,
    view: str | None,
    citable_only: bool,
    edition_ids: Sequence[str],
    limit: int,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(_ann_vector_sql(halfvec=halfvec, vec_ns=vec_ns)),
        {
            "q_vec": q_vec,
            "index_version": index_version,
            "model": model,
            "view": view,
            "citable_only": bool(citable_only),
            "filter_editions": bool(edition_ids),
            "edition_ids": list(edition_ids),
            "vec_limit": int(limit),
        },
    ).mappings().all()
    return [dict(row) for row in rows]


def _query_lexemes(conn: Connection, *, q_text: str, jieba_cfg: str) -> list[str]:
    """Return non-blank jieba lexemes for the query (empty for stopwords)."""
    values = conn.scalar(
        text(
            """SELECT tsvector_to_array(
                          to_tsvector(CAST(:jieba_cfg AS regconfig), :q_text))"""
        ),
        {"jieba_cfg": jieba_cfg, "q_text": q_text},
    ) or []
    return [str(value) for value in values if str(value).strip()]


def _lexical_candidates(
    conn: Connection,
    *,
    q_text: str,
    jieba_cfg: str,
    index_version: str,
    view: str | None,
    citable_only: bool,
    edition_ids: Sequence[str],
    limit: int,
) -> list[dict[str, Any]]:
    clause_token, standard_token = _parse_clause_query(q_text)
    standard_like = f"%{_escape_like(standard_token)}%" if standard_token else None
    lexeme_limit = get_settings().standards_lexeme_limit
    lexeme_total = int(
        conn.scalar(
            text(
                """SELECT cardinality(tsvector_to_array(
                              to_tsvector(CAST(:jieba_cfg AS regconfig), :q_text)))"""
            ),
            {"jieba_cfg": jieba_cfg, "q_text": q_text},
        )
        or 0
    )
    if lexeme_total > lexeme_limit:
        logger.info(
            "standards lexical query truncated lexemes total=%s kept=%s",
            lexeme_total,
            lexeme_limit,
        )
    rows = conn.execute(
        text(
            f"""WITH lexical_query AS (
                    SELECT to_tsquery(
                        CAST(:jieba_cfg AS regconfig),
                        (
                            SELECT string_agg(quote_literal(lexeme), ' | ')
                            FROM (
                                SELECT lexeme
                                FROM unnest(
                                    tsvector_to_array(to_tsvector(CAST(:jieba_cfg AS regconfig), :q_text))
                                ) AS lexeme
                                WHERE btrim(lexeme) <> ''
                                ORDER BY length(lexeme) DESC, lexeme ASC
                                LIMIT :lexeme_limit
                            ) ranked
                        )
                    ) AS query
                ),
                fts_hits AS (
                    -- The inner LIMIT must keep the best-ranked hits, not an
                    -- arbitrary heap sample: without ORDER BY, physical row
                    -- order (changed by any kb_chunk UPDATE) silently decides
                    -- which lexemes reach the outer ranking.
                    SELECT c.chunk_id
                    FROM kb_chunk c
                    CROSS JOIN lexical_query lq
                    WHERE c.index_version = :index_version
                      AND c.corpus = 'standard'
                      AND c.active
                      AND c.tsv @@ lq.query
                    ORDER BY ts_rank_cd(c.tsv, lq.query) DESC,
                             c.edition_id ASC,
                             c.clause_no ASC NULLS LAST,
                             c.fragment_no ASC
                    LIMIT :lex_limit
                )
                SELECT {_COMMON_SELECT},
                    COALESCE((
                        c.edition_id = :q_exact
                        OR c.clause_no = :q_exact
                        OR c.locator->>'table_no' = :q_exact
                        OR (
                            :filter_exact_clause
                            AND c.clause_no = CAST(:clause_token AS text)
                            AND (CAST(:standard_like AS text) IS NULL
                                 OR c.content ILIKE CAST(:standard_like AS text) ESCAPE '\\')
                        )
                    ), false) AS exact_match
                FROM kb_chunk c
                JOIN standard_edition se ON se.edition_id = c.edition_id
                JOIN standards s ON s.standard_id = se.standard_id
                WHERE {_COMMON_WHERE}
                  AND (
                      c.edition_id = :q_exact
                      OR c.clause_no = :q_exact
                      OR c.locator->>'table_no' = :q_exact
                      OR c.content ILIKE :q_like ESCAPE '\\'
                      OR c.chunk_id IN (SELECT chunk_id FROM fts_hits)
                      OR (
                          :filter_exact_clause
                          AND c.clause_no = CAST(:clause_token AS text)
                          AND (CAST(:standard_like AS text) IS NULL
                               OR c.content ILIKE CAST(:standard_like AS text))
                      )
                  )
                ORDER BY
                    (c.edition_id = :q_exact OR c.clause_no = :q_exact
                     OR c.locator->>'table_no' = :q_exact) DESC NULLS LAST,
                    (:filter_exact_clause AND c.clause_no = CAST(:clause_token AS text)
                     AND (CAST(:standard_like AS text) IS NULL
                          OR c.content ILIKE CAST(:standard_like AS text))) DESC NULLS LAST,
                    ts_rank_cd(c.tsv, (SELECT query FROM lexical_query)) DESC,
                    c.edition_id ASC, c.clause_no ASC NULLS LAST, c.fragment_no ASC
                LIMIT :lex_limit"""
        ),
        {
            "q_exact": q_text,
            "q_like": f"%{_escape_like(q_text)}%",
            "q_text": q_text,
            "jieba_cfg": jieba_cfg,
            "clause_token": clause_token or "",
            "standard_like": standard_like,
            "filter_exact_clause": bool(clause_token),
            "index_version": index_version,
            "view": view,
            "citable_only": bool(citable_only),
            "filter_editions": bool(edition_ids),
            "edition_ids": list(edition_ids),
            "lexeme_limit": lexeme_limit,
            "lex_limit": int(limit),
        },
    ).mappings().all()
    return [dict(row) for row in rows]


def _related_table_candidates(
    conn: Connection,
    *,
    fused: Sequence[dict[str, Any]],
    index_version: str,
    view: str | None,
    citable_only: bool,
) -> list[dict[str, Any]]:
    """Attach tables referenced by the top clause hits (Plan v2.2 §4.4).

    A clause hit carries ``clause_no``; the table chunks that belong to it live
    in ``view='table'`` with ``locator->>'parent_clause_no'`` set. When the
    caller explicitly asks for ``view='clause'`` we must not smuggle tables in.
    """
    if view is not None:
        return []
    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for candidate in fused:
        row = candidate["row"]
        if str(row.get("view") or "clause") == "table":
            continue
        edition_id = str(row.get("edition_id") or "")
        clause_key = str(row.get("parent_clause_no") or row.get("clause_no") or "")
        if not edition_id or not clause_key:
            continue
        pair = (edition_id, clause_key)
        if pair in seen:
            continue
        seen.add(pair)
        pairs.append(pair)
        if len(pairs) >= RELATED_TABLE_SOURCE_LIMIT:
            break
    if not pairs:
        return []
    params: dict[str, Any] = {
        "index_version": index_version,
        "citable_only": bool(citable_only),
        "row_limit": RELATED_TABLE_ROW_LIMIT,
    }
    conditions: list[str] = []
    for index, (edition_id, clause_key) in enumerate(pairs):
        params[f"rel_ed_{index}"] = edition_id
        params[f"rel_key_{index}"] = clause_key
        conditions.append(
            f"(c.edition_id = :rel_ed_{index} AND "
            f"COALESCE(c.locator->>'parent_clause_no', c.clause_no) = :rel_key_{index})"
        )
    rows = conn.execute(
        text(
            f"""SELECT {_COMMON_SELECT}
                FROM kb_chunk c
                JOIN standard_edition se ON se.edition_id = c.edition_id
                JOIN standards s ON s.standard_id = se.standard_id
                WHERE c.index_version = :index_version
                  AND c.corpus = 'standard'
                  AND c.active
                  AND c.view = 'table'
                  AND (NOT :citable_only OR c.citable = true)
                  AND ({' OR '.join(conditions)})
                ORDER BY c.edition_id ASC,
                         COALESCE(c.locator->>'parent_clause_no', c.clause_no) ASC,
                         c.locator->>'table_id' NULLS LAST,
                         c.fragment_no ASC
                LIMIT :row_limit"""
        ),
        params,
    ).mappings().all()
    return [dict(row) for row in rows]


def _distance_key(row: dict[str, Any]) -> float:
    value = row.get("distance")
    try:
        return float(value) if value is not None else float("inf")
    except (TypeError, ValueError):
        return float("inf")


def _fuse_candidates(
    vector_rows: Sequence[dict[str, Any]],
    lexical_rows: Sequence[dict[str, Any]],
    related_rows: Sequence[dict[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Reciprocal Rank Fusion with the three-tier edition status soft weight."""
    merged: dict[int, dict[str, Any]] = {}
    for rank, row in enumerate(vector_rows, start=1):
        key = int(row["chunk_id"])
        candidate = merged.setdefault(
            key,
            {"row": row, "rrf": 0.0, "matched": set(),
             "vector_rank": None, "lexical_rank": None},
        )
        candidate["rrf"] += VECTOR_RRF_WEIGHT / (RRF_K + rank)
        candidate["matched"].add("vector")
        candidate["vector_rank"] = rank
    for rank, row in enumerate(lexical_rows, start=1):
        key = int(row["chunk_id"])
        candidate = merged.setdefault(
            key,
            {"row": row, "rrf": 0.0, "matched": set(),
             "vector_rank": None, "lexical_rank": None},
        )
        candidate["rrf"] += LEXICAL_RRF_WEIGHT / (RRF_K + rank)
        candidate["matched"].add("lexical")
        candidate["lexical_rank"] = rank
        candidate["exact_match"] = bool(candidate.get("exact_match") or row.get("exact_match"))
    for rank, row in enumerate(related_rows, start=1):
        key = int(row["chunk_id"])
        candidate = merged.setdefault(
            key,
            {"row": row, "rrf": 0.0, "matched": set(),
             "vector_rank": None, "lexical_rank": None},
        )
        candidate["rrf"] += RELATED_TABLE_RRF_WEIGHT / (RRF_K + rank)
        candidate["matched"].add("related_table")
        candidate["related_rank"] = rank
    for candidate in merged.values():
        candidate["status_weight"] = _status_weight(candidate["row"].get("edition_status"))
        # An exact standard/clause/table hit must not be buried by a
        # semantically similar vector neighbour; the status weight still
        # orders current > unknown > abolished among exact matches.
        base = candidate["rrf"] + (1.0 if candidate.get("exact_match") else 0.0)
        candidate["score"] = base * candidate["status_weight"]
    return sorted(
        merged.values(),
        key=lambda candidate: (
            -candidate["score"],
            -candidate["status_weight"],
            _distance_key(candidate["row"]),
            str(candidate["row"].get("edition_id") or ""),
            str(candidate["row"].get("view") or ""),
            str(candidate["row"].get("clause_no") or ""),
            int(candidate["row"]["chunk_id"]),
        ),
    )


def _attach_related_tables(
    folded: Sequence[dict[str, Any]],
    related_by_parent: dict[tuple[str, str], list[dict[str, Any]]],
    *,
    top_k: int,
) -> list[dict[str, Any]]:
    """Insert a clause's related tables directly after the clause.

    A flat RRF rank cannot surface them: the fused pool holds ~100 direct
    candidates whose RRF scores (>=1/110) exceed even a rank-1 related table at
    weight 0.3 (0.3/61). The relationship is structural (table belongs to
    clause), so the table is attached after its parent clause while the low RRF
    weight still orders multiple attached tables among themselves.
    """
    final: list[dict[str, Any]] = []
    seen: set[int] = set()
    for item in folded:
        if len(final) >= top_k:
            break
        chunk_id = int(item["row"]["chunk_id"])
        if chunk_id in seen:
            continue
        final.append(item)
        seen.add(chunk_id)
        row = item["row"]
        if str(row.get("view") or "clause") == "table":
            continue
        parent_key = (
            str(row.get("edition_id") or ""),
            str(row.get("parent_clause_no") or row.get("clause_no") or ""),
        )
        for related in related_by_parent.get(parent_key, [])[:2]:
            if len(final) >= top_k:
                break
            related_id = int(related["row"]["chunk_id"])
            if related_id in seen:
                continue
            final.append(related)
            seen.add(related_id)
    return final


def _fold_candidates(
    candidates: Sequence[dict[str, Any]],
    *,
    group_limit: int,
) -> list[dict[str, Any]]:
    """Keep at most ``group_limit`` fragments per table/clause and record folds."""
    kept: list[dict[str, Any]] = []
    first_by_group: dict[tuple[str, str], dict[str, Any]] = {}
    counts: dict[tuple[str, str], int] = {}
    for candidate in candidates:
        row = candidate["row"]
        view = str(row.get("view") or "clause")
        group_value = row.get("table_id") if view == "table" else row.get("clause_id")
        group_key = (view, str(group_value) if group_value else f"chunk:{row['chunk_id']}")
        count = counts.get(group_key, 0)
        if count < group_limit:
            counts[group_key] = count + 1
            item = dict(candidate)
            item["collapsed_count"] = 0
            item["folded_pages"] = []
            kept.append(item)
            first_by_group.setdefault(group_key, item)
            continue
        retained = first_by_group[group_key]
        retained["collapsed_count"] += 1
        page_from = row.get("page_from")
        page_to = row.get("page_to")
        if page_from is not None and page_to is not None:
            pages = [int(page_from), int(page_to)]
            if pages not in retained["folded_pages"]:
                retained["folded_pages"].append(pages)
    for item in kept:
        pages = item["folded_pages"]
        item["folded_page_from"] = min(page[0] for page in pages) if pages else None
        item["folded_page_to"] = max(page[1] for page in pages) if pages else None
    return kept


def _row_to_item(
    candidate: dict[str, Any],
    *,
    notices_by_ed: dict[str, dict[str, str]],
) -> dict[str, Any]:
    row = candidate["row"]
    view = str(row.get("view") or "clause")
    edition_id = str(row.get("edition_id") or "")
    edition_status = str(row.get("edition_status") or "unknown")
    citable = bool(row.get("citable"))
    clause_no = str(row.get("clause_no") or "")
    table_no = row.get("table_no")
    parent_clause_no = row.get("parent_clause_no")
    title = row.get("title")
    if view == "table":
        heading = f"表 {table_no or ''}".strip()
        if title:
            heading += f" {title}"
        if parent_clause_no:
            heading += f"（关联条文 {parent_clause_no}）"
        schema_clause_no = str(parent_clause_no or clause_no or "")
    else:
        heading = f"第 {clause_no} 条" if clause_no else "条文"
        if row.get("text_part") and row["text_part"] != "正文":
            heading += f"（{row['text_part']}）"
        schema_clause_no = clause_no
    locator = row.get("locator") or {}
    if isinstance(locator, str):
        try:
            locator = json.loads(locator)
        except ValueError:
            locator = {}
    notice = notices_by_ed.get(edition_id) if edition_status == "废止" else None
    return {
        "evidence_id": None,
        "edition_id": edition_id,
        "standard_code": str(row.get("standard_code") or ""),
        "standard_name": str(row.get("standard_name") or ""),
        "version": str(row.get("edition_version") or ""),
        "edition_status": edition_status,
        "abolished_notice": (
            notice["warning"] if notice
            else ("已废止，仅作历史说明" if edition_status == "废止" else None)
        ),
        "current_edition_id": (
            notice.get("current_edition_id") if notice
            else ("待核" if edition_status == "废止" else None)
        ),
        "tracks": [],
        "clause_no": schema_clause_no,
        "text_part": str(row.get("text_part") or ""),
        "heading": heading,
        "text": row.get("content"),
        "citable": citable,
        "transcription_verified": citable,
        "pdf_available": False,
        "page_from": int(row["page_from"]) if row.get("page_from") is not None else None,
        "page_to": int(row["page_to"]) if row.get("page_to") is not None else None,
        "pdf_url": None,
        "reason": None if citable else "待核验参考（citable=false，不可作正式引用）",
        "view": view,
        "table_id": row.get("table_id"),
        "table_no": table_no,
        "parent_clause_no": parent_clause_no,
        "title": title,
        "locator": locator,
        "score": round(float(candidate["score"]), 6),
        "matched_by": sorted(candidate["matched"]),
        "collapsed_count": int(candidate.get("collapsed_count", 0)),
        "folded_pages": list(candidate.get("folded_pages") or []),
        "folded_page_from": candidate.get("folded_page_from"),
        "folded_page_to": candidate.get("folded_page_to"),
        "reference_only": not citable,
    }


def search_standards_hybrid(
    conn: Connection,
    *,
    org_code: str,
    q: str,
    track: str | None = None,
    edition_id: str | None = None,
    edition_ids: Sequence[str] | None = None,
    view: str | None = None,
    citable_only: bool = False,
    top_k: int = 10,
    recall_limit: int = DEFAULT_RECALL_LIMIT,
    group_limit: int = 1,
    index_version: str | None = None,
    model: str | None = None,
    client: EmbeddingClient | None = None,
) -> dict[str, Any]:
    """Hybrid vector + lexical search with RRF, status weighting and folding.

    ``EmbeddingServiceUnavailable`` is never swallowed: callers must surface a
    503 rather than degrading to keyword-only search.
    """
    del org_code  # Standards catalog is shared; evidence tokens are issued by the API route
    q_clean = _validate_search_text(q)
    if not q_clean:
        raise InvalidSearchInput("hybrid standards search requires a non-empty query")
    if view not in (None, "clause", "table"):
        raise InvalidSearchInput("view must be 'clause', 'table', or None")
    top_k = max(1, min(int(top_k), 100))
    recall_limit = max(1, min(int(recall_limit), 200))
    group_limit = max(1, min(int(group_limit), 2))
    track_clean = track.strip() if track and track.strip() and track.strip().lower() != "all" else None
    editions = list(dict.fromkeys(
        value.strip()
        for value in [edition_id, *(edition_ids or [])]
        if value and str(value).strip()
    ))
    resolved_version, resolved_model = resolve_standards_index(
        conn, index_version=index_version, model=model
    )
    if not conn.in_transaction():
        raise ValueError("hybrid standards search requires an open transaction for SET LOCAL")

    settings = get_settings()
    # Resolve the track filter once, to concrete edition ids; the exact/ANN
    # router below then only needs ``edition_id = ANY(...)``.
    resolved_editions, empty_filter = _resolve_filter_editions(
        conn, track=track_clean, edition_ids=editions
    )
    if empty_filter:
        return {
            "items": [],
            "total": 0,
            "abolished_notices": [],
            "search_mode": "hybrid",
            "index_version": resolved_version,
            "model": resolved_model,
        }

    # Stopword/punctuation-only queries (e.g. "的了吗", "---") have no lexical
    # signal; returning pure vector neighbours for them is noise. Return an
    # empty set instead of embedding a query that has no retrieval value.
    jieba_cfg = _jieba_config(conn)
    if not _query_lexemes(conn, q_text=q_clean, jieba_cfg=jieba_cfg):
        logger.info("standards hybrid query has no lexical signal: %r", q_clean)
        return {
            "items": [],
            "total": 0,
            "abolished_notices": [],
            "search_mode": "hybrid",
            "index_version": resolved_version,
            "model": resolved_model,
        }

    # Shared process-level client: the HTTP connection pool is reused and the
    # client is never closed per query (caller-supplied clients are not closed).
    client = client or _shared_embedding_client(settings)
    q_vec = client.embed_query(q_clean)
    if len(q_vec) != int(settings.embed_expected_dim):
        raise EmbeddingServiceUnavailable(
            f"query embedding dimension {len(q_vec)} != {settings.embed_expected_dim}"
        )
    if any(not math.isfinite(float(value)) for value in q_vec):
        raise EmbeddingServiceUnavailable("query embedding contains a non-finite value")
    halfvec, vec_ns = _vector_types(conn)
    q_vec_json = json.dumps([float(value) for value in q_vec], allow_nan=False)

    timeout_snapshot = _snapshot_gucs(conn, ("statement_timeout",))
    try:
        if settings.search_statement_timeout_ms > 0:
            _set_local_guc(
                conn, "statement_timeout", str(settings.search_statement_timeout_ms)
            )
        vector_rows = _vector_candidates(
            conn,
            q_vec=q_vec_json,
            halfvec=halfvec,
            vec_ns=vec_ns,
            index_version=resolved_version,
            model=resolved_model,
            view=view,
            citable_only=citable_only,
            track=None,
            edition_ids=resolved_editions,
            limit=recall_limit,
        )
        lexical_rows = _lexical_candidates(
            conn,
            q_text=q_clean,
            jieba_cfg=jieba_cfg,
            index_version=resolved_version,
            view=view,
            citable_only=citable_only,
            edition_ids=resolved_editions,
            limit=recall_limit,
        )
        preliminary = _fuse_candidates(vector_rows, lexical_rows)
        related_rows = _related_table_candidates(
            conn,
            fused=preliminary[:10],
            index_version=resolved_version,
            view=view,
            citable_only=citable_only,
        )
    finally:
        _restore_gucs(conn, timeout_snapshot)
    fused = _fuse_candidates(vector_rows, lexical_rows, related_rows)
    folded = _fold_candidates(fused, group_limit=group_limit)
    related_by_parent: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for candidate in folded:
        if "related_table" not in candidate["matched"]:
            continue
        row = candidate["row"]
        parent_key = (
            str(row.get("edition_id") or ""),
            str(row.get("parent_clause_no") or row.get("clause_no") or ""),
        )
        related_by_parent.setdefault(parent_key, []).append(candidate)
    folded = _attach_related_tables(folded, related_by_parent, top_k=top_k)

    abolished_editions = sorted({
        str(candidate["row"].get("edition_id") or "")
        for candidate in folded
        if str(candidate["row"].get("edition_status") or "") == "废止"
    })
    notices = resolve_abolished_edition_notices(abolished_editions)
    notices_by_ed = {notice["edition_id"]: notice for notice in notices}
    for edition in abolished_editions:
        if edition and edition not in notices_by_ed:
            notice = {
                "edition_id": edition,
                "status": "废止",
                "warning": "已废止，仅作历史说明",
                "current_edition_id": "待核",
            }
            notices.append(notice)
            notices_by_ed[edition] = notice

    items = [_row_to_item(candidate, notices_by_ed=notices_by_ed) for candidate in folded]
    return {
        "items": items,
        "total": len(items),
        "abolished_notices": notices,
        "search_mode": "hybrid",
        "index_version": resolved_version,
        "model": resolved_model,
    }

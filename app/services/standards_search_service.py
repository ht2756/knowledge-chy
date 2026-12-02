"""Track-, edition-, and authorization-aware standard clause search service."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Connection, text

from app.repo.evidence_repo import (
    _CLAUSE_REVIEW_SQL,
    _PAGES_READABLE_SQL,
    ensure_clause_evidence_token,
    evaluate_clause_row,
)
from core.report import resolve_abolished_edition_notices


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
    q_clean = (q or "").strip()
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
                c.clause_no ILIKE :q_like
                OR c.edition_id ILIKE :q_like
                OR s.name ILIKE :q_like
                OR s.code ILIKE :q_like
                OR (c.transcription_verified = true AND c.text_part = '正文' AND c.text ILIKE :q_like)
            )
            """
        )
        params["q_like"] = f"%{q_clean}%"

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

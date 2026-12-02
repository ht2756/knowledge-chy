"""Repository queries for immutable report revisions and render jobs."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import Connection, text

from app.config import get_settings


def get_revision_by_idempotency_key(
    conn: Connection,
    *,
    case_id: int,
    idempotency_key: str,
) -> dict[str, Any] | None:
    """Lookup a frozen report revision by (case_id, idempotency_key)."""
    row = conn.execute(
        text(
            """
            SELECT
                rr.revision_id, rr.case_id, rr.revision_no, rr.turn_id, rr.publish_id,
                rr.fact_version, rr.template_version, rr.idempotency_key,
                rr.request_sha256, rr.review_status, rr.report_json,
                rr.docx_path, rr.pdf_path, rr.pdf_sha256, rr.status,
                rr.created_by, rr.created_at
            FROM report_revision rr
            WHERE rr.case_id = :case_id
              AND rr.idempotency_key = :idempotency_key
            LIMIT 1
            """
        ),
        {"case_id": case_id, "idempotency_key": idempotency_key},
    ).mappings().first()
    return dict(row) if row is not None else None


def get_next_revision_no(conn: Connection, *, case_id: int) -> int:
    """Compute next sequential revision_no for a locked assessment_case."""
    row = conn.execute(
        text(
            """
            SELECT COALESCE(MAX(revision_no), 0) + 1
            FROM report_revision
            WHERE case_id = :case_id
            """
        ),
        {"case_id": case_id},
    ).one()
    return int(row[0])


def insert_report_revision_and_job(
    conn: Connection,
    *,
    case_id: int,
    revision_no: int,
    turn_id: int,
    publish_id: int | None,
    fact_version: int,
    template_version: str,
    idempotency_key: str,
    request_sha256: str,
    report_json: dict[str, Any],
    docx_path: str,
    pdf_path: str,
    created_by: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Insert an immutable report_revision and its initial pending render job."""
    rev = conn.execute(
        text(
            """
            INSERT INTO report_revision (
                case_id, revision_no, turn_id, publish_id, fact_version,
                template_version, idempotency_key, request_sha256,
                review_status, report_json, docx_path, pdf_path, status, created_by
            )
            VALUES (
                :case_id, :revision_no, :turn_id, :publish_id, :fact_version,
                :template_version, :idempotency_key, :request_sha256,
                'unreviewed', CAST(:report_json AS JSONB), :docx_path, :pdf_path, 'frozen', :created_by
            )
            RETURNING
                revision_id, case_id, revision_no, turn_id, publish_id,
                fact_version, template_version, idempotency_key, request_sha256,
                review_status, report_json, docx_path, pdf_path, pdf_sha256,
                status, created_by, created_at
            """
        ),
        {
            "case_id": case_id,
            "revision_no": revision_no,
            "turn_id": turn_id,
            "publish_id": publish_id,
            "fact_version": fact_version,
            "template_version": template_version,
            "idempotency_key": idempotency_key,
            "request_sha256": request_sha256,
            "report_json": json.dumps(report_json, ensure_ascii=False),
            "docx_path": docx_path,
            "pdf_path": pdf_path,
            "created_by": created_by,
        },
    ).mappings().one()

    job = conn.execute(
        text(
            """
            INSERT INTO report_render_job (revision_id, status, attempt_count)
            VALUES (:revision_id, 'pending', 0)
            RETURNING job_id, revision_id, status, attempt_count, error_message, created_at, updated_at
            """
        ),
        {"revision_id": int(rev["revision_id"])},
    ).mappings().one()

    return dict(rev), dict(job)


def get_latest_job_for_revision(
    conn: Connection,
    *,
    revision_id: int,
    for_update: bool = False,
) -> dict[str, Any] | None:
    """Fetch the latest render job for a revision."""
    lock_sql = " FOR UPDATE" if for_update else ""
    row = conn.execute(
        text(
            f"""
            SELECT job_id, revision_id, status, attempt_count, error_message,
                   docx_sha256, pdf_sha256, created_at, updated_at
            FROM report_render_job
            WHERE revision_id = :revision_id
            ORDER BY job_id DESC
            LIMIT 1{lock_sql}
            """
        ),
        {"revision_id": revision_id},
    ).mappings().first()
    return dict(row) if row is not None else None


def get_revision_for_org(
    conn: Connection,
    *,
    revision_id: int,
    org_code: str,
) -> dict[str, Any] | None:
    """Fetch report_revision strictly scoped to assessment_case.org_code."""
    row = conn.execute(
        text(
            """
            SELECT
                rr.revision_id, rr.case_id, rr.revision_no, rr.turn_id, rr.publish_id,
                rr.fact_version, rr.template_version, rr.idempotency_key,
                rr.request_sha256, rr.review_status, rr.report_json,
                rr.docx_path, rr.pdf_path, rr.pdf_sha256, rr.status,
                rr.created_by, rr.created_at
            FROM report_revision rr
            JOIN assessment_case ac ON ac.case_id = rr.case_id
            WHERE rr.revision_id = :revision_id
              AND ac.org_code = :org_code
            LIMIT 1
            """
        ),
        {"revision_id": revision_id, "org_code": org_code},
    ).mappings().first()
    return dict(row) if row is not None else None


def list_field_reviews_for_revision(
    conn: Connection,
    *,
    revision_id: int,
) -> list[dict[str, Any]]:
    """Fetch all appended field review records for a report revision in chronological order."""
    rows = conn.execute(
        text(
            """
            SELECT
                review_id,
                revision_id,
                case_id,
                track,
                verdict,
                final_grade,
                reason,
                review_kind,
                reviewer,
                reviewed_at
            FROM field_review
            WHERE revision_id = :revision_id
            ORDER BY reviewed_at ASC, review_id ASC
            """
        ),
        {"revision_id": revision_id},
    ).mappings().all()
    return [
        {
            "review_id": int(r["review_id"]),
            "revision_id": int(r["revision_id"]),
            "case_id": int(r["case_id"]),
            "track": str(r["track"]),
            "verdict": str(r["verdict"]),
            "final_grade": r["final_grade"],
            "reason": r["reason"],
            "review_kind": str(r["review_kind"]),
            "reviewer": str(r["reviewer"]),
            "reviewed_at": r["reviewed_at"].isoformat(),
        }
        for r in rows
    ]


def list_field_reviews_for_case(
    conn: Connection,
    *,
    case_id: int,
) -> dict[int, list[dict[str, Any]]]:
    """Batch-fetch field review records grouped by revision_id for a case."""
    rows = conn.execute(
        text(
            """
            SELECT
                review_id,
                revision_id,
                case_id,
                track,
                verdict,
                final_grade,
                reason,
                review_kind,
                reviewer,
                reviewed_at
            FROM field_review
            WHERE case_id = :case_id
            ORDER BY reviewed_at ASC, review_id ASC
            """
        ),
        {"case_id": case_id},
    ).mappings().all()
    grouped: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        rev_id = int(r["revision_id"])
        grouped.setdefault(rev_id, []).append(
            {
                "review_id": int(r["review_id"]),
                "revision_id": rev_id,
                "case_id": int(r["case_id"]),
                "track": str(r["track"]),
                "verdict": str(r["verdict"]),
                "final_grade": r["final_grade"],
                "reason": r["reason"],
                "review_kind": str(r["review_kind"]),
                "reviewer": str(r["reviewer"]),
                "reviewed_at": r["reviewed_at"].isoformat(),
            }
        )
    return grouped


def derive_review_summary(
    reviews: list[dict[str, Any]],
    case_tracks: list[str],
) -> dict[str, Any]:
    """Derive non-mutating review status from appended field_review rows."""
    real_tracks = sorted({str(r["track"]) for r in reviews if str(r.get("review_kind")) == "real"})
    test_tracks = sorted({str(r["track"]) for r in reviews if str(r.get("review_kind")) == "test"})
    expected = [str(t) for t in case_tracks if str(t).strip()] or ["repair_fund"]
    pending_real = [t for t in expected if t not in set(real_tracks)]

    if real_tracks:
        derived = "field_reviewed" if not pending_real else "partial_reviewed"
    elif test_tracks:
        derived = "test_reviewed"
    else:
        derived = "unreviewed"

    return {
        "derived_review_status": derived,
        "reviewed_tracks_real": real_tracks,
        "reviewed_tracks_test": test_tracks,
        "pending_tracks_real": pending_real,
        "field_reviews": reviews,
    }


def insert_field_review(
    conn: Connection,
    *,
    revision_id: int,
    case_id: int,
    track: str,
    verdict: str,
    final_grade: str | None,
    reason: str | None,
    review_kind: str,
    reviewer_user_id: int,
    reviewer: str,
    org_code: str,
) -> dict[str, Any]:
    """Append an immutable field review row without modifying report_revision."""
    row = conn.execute(
        text(
            """
            INSERT INTO field_review (
                revision_id,
                case_id,
                track,
                verdict,
                final_grade,
                reason,
                review_kind,
                reviewer_user_id,
                reviewer,
                org_code
            )
            VALUES (
                :revision_id,
                :case_id,
                :track,
                :verdict,
                :final_grade,
                :reason,
                :review_kind,
                :reviewer_user_id,
                :reviewer,
                :org_code
            )
            RETURNING
                review_id,
                revision_id,
                case_id,
                track,
                verdict,
                final_grade,
                reason,
                review_kind,
                reviewer,
                reviewed_at
            """
        ),
        {
            "revision_id": revision_id,
            "case_id": case_id,
            "track": track,
            "verdict": verdict,
            "final_grade": final_grade,
            "reason": reason,
            "review_kind": review_kind,
            "reviewer_user_id": reviewer_user_id,
            "reviewer": reviewer,
            "org_code": org_code,
        },
    ).mappings().one()
    return {
        "review_id": int(row["review_id"]),
        "revision_id": int(row["revision_id"]),
        "case_id": int(row["case_id"]),
        "track": str(row["track"]),
        "verdict": str(row["verdict"]),
        "final_grade": row["final_grade"],
        "reason": row["reason"],
        "review_kind": str(row["review_kind"]),
        "reviewer": str(row["reviewer"]),
        "reviewed_at": row["reviewed_at"].isoformat(),
    }


def get_latest_frozen_revision_id_for_case(conn: Connection, *, case_id: int) -> int | None:
    """Return the latest frozen revision_id for a case."""
    val = conn.execute(
        text(
            """
            SELECT revision_id
            FROM report_revision
            WHERE case_id = :case_id
              AND status = 'frozen'
            ORDER BY revision_no DESC
            LIMIT 1
            """
        ),
        {"case_id": case_id},
    ).scalar_one_or_none()
    return int(val) if val is not None else None


def list_revisions_for_case(conn: Connection, *, case_id: int) -> list[dict[str, Any]]:
    """List all report revisions for a case with their latest render job and derived review status."""
    case_tracks_row = conn.execute(
        text("SELECT tracks FROM assessment_case WHERE case_id = :case_id LIMIT 1"),
        {"case_id": case_id},
    ).scalar_one_or_none()
    case_tracks = list(case_tracks_row or ["repair_fund"])
    reviews_by_rev = list_field_reviews_for_case(conn, case_id=case_id)

    rows = conn.execute(
        text(
            """
            SELECT
                rr.revision_id,
                rr.case_id,
                rr.revision_no,
                rr.turn_id,
                rr.fact_version,
                rr.template_version,
                rr.review_status,
                rr.status,
                rr.pdf_sha256,
                rr.created_at,
                j.job_id,
                COALESCE(j.status, 'pending') AS job_status,
                COALESCE(j.attempt_count, 0) AS attempt_count,
                j.error_message,
                j.updated_at
            FROM report_revision rr
            LEFT JOIN LATERAL (
                SELECT job_id, status, attempt_count, error_message, updated_at
                FROM report_render_job
                WHERE revision_id = rr.revision_id
                ORDER BY job_id DESC
                LIMIT 1
            ) j ON true
            WHERE rr.case_id = :case_id
            ORDER BY rr.revision_no DESC
            """
        ),
        {"case_id": case_id},
    ).mappings().all()

    out: list[dict[str, Any]] = []
    for r in rows:
        rev_id = int(r["revision_id"])
        derived = derive_review_summary(reviews_by_rev.get(rev_id, []), case_tracks)
        out.append(
            {
                "revision_id": rev_id,
                "case_id": int(r["case_id"]),
                "revision_no": int(r["revision_no"]),
                "turn_id": int(r["turn_id"]),
                "fact_version": int(r["fact_version"]),
                "template_version": str(r["template_version"]),
                "review_status": str(r["review_status"]),
                "derived_review_status": derived["derived_review_status"],
                "reviewed_tracks_real": derived["reviewed_tracks_real"],
                "reviewed_tracks_test": derived["reviewed_tracks_test"],
                "field_reviews": derived["field_reviews"],
                "status": str(r["status"]),
                "pdf_sha256": r["pdf_sha256"],
                "job_id": int(r["job_id"]) if r["job_id"] is not None else None,
                "job_status": str(r["job_status"]),
                "attempt_count": int(r["attempt_count"]),
                "error_message": r["error_message"],
                "created_at": r["created_at"].isoformat(),
                "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
            }
        )
    return out


def reset_or_create_pending_job(
    conn: Connection,
    *,
    revision_id: int,
    stale_after_seconds: int | None = None,
) -> dict[str, Any]:
    """Reset a failed or stale rendering job to pending without overwriting ready PDFs."""
    stale_secs = (
        int(stale_after_seconds)
        if stale_after_seconds is not None
        else get_settings().report_job_stale_seconds
    )
    rev_row = conn.execute(
        text(
            """
            SELECT pdf_sha256
            FROM report_revision
            WHERE revision_id = :revision_id
            LIMIT 1
            """
        ),
        {"revision_id": revision_id},
    ).mappings().first()
    rev_has_pdf = bool(rev_row is not None and rev_row.get("pdf_sha256"))

    job = get_latest_job_for_revision(conn, revision_id=revision_id, for_update=True)
    if job is None:
        if rev_has_pdf:
            raise ValueError("已存在完成态 PDF 修订，禁止重建未完成渲染作业")
        created = conn.execute(
            text(
                """
                INSERT INTO report_render_job (revision_id, status, attempt_count)
                VALUES (:revision_id, 'pending', 0)
                RETURNING job_id, revision_id, status, attempt_count, error_message, created_at, updated_at
                """
            ),
            {"revision_id": revision_id},
        ).mappings().one()
        return dict(created)

    if job["status"] == "ready" or rev_has_pdf:
        return job

    if job["status"] in {"failed", "pending"}:
        updated = conn.execute(
            text(
                """
                UPDATE report_render_job
                SET status = 'pending',
                    error_message = NULL,
                    updated_at = now()
                WHERE job_id = :job_id
                RETURNING job_id, revision_id, status, attempt_count, error_message, created_at, updated_at
                """
            ),
            {"job_id": int(job["job_id"])},
        ).mappings().one()
        return dict(updated)

    if job["status"] == "rendering":
        recovered = conn.execute(
            text(
                """
                UPDATE report_render_job j
                SET status = 'pending',
                    error_message = NULL,
                    updated_at = now()
                FROM report_revision rr
                WHERE j.job_id = :job_id
                  AND rr.revision_id = j.revision_id
                  AND j.status = 'rendering'
                  AND rr.pdf_sha256 IS NULL
                  AND j.updated_at < now() - make_interval(secs => :stale_seconds)
                RETURNING j.job_id, j.revision_id, j.status, j.attempt_count, j.error_message, j.created_at, j.updated_at
                """
            ),
            {"job_id": int(job["job_id"]), "stale_seconds": stale_secs},
        ).mappings().first()
        if recovered is not None:
            return dict(recovered)

    return job


def get_forbidden_identifiers_for_case(
    conn: Connection,
    *,
    case_id: int,
    building_id: int | None,
    org_code: str,
) -> list[str]:
    """Collect forbidden raw identifiers (A/B/AM/AT/BG, raw_id, org_code) to assert absence."""
    forbidden: list[str] = []
    if org_code and len(org_code.strip()) >= 3:
        forbidden.append(org_code.strip())
    if building_id is None:
        return forbidden

    b_row = conn.execute(
        text(
            """
            SELECT zhuang_id, unique_code, org_code
            FROM buildings
            WHERE building_id = :building_id
            """
        ),
        {"building_id": building_id},
    ).mappings().first()
    if b_row:
        for k in ("zhuang_id", "unique_code", "org_code"):
            val = b_row.get(k)
            if val and str(val).strip():
                forbidden.append(str(val).strip())

    raw_rows = conn.execute(
        text(
            """
            SELECT i.raw_id, i.org_code, r.payload
            FROM inspections i
            LEFT JOIN raw_rows r ON r.raw_id = i.raw_id
            WHERE i.building_id = :building_id
            """
        ),
        {"building_id": building_id},
    ).mappings().all()
    for rr in raw_rows:
        if rr.get("raw_id"):
            forbidden.append(str(rr["raw_id"]).strip())
        if rr.get("org_code"):
            forbidden.append(str(rr["org_code"]).strip())
        for item in rr.get("payload") or []:
            col = str(item.get("col_letter", "")).upper().strip()
            if col in {"A", "B", "AM", "AT", "BG"}:
                val = item.get("value")
                if val is not None and str(val).strip():
                    forbidden.append(str(val).strip())

    # Deduplicate preserving longest first
    return sorted({x for x in forbidden if x}, key=len, reverse=True)

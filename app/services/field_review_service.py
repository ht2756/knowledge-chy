"""Service layer for authorized, non-mutating field review opinions."""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy import Connection

from app.config import get_settings
from app.repo.auth_repo import get_active_reviewer_for_org
from app.repo.case_repo import get_case_for_org, update_case_status
from app.repo.report_repo import (
    derive_review_summary,
    get_latest_frozen_revision_id_for_case,
    get_revision_for_org,
    insert_field_review,
    list_field_reviews_for_revision,
)
from app.schemas.reports import FieldReviewRequest, FieldReviewResponse
from app.services.auth import SessionUser


def submit_field_review(
    conn: Connection,
    *,
    revision_id: int,
    payload: FieldReviewRequest,
    current_user: SessionUser,
) -> FieldReviewResponse:
    """Append a field review record and conditionally advance exported -> field_reviewed.

    Authorization and gate order:
    1. Authenticated user (401 via dependency)
    2. Object ownership & org isolation (404 if missing or cross-org)
    3. Write switch & live reviewer role check (403 if disabled or non-reviewer)
    4. Revision/track/reason validation (409/422)
    5. Append-only insert into ``field_review`` with server-derived ``review_kind``
    6. Advance ``exported -> field_reviewed`` ONLY when ``review_kind == 'real'`` and
       all tracks of the current latest exported revision have valid ``real`` reviews.
    """
    rev = get_revision_for_org(
        conn,
        revision_id=revision_id,
        org_code=current_user.org_code,
    )
    if rev is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="未找到该报告修订或当前机构无权访问",
        )

    case_id = int(rev["case_id"])
    case_row = get_case_for_org(
        conn,
        case_id=case_id,
        org_code=current_user.org_code,
        for_update=True,
    )
    if case_row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="未找到该评估事项或当前机构无权访问",
        )

    settings = get_settings()
    if not settings.field_review_write_enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="现场复核写入开关当前未开启（默认关闭）",
        )

    reviewer_row = (
        get_active_reviewer_for_org(
            conn,
            user_id=current_user.user_id,
            org_code=current_user.org_code,
        )
        if current_user.role == "reviewer"
        else None
    )
    if reviewer_row is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="当前账号不具备现场复核权限（仅本机构有效 reviewer 可写入）",
        )

    if str(rev["status"]) != "frozen":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="已作废的报告修订不可写入现场复核意见",
        )

    case_tracks = [str(t) for t in (case_row.get("tracks") or []) if str(t).strip()]
    track = payload.track.strip()
    if track not in case_tracks:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"轨道 '{track}' 不属于当前评估事项（允许轨道：{case_tracks}）",
        )

    reason_clean = payload.reason.strip() if payload.reason is not None else ""
    if payload.verdict == "modify" and not reason_clean:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="选择 modify（修改结论）时必须填写非空复核理由",
        )

    final_grade_clean = (
        payload.final_grade.strip()
        if payload.final_grade is not None and payload.final_grade.strip()
        else None
    )
    review_kind = settings.field_review_kind

    inserted = insert_field_review(
        conn,
        revision_id=revision_id,
        case_id=case_id,
        track=track,
        verdict=payload.verdict,
        final_grade=final_grade_clean,
        reason=reason_clean or None,
        review_kind=review_kind,
        reviewer_user_id=int(reviewer_row["user_id"]),
        reviewer=str(reviewer_row["username"]),
        org_code=current_user.org_code,
    )

    reviews = list_field_reviews_for_revision(conn, revision_id=revision_id)
    derived = derive_review_summary(reviews, case_tracks)

    case_status = str(case_row["status"])
    latest_rev_id = get_latest_frozen_revision_id_for_case(conn, case_id=case_id)
    if (
        review_kind == "real"
        and case_status == "exported"
        and latest_rev_id == revision_id
        and rev.get("pdf_sha256") is not None
        and int(rev["fact_version"]) == int(case_row["fact_version"])
        and not derived["pending_tracks_real"]
    ):
        update_case_status(
            conn,
            case_id=case_id,
            from_status="exported",
            to_status="field_reviewed",
            actor=str(reviewer_row["username"]),
            detail={
                "revision_id": revision_id,
                "revision_no": int(rev["revision_no"]),
                "fact_version": int(rev["fact_version"]),
                "review_kind": "real",
                "reviewed_tracks": derived["reviewed_tracks_real"],
            },
        )
        case_status = "field_reviewed"

    return FieldReviewResponse(
        review=inserted,
        case_status=case_status,
        review_status=str(rev["review_status"]),
        derived_review_status=str(derived["derived_review_status"]),
        reviewed_tracks_real=list(derived["reviewed_tracks_real"]),
        pending_tracks_real=list(derived["pending_tracks_real"]),
        field_reviews=list(derived["field_reviews"]),
    )

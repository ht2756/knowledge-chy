"""Report revision freeze, status polling, retry, DOCX/PDF download, and field-review APIs."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal, Sequence

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse

from app.api.deps import get_current_user
from app.db import db_begin, db_connect
from app.repo.case_repo import get_case_for_org, get_turn_snapshot_for_case, update_case_status
from app.repo.report_repo import (
    derive_review_summary,
    get_latest_job_for_revision,
    get_next_revision_no,
    get_revision_by_idempotency_key,
    get_revision_for_org,
    insert_report_revision_and_job,
    list_field_reviews_for_revision,
    reset_or_create_pending_job,
)
from app.schemas.reports import (
    ClaimInput,
    CreateReportRevisionRequest,
    CreateReportRevisionResponse,
    FieldReviewRequest,
    FieldReviewResponse,
    ReportRevisionDetailResponse,
)
from app.services.auth import SessionUser
from app.services.field_review_service import submit_field_review
from app.services.report_freeze import (
    build_frozen_report_json,
    determine_case_template_version,
    resolve_report_file,
)
from core.report import ExportBlockedError

router = APIRouter(tags=["reports"])


def _freeze_request_sha256(
    turn_id: int,
    expected_fact_version: int,
    claims: Sequence[ClaimInput] | None = None,
) -> str:
    payload: dict[str, Any] = {
        "turn_id": turn_id,
        "expected_fact_version": expected_fact_version,
    }
    if claims is not None:
        payload["claims"] = [c.model_dump() for c in claims]
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@router.post(
    "/cases/{case_id}/report-revisions",
    response_model=CreateReportRevisionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_report_revision(
    case_id: int,
    payload: CreateReportRevisionRequest,
    current_user: SessionUser = Depends(get_current_user),
) -> CreateReportRevisionResponse:
    """Idempotently freeze report_json from a turn snapshot, hard-validate Claims, and enqueue render."""
    req_hash = _freeze_request_sha256(
        payload.turn_id,
        payload.expected_fact_version,
        payload.claims,
    )

    with db_begin() as conn:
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

        existing = get_revision_by_idempotency_key(
            conn,
            case_id=case_id,
            idempotency_key=payload.idempotency_key,
        )
        if existing is not None:
            if str(existing["request_sha256"]) != req_hash:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="idempotency_key 重复但冻结参数不一致",
                )
            job = get_latest_job_for_revision(conn, revision_id=int(existing["revision_id"]))
            reviews = list_field_reviews_for_revision(conn, revision_id=int(existing["revision_id"]))
            derived = derive_review_summary(reviews, list(case_row.get("tracks") or ["repair_fund"]))
            return CreateReportRevisionResponse(
                revision_id=int(existing["revision_id"]),
                revision_no=int(existing["revision_no"]),
                job_id=int(job["job_id"]) if job else 0,
                status=str(job["status"]) if job else "pending",
                template_version=str(existing["template_version"]),
                review_status=str(existing["review_status"]),
                derived_review_status=str(derived["derived_review_status"]),
                report_json=dict(existing["report_json"] or {}),
            )

        current_fv = int(case_row["fact_version"])
        if payload.expected_fact_version != current_fv:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"事实版本已更新（当前版本 {current_fv}），请刷新后再冻结报告",
            )

        snap = get_turn_snapshot_for_case(conn, turn_id=payload.turn_id, case_id=case_id)
        if snap is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="未找到指定的对话快照（turn_id）",
            )
        if case_row["publish_id"] is None or snap["publish_id"] != case_row["publish_id"]:
            raise HTTPException(status_code=409, detail="对话快照与事项绑定的治理发布版本不一致")
        if int(snap["fact_version"]) != current_fv:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="所选对话快照对应的事实版本已过期，请基于最新轮次冻结报告",
            )

        revision_no = get_next_revision_no(conn, case_id=case_id)
        explicit_claims = (
            [c.model_dump() for c in payload.claims]
            if payload.claims is not None
            else None
        )
        try:
            report_json = build_frozen_report_json(
                conn,
                case_row=case_row,
                turn_snapshot=snap,
                revision_no=revision_no,
                explicit_claims=explicit_claims,
            )
        except ExportBlockedError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=exc.to_dict(),
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc

        template_version = str(
            report_json.get("template_version") or determine_case_template_version(case_row)
        )
        rel_docx = f"case_{case_id}/rev_{revision_no}.docx"
        rel_pdf = f"case_{case_id}/rev_{revision_no}.pdf"
        rev, job = insert_report_revision_and_job(
            conn,
            case_id=case_id,
            revision_no=revision_no,
            turn_id=payload.turn_id,
            publish_id=case_row["publish_id"],
            fact_version=current_fv,
            template_version=template_version,
            idempotency_key=payload.idempotency_key,
            request_sha256=req_hash,
            report_json=report_json,
            docx_path=rel_docx,
            pdf_path=rel_pdf,
            created_by=current_user.username,
        )
        update_case_status(
            conn,
            case_id=case_id,
            from_status=str(case_row["status"]),
            to_status="report_ready",
            actor=current_user.username,
            detail={
                "revision_id": int(rev["revision_id"]),
                "revision_no": revision_no,
                "template_version": template_version,
            },
        )

    return CreateReportRevisionResponse(
        revision_id=int(rev["revision_id"]),
        revision_no=int(rev["revision_no"]),
        job_id=int(job["job_id"]),
        status=str(job["status"]),
        template_version=str(rev["template_version"]),
        review_status=str(rev["review_status"]),
        derived_review_status="unreviewed",
        report_json=dict(rev["report_json"] or {}),
    )


@router.get("/report-revisions/{revision_id}", response_model=ReportRevisionDetailResponse)
def get_report_revision(
    revision_id: int,
    current_user: SessionUser = Depends(get_current_user),
) -> ReportRevisionDetailResponse:
    """Fetch frozen revision metadata, derived review status, report_json, and render job status."""
    with db_connect() as conn:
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
        case_row = get_case_for_org(
            conn,
            case_id=int(rev["case_id"]),
            org_code=current_user.org_code,
        )
        job = get_latest_job_for_revision(conn, revision_id=revision_id)
        reviews = list_field_reviews_for_revision(conn, revision_id=revision_id)

    case_tracks = list((case_row or {}).get("tracks") or ["repair_fund"])
    derived = derive_review_summary(reviews, case_tracks)

    return ReportRevisionDetailResponse(
        revision_id=int(rev["revision_id"]),
        case_id=int(rev["case_id"]),
        revision_no=int(rev["revision_no"]),
        turn_id=int(rev["turn_id"]),
        fact_version=int(rev["fact_version"]),
        template_version=str(rev["template_version"]),
        review_status=str(rev["review_status"]),
        derived_review_status=str(derived["derived_review_status"]),
        reviewed_tracks_real=list(derived["reviewed_tracks_real"]),
        reviewed_tracks_test=list(derived["reviewed_tracks_test"]),
        field_reviews=list(derived["field_reviews"]),
        status=str(rev["status"]),
        pdf_sha256=rev["pdf_sha256"],
        job_id=int(job["job_id"]) if job else None,
        job_status=str(job["status"]) if job else "pending",
        attempt_count=int(job["attempt_count"]) if job else 0,
        error_message=job["error_message"] if job else None,
        created_at=rev["created_at"].isoformat(),
        updated_at=job["updated_at"].isoformat() if (job and job.get("updated_at")) else None,
        report_json=dict(rev["report_json"] or {}),
    )


@router.post(
    "/report-revisions/{revision_id}/retry",
    response_model=CreateReportRevisionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def retry_report_revision(
    revision_id: int,
    current_user: SessionUser = Depends(get_current_user),
) -> CreateReportRevisionResponse:
    """Re-enqueue rendering for a frozen revision without modifying report_json."""
    with db_begin() as conn:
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
        if rev["status"] != "frozen":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="已作废的修订不可重试渲染",
            )
        try:
            job = reset_or_create_pending_job(conn, revision_id=revision_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc),
            ) from exc
        case_row = get_case_for_org(
            conn,
            case_id=int(rev["case_id"]),
            org_code=current_user.org_code,
        )
        reviews = list_field_reviews_for_revision(conn, revision_id=revision_id)

    derived = derive_review_summary(reviews, list((case_row or {}).get("tracks") or ["repair_fund"]))
    return CreateReportRevisionResponse(
        revision_id=int(rev["revision_id"]),
        revision_no=int(rev["revision_no"]),
        job_id=int(job["job_id"]),
        status=str(job["status"]),
        template_version=str(rev["template_version"]),
        review_status=str(rev["review_status"]),
        derived_review_status=str(derived["derived_review_status"]),
        report_json=dict(rev["report_json"] or {}),
    )


@router.get("/report-revisions/{revision_id}/download")
def download_report_revision(
    revision_id: int,
    format: Literal["pdf", "docx"] = Query(default="pdf"),
    current_user: SessionUser = Depends(get_current_user),
) -> FileResponse:
    """Read-only download of frozen PDF/DOCX bytes ONLY when render job is ready and file exists."""
    with db_connect() as conn:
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
        job = get_latest_job_for_revision(conn, revision_id=revision_id)

    if job is None or job["status"] != "ready":
        cur_status = job["status"] if job else "pending"
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"报告尚未渲染就绪（当前状态：{cur_status}）",
        )

    rel_path = rev["pdf_path"] if format == "pdf" else rev["docx_path"]
    file_path = resolve_report_file(rel_path)
    if file_path is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="报告产物文件尚不可用或未落盘",
        )

    media_type = (
        "application/pdf"
        if format == "pdf"
        else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    filename = f"house_safety_case_{rev['case_id']}_rev_{rev['revision_no']}.{format}"
    return FileResponse(
        path=file_path,
        media_type=media_type,
        filename=filename,
        headers={"Cache-Control": "private, no-store"},
    )


@router.post(
    "/report-revisions/{revision_id}/field-review",
    response_model=FieldReviewResponse,
    status_code=status.HTTP_201_CREATED,
)
def post_field_review(
    revision_id: int,
    payload: FieldReviewRequest,
    current_user: SessionUser = Depends(get_current_user),
) -> FieldReviewResponse:
    """Append an authorized field review record without mutating frozen report_json or PDF."""
    with db_begin() as conn:
        return submit_field_review(
            conn,
            revision_id=revision_id,
            payload=payload,
            current_user=current_user,
        )

"""Authorized sanitized evidence detail and standard PDF streaming endpoints."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response

from app.api.deps import get_current_user
from app.db import db_connect
from app.repo.evidence_repo import resolve_evidence_detail, resolve_evidence_pdf_bytes
from app.schemas.evidence import EvidenceResponse
from app.services.auth import SessionUser

router = APIRouter(prefix="/evidence", tags=["evidence"])


@router.get("/{evidence_id}", response_model=EvidenceResponse)
def get_evidence(
    evidence_id: str,
    current_user: SessionUser = Depends(get_current_user),
    case_id: int | None = Query(default=None, ge=1),
) -> EvidenceResponse:
    """Return sanitized Excel cell, verified standard clause, case_fact, or neighbor_chunk JSON."""
    with db_connect() as conn:
        detail = resolve_evidence_detail(
            conn,
            evidence_id=evidence_id,
            org_code=current_user.org_code,
            case_id=case_id,
        )
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="未找到该证据条目或当前机构无权查看",
        )
    return detail  # type: ignore[return-value]


@router.get("/{evidence_id}/pdf")
def stream_evidence_pdf(
    evidence_id: str,
    current_user: SessionUser = Depends(get_current_user),
) -> Response:
    """Stream authorized standard PDF bytes inline with Cookie authentication."""
    with db_connect() as conn:
        resolved = resolve_evidence_pdf_bytes(
            conn,
            evidence_id=evidence_id,
            org_code=current_user.org_code,
        )
    if resolved is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="标准原件 PDF 不可用、未核验或当前机构无权访问",
        )
    content, filename = resolved
    encoded_name = quote(filename)
    return Response(
        content=content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{encoded_name}",
            "Cache-Control": "private, no-store",
        },
    )

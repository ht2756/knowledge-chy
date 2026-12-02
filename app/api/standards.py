"""Standard clause search API filtered by track, edition, and verification status."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.api.deps import get_current_user
from app.db import db_begin
from app.schemas.cases import StandardSearchResponse
from app.services.auth import SessionUser
from app.services.standards_search_service import (
    attach_search_evidence_tokens,
    search_standards_clauses,
)

router = APIRouter(prefix="/search", tags=["standards"])


@router.get("/standards", response_model=StandardSearchResponse)
def search_standards(
    q: str = Query(default="", description="按条号、标准名称、标准号或正文关键词检索"),
    track: str | None = Query(default=None, description="可选轨道过滤，如 repair_fund / safety"),
    edition_id: str | None = Query(default=None, description="可选标准版次过滤"),
    include_unverified: bool = Query(default=True, description="是否返回未核条文（标 citable=false）"),
    limit: int = Query(default=30, ge=1, le=100),
    current_user: SessionUser = Depends(get_current_user),
) -> StandardSearchResponse:
    """Search standard clauses by track, edition, and authorization with strict citation gating."""
    with db_begin() as conn:
        result = search_standards_clauses(
            conn,
            org_code=current_user.org_code,
            q=q,
            track=track,
            edition_id=edition_id,
            include_unverified=include_unverified,
            limit=limit,
        )
        attach_search_evidence_tokens(
            conn,
            search_result=result,
            org_code=current_user.org_code,
        )
    return StandardSearchResponse.model_validate(result)

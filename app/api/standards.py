"""Standard clause search API filtered by track, edition, and verification status."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.deps import get_current_user
from app.config import get_settings
from app.db import db_begin
from app.schemas.cases import StandardSearchResponse
from app.services.auth import SessionUser
from app.services.standards_search_service import (
    StandardsIndexUnavailable,
    attach_search_evidence_tokens,
    has_ready_standards_index,
    search_standards_clauses,
    search_standards_hybrid,
)
from core.retrieval.embedding_client import EmbeddingServiceUnavailable

router = APIRouter(prefix="/search", tags=["standards"])


@router.get("/standards", response_model=StandardSearchResponse)
def search_standards(
    q: str = Query(default="", description="按条号、标准名称、标准号或正文关键词检索"),
    track: str | None = Query(default=None, description="可选轨道过滤，如 repair_fund / safety"),
    edition_id: str | None = Query(default=None, description="可选标准版次过滤"),
    include_unverified: bool = Query(default=True, description="兼容参数：旧检索是否返回未核条文"),
    citable_only: bool = Query(default=False, description="True 时仅返回真实已核验条文（当前为空集）"),
    view: str | None = Query(
        default=None,
        pattern="^(clause|table)$",
        description="混合检索视图过滤：clause / table；旧检索仅支持 clause",
    ),
    top_k: int | None = Query(default=None, ge=1, le=100, description="混合检索截断 Top-K"),
    mode: str = Query(
        default="auto",
        pattern="^(auto|hybrid|clause)$",
        description="auto=有 ready 标准向量索引时混合检索，否则旧条文检索；hybrid 强制混合；clause 强制旧检索",
    ),
    index_version: str | None = Query(default=None, description="显式覆盖 wave03_index.index_version"),
    model: str | None = Query(default=None, description="显式覆盖 kb_embedding.model（64 位 model_sha256）"),
    limit: int = Query(default=30, ge=1, le=100),
    current_user: SessionUser = Depends(get_current_user),
) -> StandardSearchResponse:
    """Hybrid (vector + lexical) or legacy clause search with strict citation gating.

    ``EmbeddingServiceUnavailable`` and missing-ready-index failures are surfaced
    as 503; there is no silent keyword-only fallback for a failed hybrid query.
    """
    # Empty-query contract: a query-less request with no filter is invalid in
    # every mode. A query-less request WITH a track/edition filter is a
    # legitimate filter-only browse (legacy clause path) and must stay
    # supported, e.g. listing an edition's clauses and abolished notices.
    max_chars = get_settings().standards_query_max_chars
    if not q.strip():
        if not track and not edition_id:
            raise HTTPException(status_code=400, detail="检索词不能为空")
    elif len(q) > max_chars:
        raise HTTPException(
            status_code=400,
            detail=f"检索词长度不能超过 {max_chars} 个字符",
        )
    if not q.strip() and mode == "hybrid":
        raise HTTPException(status_code=400, detail="混合检索需要非空检索词")
    with db_begin() as conn:
        try:
            use_hybrid = mode == "hybrid" or (
                mode == "auto" and q.strip() and has_ready_standards_index(conn)
            )
            if use_hybrid:
                result = search_standards_hybrid(
                    conn,
                    org_code=current_user.org_code,
                    q=q,
                    track=track,
                    edition_id=edition_id,
                    view=view,
                    citable_only=citable_only or not include_unverified,
                    top_k=top_k or limit,
                    index_version=index_version,
                    model=model,
                )
            elif view == "table":
                # The legacy clause search has no table view; return an explicit
                # empty result instead of pretending a keyword fallback covered it.
                result = {
                    "items": [],
                    "total": 0,
                    "abolished_notices": [],
                    "search_mode": "clause",
                    "index_version": None,
                    "model": None,
                }
            else:
                result = search_standards_clauses(
                    conn,
                    org_code=current_user.org_code,
                    q=q,
                    track=track,
                    edition_id=edition_id,
                    include_unverified=not citable_only and include_unverified,
                    limit=top_k or limit,
                )
                result.update(search_mode="clause", index_version=None, model=None)
            attach_search_evidence_tokens(
                conn,
                search_result=result,
                org_code=current_user.org_code,
            )
        except EmbeddingServiceUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail="标准向量检索服务不可用，请稍后重试",
            ) from exc
        except StandardsIndexUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail=f"标准向量索引不可用：{exc}",
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return StandardSearchResponse.model_validate(result)

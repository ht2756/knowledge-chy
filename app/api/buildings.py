"""Buildings search and published timeline endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.deps import get_current_user
from app.db import db_begin, db_connect
from app.repo.building_repo import (
    get_building_timeline,
    resolve_active_publish_id,
    search_buildings,
)
from app.schemas.buildings import BuildingListResponse, TimelineResponse
from app.services.auth import SessionUser

router = APIRouter(prefix="/buildings", tags=["buildings"])


@router.get("", response_model=BuildingListResponse)
def list_buildings(
    q: str = Query(default="", description="按脱敏别名、结构、建造年代或年份区间搜索"),
    track: str | None = Query(default=None, description="可选轨道过滤"),
    limit: int = Query(default=50, ge=1, le=5000),
    current_user: SessionUser = Depends(get_current_user),
) -> BuildingListResponse:
    """List or search buildings visible to the authenticated user's org."""
    with db_connect() as conn:
        publish_id = resolve_active_publish_id(conn)
        items = search_buildings(
            conn,
            org_code=current_user.org_code,
            q=q,
            track=track,
            limit=limit,
        )
    return BuildingListResponse(items=items, total=len(items), publish_id=publish_id)


@router.get("/{building_id}/timeline", response_model=TimelineResponse)
def building_timeline(
    building_id: int,
    track: str | None = Query(default=None, description="可选轨道过滤，如 repair_fund"),
    current_user: SessionUser = Depends(get_current_user),
) -> TimelineResponse:
    """Return chronological known-date and separate unknown-date timeline events."""
    with db_begin() as conn:
        result = get_building_timeline(
            conn,
            building_id=building_id,
            org_code=current_user.org_code,
            track=track,
        )
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="未找到该楼幢或当前机构无权访问",
        )
    return TimelineResponse.model_validate(result)

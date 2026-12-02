"""Top-level /api/v1 router combining all Wave-02 S3 & Wave-04 S6/S7 endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api import auth, buildings, cases, evidence, reports, standards
from app.api.deps import build_capabilities_payload, get_current_user
from app.services.auth import SessionUser

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(auth.router)
api_router.include_router(buildings.router)
api_router.include_router(cases.router)
api_router.include_router(evidence.router)
api_router.include_router(reports.router)
api_router.include_router(standards.router)


@api_router.get("/capabilities", tags=["system"])
def api_capabilities(
    current_user: SessionUser = Depends(get_current_user),
) -> dict[str, object]:
    """Return runtime feature flags and current user role for UI/client alignment."""
    return build_capabilities_payload(current_user)


@api_router.get("/health", tags=["health"])
def api_health() -> dict[str, str]:
    """Liveness endpoint under /api/v1."""
    return {"status": "ok"}

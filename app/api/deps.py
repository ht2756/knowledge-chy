"""FastAPI authentication dependencies enforcing HttpOnly cookie session."""

from __future__ import annotations

from fastapi import Cookie, HTTPException, status

from app.config import get_settings
from app.db import db_connect
from app.repo.auth_repo import get_active_user_by_id
from app.services.auth import SessionUser, ensure_user_allowed_in_env, parse_session_cookie


def get_current_user(
    hskb_session: str | None = Cookie(default=None),
) -> SessionUser:
    """Require a valid signed session cookie; return 401 when missing or invalid."""
    settings = get_settings()
    parsed = parse_session_cookie(hskb_session, settings=settings)
    if parsed is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未登录或登录会话已失效，请先登录",
        )
    with db_connect() as conn:
        user_row = get_active_user_by_id(conn, parsed.user_id)
    if (
        user_row is None
        or str(user_row["org_code"]) != parsed.org_code
        or not ensure_user_allowed_in_env(
            str(user_row["username"]),
            str(user_row.get("password_hash") or ""),
            settings=settings,
        )
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="账号状态已变更，请重新登录",
        )
    return SessionUser(
        user_id=int(user_row["user_id"]),
        username=str(user_row["username"]),
        org_code=str(user_row["org_code"]),
        role=str(user_row["role"]),
    )


def build_capabilities_payload(current_user: SessionUser) -> dict[str, object]:
    """Return runtime capability flags and role info without leaking secrets."""
    settings = get_settings()
    available_tracks = (
        ["repair_fund", "safety"]
        if settings.wave04_prototype_enabled
        else ["repair_fund"]
    )
    return {
        "wave04_prototype_enabled": bool(settings.wave04_prototype_enabled),
        "field_review_write_enabled": bool(settings.field_review_write_enabled),
        "field_review_kind": str(settings.field_review_kind),
        "llm_outbound_enabled": bool(settings.llm_outbound_enabled),
        "available_tracks": available_tracks,
        "role": str(current_user.role),
    }

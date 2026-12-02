"""Authentication endpoints: login, logout, and current sanitized user."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from app.api.deps import get_current_user
from app.config import get_settings
from app.db import db_connect
from app.repo.auth_repo import get_active_user_by_username
from app.schemas.auth import LoginRequest, UserMeResponse
from app.services.auth import (
    SessionUser,
    clear_login_failures,
    ensure_user_allowed_in_env,
    is_login_rate_limited,
    record_login_failure,
    sign_session_cookie,
    verify_password,
)

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=UserMeResponse)
def login(payload: LoginRequest, request: Request, response: Response) -> UserMeResponse:
    """Authenticate user with PBKDF2-HMAC-SHA256, rate limiting, and HttpOnly cookie."""
    settings = get_settings()
    username = payload.username.strip()
    client_host = request.client.host if request.client else "unknown"
    rate_key = f"{client_host}:{username}"
    if is_login_rate_limited(rate_key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="登录失败次数过多，请稍后再试",
        )

    with db_connect() as conn:
        user_row = get_active_user_by_username(conn, username)
    if user_row is None or not ensure_user_allowed_in_env(
        username,
        str(user_row["password_hash"]),
        settings=settings,
    ) or not verify_password(
        payload.password,
        str(user_row["password_hash"]),
    ):
        record_login_failure(rate_key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
        )

    clear_login_failures(rate_key)
    session_user = SessionUser(
        user_id=int(user_row["user_id"]),
        username=str(user_row["username"]),
        org_code=str(user_row["org_code"]),
        role=str(user_row["role"]),
    )
    token = sign_session_cookie(session_user, settings=settings)
    response.set_cookie(
        key=settings.session_cookie_name,
        value=token,
        httponly=True,
        samesite="lax",
        secure=settings.session_cookie_secure,
        max_age=settings.session_max_age_seconds,
        path="/",
    )
    return UserMeResponse(
        user_id=session_user.user_id,
        username=session_user.username,
        role=session_user.role,
        org_scope_label="已授权试点机构（脱敏隔离）",
    )


@router.post("/logout")
def logout(response: Response) -> dict[str, bool]:
    """Clear HttpOnly session cookie."""
    settings = get_settings()
    response.delete_cookie(
        key=settings.session_cookie_name,
        path="/",
        httponly=True,
        samesite="lax",
    )
    return {"ok": True}


@router.get("/me", response_model=UserMeResponse)
def get_me(current_user: SessionUser = Depends(get_current_user)) -> UserMeResponse:
    """Return current authenticated user profile without leaking org_code."""
    return UserMeResponse(
        user_id=current_user.user_id,
        username=current_user.username,
        role=current_user.role,
        org_scope_label="已授权试点机构（脱敏隔离）",
    )

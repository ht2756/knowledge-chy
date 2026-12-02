"""Schemas for authentication endpoints."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class LoginRequest(BaseModel):
    """Login credentials; explicitly forbids org_code or role injection."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


class UserMeResponse(BaseModel):
    """Sanitized authenticated user profile without exposing raw org_code."""

    user_id: int
    username: str
    role: str
    org_scope_label: str

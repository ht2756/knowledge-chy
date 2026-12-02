"""Repository queries for user authentication."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Connection, text


def get_active_user_by_username(conn: Connection, username: str) -> dict[str, Any] | None:
    """Fetch an active user record by username."""
    row = conn.execute(
        text(
            """
            SELECT user_id, username, password_hash, org_code, role, active
            FROM users
            WHERE username = :username
              AND active = true
            LIMIT 1
            """
        ),
        {"username": username},
    ).mappings().first()
    return dict(row) if row is not None else None


def get_active_user_by_id(conn: Connection, user_id: int) -> dict[str, Any] | None:
    """Fetch an active user record by primary key."""
    row = conn.execute(
        text(
            """
            SELECT user_id, username, password_hash, org_code, role, active
            FROM users
            WHERE user_id = :user_id
              AND active = true
            LIMIT 1
            """
        ),
        {"user_id": user_id},
    ).mappings().first()
    return dict(row) if row is not None else None


def get_active_reviewer_for_org(
    conn: Connection,
    *,
    user_id: int,
    org_code: str,
) -> dict[str, Any] | None:
    """Fetch an active reviewer user strictly scoped to org_code."""
    row = conn.execute(
        text(
            """
            SELECT user_id, username, org_code, role, active
            FROM users
            WHERE user_id = :user_id
              AND org_code = :org_code
              AND role = 'reviewer'
              AND active = true
            LIMIT 1
            """
        ),
        {"user_id": user_id, "org_code": org_code},
    ).mappings().first()
    return dict(row) if row is not None else None

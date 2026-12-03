"""PBKDF2-HMAC-SHA256 verification and signed HttpOnly session cookies."""

from __future__ import annotations

import hashlib
import hmac
from collections import defaultdict, deque
from dataclasses import dataclass
import time
from threading import Lock

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.config import DEV_APP_ENVS, Settings, get_settings

SESSION_SALT = "hskb-s3-session-v1"
LOGIN_WINDOW_SECONDS = 60.0
LOGIN_MAX_FAILURES = 5
ALL_ORG_CODE = "*"
ALL_ORG_CODES = frozenset({"*", "ALL"})
_FAILED_LOGINS: dict[str, deque[float]] = defaultdict(deque)
_RATE_LOCK = Lock()


def is_all_org_access(org_code: str | None) -> bool:
    """Return True when the account has global access across all orgs/scopes."""
    return str(org_code or "").strip() in ALL_ORG_CODES


def is_deterministic_pilot_hash(username: str, stored_hash: str) -> bool:
    """Detect whether a stored PBKDF2 hash uses the Wave-02 dev-only deterministic salt."""
    parts = (stored_hash or "").split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    expected_salt = hashlib.sha256(f"wave02-s3-pilot:{username}".encode("utf-8")).hexdigest()[:32]
    return hmac.compare_digest(parts[2].lower(), expected_salt)


def is_login_rate_limited(key: str, *, now: float | None = None) -> bool:
    """Return True if key has exceeded max failed login attempts inside the sliding window."""
    ts = time.monotonic() if now is None else now
    cutoff = ts - LOGIN_WINDOW_SECONDS
    with _RATE_LOCK:
        bucket = _FAILED_LOGINS[key]
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        return len(bucket) >= LOGIN_MAX_FAILURES


def record_login_failure(key: str, *, now: float | None = None) -> None:
    ts = time.monotonic() if now is None else now
    cutoff = ts - LOGIN_WINDOW_SECONDS
    with _RATE_LOCK:
        bucket = _FAILED_LOGINS[key]
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        bucket.append(ts)


def clear_login_failures(key: str) -> None:
    with _RATE_LOCK:
        _FAILED_LOGINS.pop(key, None)


def reset_login_rate_limiter() -> None:
    with _RATE_LOCK:
        _FAILED_LOGINS.clear()


def ensure_user_allowed_in_env(username: str, stored_hash: str, settings: Settings | None = None) -> bool:
    """Reject dev-only deterministic pilot credentials when running outside dev/test."""
    cfg = settings or get_settings()
    if cfg.app_env not in DEV_APP_ENVS and is_deterministic_pilot_hash(username, stored_hash):
        return False
    return True


@dataclass(frozen=True)
class SessionUser:
    """Authenticated user context extracted strictly from signed cookie."""

    user_id: int
    username: str
    org_code: str
    role: str


def verify_password(plain_password: str, stored_hash: str) -> bool:
    """Verify password against ``pbkdf2_sha256$<iters>$<salt_hex>$<digest_hex>``."""
    if not plain_password or not stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        iterations = int(parts[1])
        salt_bytes = bytes.fromhex(parts[2])
        expected_hex = parts[3].lower()
    except ValueError:
        return False
    if iterations <= 0 or not salt_bytes or not expected_hex:
        return False
    derived_hex = hashlib.pbkdf2_hmac(
        "sha256",
        plain_password.encode("utf-8"),
        salt_bytes,
        iterations,
    ).hex()
    return hmac.compare_digest(derived_hex, expected_hex)


def _serializer(settings: Settings) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(settings.session_secret, salt=SESSION_SALT)


def sign_session_cookie(user: SessionUser, settings: Settings | None = None) -> str:
    """Create a signed session token for HttpOnly cookie storage."""
    cfg = settings or get_settings()
    payload = {
        "user_id": user.user_id,
        "username": user.username,
        "org_code": user.org_code,
        "role": user.role,
    }
    return _serializer(cfg).dumps(payload)


def parse_session_cookie(
    token: str | None,
    settings: Settings | None = None,
) -> SessionUser | None:
    """Validate and decode a signed session cookie, returning None if invalid."""
    if not token:
        return None
    cfg = settings or get_settings()
    try:
        data = _serializer(cfg).loads(token, max_age=cfg.session_max_age_seconds)
    except (BadSignature, SignatureExpired):
        return None
    if not isinstance(data, dict):
        return None
    try:
        user_id = int(data["user_id"])
        username = str(data["username"])
        org_code = str(data["org_code"])
        role = str(data["role"])
    except (KeyError, TypeError, ValueError):
        return None
    if not username or not org_code:
        return None
    return SessionUser(
        user_id=user_id,
        username=username,
        org_code=org_code,
        role=role,
    )

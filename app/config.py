"""Application configuration loaded from environment variables and `.env`."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[1]


def _resolve_repo_path(raw: str, default_rel: str) -> Path:
    val = (raw or default_rel).strip()
    p = Path(val)
    if not p.is_absolute():
        p = (REPO_ROOT / p).resolve()
    return p


def _parse_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


DEFAULT_DEV_SESSION_SECRET = "house-safety-kb-s3-dev-session-secret-key"
DEV_APP_ENVS = frozenset({"dev", "development", "test"})
VALID_FIELD_REVIEW_KINDS = frozenset({"test", "real"})


@dataclass(frozen=True)
class Settings:
    """Immutable runtime settings for the FastAPI backend."""

    repo_root: Path
    app_env: str
    database_url: str
    session_secret: str
    session_cookie_name: str
    session_max_age_seconds: int
    session_cookie_secure: bool
    report_output_dir: Path
    standards_pdf_dir: Path
    s0_fixture_path: Path
    template_version: str
    report_job_stale_seconds: int = 90
    s7_template_version: str = "s7_multitrack_v1"
    # Wave 04 feature flags (all write/prototype gates default to disabled)
    wave04_prototype_enabled: bool = False
    field_review_write_enabled: bool = False
    field_review_kind: str = "test"
    internal_unmasked_mode: bool = False
    llm_gateway_policy_version: str = "wave04-v1"
    llm_outbound_enabled: bool = False
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: str = ""
    llm_timeout_seconds: float = 60.0
    # PostgreSQL pool & SSE runtime parameters
    db_pool_size: int = 10
    db_max_overflow: int = 10
    db_pool_timeout: float = 10.0
    db_pool_recycle: int = 1800
    sse_heartbeat_seconds: float = 15.0
    sse_poll_interval_seconds: float = 1.0
    # Online embedding service (TEI /embed); see core/retrieval/embedding_client.py
    tei_base_url: str = "http://127.0.0.1:8081"
    embed_timeout_sec: float = 30.0
    embed_batch_size: int = 32
    embed_expected_dim: int = 1024
    # Standards hybrid retrieval routing (Plan 2 v2.2 R1) and input limits (R3)
    standards_exact_scan_max_rows: int = 5000
    standards_query_max_chars: int = 300
    standards_lexeme_limit: int = 64
    search_statement_timeout_ms: int = 5000


def _validate_runtime_security(
    app_env: str,
    session_secret: str,
    *,
    field_review_write_enabled: bool,
    field_review_kind: str,
) -> None:
    if field_review_kind not in VALID_FIELD_REVIEW_KINDS:
        raise ValueError(
            f"FIELD_REVIEW_KIND must be one of {sorted(VALID_FIELD_REVIEW_KINDS)}, got {field_review_kind!r}"
        )
    if app_env in DEV_APP_ENVS:
        return
    if not session_secret or session_secret == DEFAULT_DEV_SESSION_SECRET or len(session_secret) < 32:
        raise RuntimeError(
            "SESSION_SECRET must be explicitly configured (>=32 chars, non-default) when APP_ENV is not dev/test"
        )
    if field_review_write_enabled and field_review_kind == "test":
        raise RuntimeError(
            "FIELD_REVIEW_KIND='test' cannot have FIELD_REVIEW_WRITE_ENABLED=true when APP_ENV is not dev/test"
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load and cache runtime settings from `.env` and process environment."""
    env_file = REPO_ROOT / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=False)

    app_env = (os.environ.get("APP_ENV") or "dev").strip().lower()

    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        user = os.environ.get("POSTGRES_USER", "house_safety")
        password = os.environ.get("POSTGRES_PASSWORD", "house_safety_dev")
        host = os.environ.get("POSTGRES_HOST", "localhost")
        port = os.environ.get("POSTGRES_PORT", "5432")
        db = os.environ.get("POSTGRES_DB", "house_safety_kb")
        database_url = f"postgresql+psycopg://{user}:{password}@{host}:{port}/{db}"

    raw_secret = (os.environ.get("SESSION_SECRET") or "").strip()
    if app_env in DEV_APP_ENVS:
        session_secret = raw_secret or DEFAULT_DEV_SESSION_SECRET
    else:
        session_secret = raw_secret

    wave04_prototype_enabled = _parse_bool(os.environ.get("WAVE04_PROTOTYPE_ENABLED"), default=False)
    field_review_write_enabled = _parse_bool(
        os.environ.get("FIELD_REVIEW_WRITE_ENABLED"),
        default=False,
    )
    field_review_kind = (os.environ.get("FIELD_REVIEW_KIND") or "test").strip().lower()
    internal_unmasked_mode = _parse_bool(
        os.environ.get("INTERNAL_UNMASKED_MODE"),
        default=(app_env != "test"),
    )
    _validate_runtime_security(
        app_env,
        session_secret,
        field_review_write_enabled=field_review_write_enabled,
        field_review_kind=field_review_kind,
    )

    cookie_secure = _parse_bool(os.environ.get("SESSION_COOKIE_SECURE"), default=False)

    report_output_dir = _resolve_repo_path(
        os.environ.get("REPORT_OUTPUT_DIR", "./data/reports"),
        "./data/reports",
    )
    standards_pdf_dir = (REPO_ROOT / "data" / "standards" / "pdfs").resolve()
    s0_fixture_path = (
        REPO_ROOT / "tests" / "wave01" / "golden" / "s0_fixture.json"
    ).resolve()
    stale_seconds = max(1, int(os.environ.get("REPORT_JOB_STALE_SECONDS", "90")))

    llm_gateway_policy_version = (
        os.environ.get("LLM_GATEWAY_POLICY_VERSION") or "wave04-v1"
    ).strip()
    llm_outbound_enabled = _parse_bool(os.environ.get("LLM_OUTBOUND_ENABLED"), default=False)
    llm_base_url = (os.environ.get("LLM_BASE_URL") or "").strip()
    llm_model = (os.environ.get("LLM_MODEL") or "").strip()
    llm_api_key = (
        os.environ.get("LLM_API_KEY") or os.environ.get("DEEPSEEK_API_KEY") or ""
    ).strip()
    llm_timeout_seconds = max(1.0, float(os.environ.get("LLM_TIMEOUT_SECONDS", "60")))

    db_pool_size = max(1, int(os.environ.get("DB_POOL_SIZE", "10")))
    db_max_overflow = max(0, int(os.environ.get("DB_MAX_OVERFLOW", "10")))
    db_pool_timeout = max(0.5, float(os.environ.get("DB_POOL_TIMEOUT", "10")))
    db_pool_recycle = max(30, int(os.environ.get("DB_POOL_RECYCLE", "1800")))
    sse_heartbeat_seconds = max(0.2, float(os.environ.get("SSE_HEARTBEAT_SECONDS", "15")))
    sse_poll_interval_seconds = max(0.05, float(os.environ.get("SSE_POLL_INTERVAL_SECONDS", "1")))
    s7_template_version = (os.environ.get("S7_TEMPLATE_VERSION") or "s7_multitrack_v1").strip()

    tei_base_url = (os.environ.get("TEI_BASE_URL") or "http://127.0.0.1:8081").strip()
    embed_timeout_sec = max(0.1, float(os.environ.get("EMBED_TIMEOUT_SEC", "30.0")))
    embed_batch_size = max(1, int(os.environ.get("EMBED_BATCH_SIZE", "32")))
    embed_expected_dim = max(1, int(os.environ.get("EMBED_EXPECTED_DIM", "1024")))

    standards_exact_scan_max_rows = max(
        1, int(os.environ.get("STANDARDS_EXACT_SCAN_MAX_ROWS", "5000"))
    )
    standards_query_max_chars = max(
        1, int(os.environ.get("STANDARDS_QUERY_MAX_CHARS", "300"))
    )
    standards_lexeme_limit = max(
        1, int(os.environ.get("STANDARDS_LEXEME_LIMIT", "64"))
    )
    search_statement_timeout_ms = max(
        0, int(os.environ.get("SEARCH_STATEMENT_TIMEOUT_MS", "5000"))
    )

    return Settings(
        repo_root=REPO_ROOT,
        app_env=app_env,
        database_url=database_url,
        session_secret=session_secret,
        session_cookie_name="hskb_session",
        session_max_age_seconds=86400 * 7,
        session_cookie_secure=cookie_secure,
        report_output_dir=report_output_dir,
        standards_pdf_dir=standards_pdf_dir,
        s0_fixture_path=s0_fixture_path,
        template_version="s3_repair_fund_v1",
        report_job_stale_seconds=stale_seconds,
        s7_template_version=s7_template_version,
        wave04_prototype_enabled=wave04_prototype_enabled,
        field_review_write_enabled=field_review_write_enabled,
        field_review_kind=field_review_kind,
        internal_unmasked_mode=internal_unmasked_mode,
        llm_gateway_policy_version=llm_gateway_policy_version,
        llm_outbound_enabled=llm_outbound_enabled,
        llm_base_url=llm_base_url,
        llm_model=llm_model,
        llm_api_key=llm_api_key,
        llm_timeout_seconds=llm_timeout_seconds,
        db_pool_size=db_pool_size,
        db_max_overflow=db_max_overflow,
        db_pool_timeout=db_pool_timeout,
        db_pool_recycle=db_pool_recycle,
        sse_heartbeat_seconds=sse_heartbeat_seconds,
        sse_poll_interval_seconds=sse_poll_interval_seconds,
        tei_base_url=tei_base_url,
        embed_timeout_sec=embed_timeout_sec,
        embed_batch_size=embed_batch_size,
        embed_expected_dim=embed_expected_dim,
        standards_exact_scan_max_rows=standards_exact_scan_max_rows,
        standards_query_max_chars=standards_query_max_chars,
        standards_lexeme_limit=standards_lexeme_limit,
        search_statement_timeout_ms=search_statement_timeout_ms,
    )

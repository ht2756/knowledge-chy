"""Database engine and environment configuration helpers for ``pipeline.ingest``."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import Engine, create_engine

REPO_ROOT = Path(__file__).resolve().parents[2]


def get_database_url(database_url: str | None = None) -> str:
    """Resolve PostgreSQL SQLAlchemy URL from argument, env, or `.env`."""
    if database_url:
        return database_url
    env_file = REPO_ROOT / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=False)
    url = os.environ.get("DATABASE_URL")
    if not url:
        user = os.environ.get("POSTGRES_USER", "house_safety")
        password = os.environ.get("POSTGRES_PASSWORD", "house_safety_dev")
        host = os.environ.get("POSTGRES_HOST", "localhost")
        port = os.environ.get("POSTGRES_PORT", "5432")
        db = os.environ.get("POSTGRES_DB", "house_safety_kb")
        url = f"postgresql+psycopg://{user}:{password}@{host}:{port}/{db}"
    return url


@lru_cache(maxsize=4)
def get_engine(database_url: str | None = None) -> Engine:
    """Return a cached SQLAlchemy Engine configured for psycopg3."""
    url = get_database_url(database_url)
    return create_engine(url, pool_pre_ping=True, future=True)

"""PostgreSQL SQLAlchemy engine, bounded pool configuration, and async short-query helpers."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import lru_cache
from typing import TypeVar

from sqlalchemy import Connection, Engine, create_engine

from .config import get_settings

T = TypeVar("T")


@lru_cache(maxsize=4)
def _build_engine(
    url: str,
    pool_size: int,
    max_overflow: int,
    pool_timeout: float,
    pool_recycle: int,
) -> Engine:
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_timeout=pool_timeout,
        pool_recycle=pool_recycle,
        future=True,
    )


def get_engine(database_url: str | None = None) -> Engine:
    """Return a cached SQLAlchemy Engine configured for psycopg3 with bounded pool limits."""
    settings = get_settings()
    url = database_url or settings.database_url
    return _build_engine(
        url,
        settings.db_pool_size,
        settings.db_max_overflow,
        settings.db_pool_timeout,
        settings.db_pool_recycle,
    )


def clear_engine_cache() -> None:
    """Clear the cached SQLAlchemy engines (useful after env/settings reload in tests)."""
    _build_engine.cache_clear()


get_engine.cache_clear = clear_engine_cache  # type: ignore[attr-defined]


def get_pool_status(database_url: str | None = None) -> dict[str, int]:
    """Inspect current QueuePool metrics without checking out a connection."""
    pool = get_engine(database_url).pool
    return {
        "size": int(pool.size()) if hasattr(pool, "size") else 0,
        "checked_in": int(pool.checkedin()) if hasattr(pool, "checkedin") else 0,
        "checked_out": int(pool.checkedout()) if hasattr(pool, "checkedout") else 0,
        "overflow": int(pool.overflow()) if hasattr(pool, "overflow") else 0,
    }


@contextmanager
def db_connect(database_url: str | None = None) -> Iterator[Connection]:
    """Yield a read-only/autocommit-off SQLAlchemy connection."""
    with get_engine(database_url).connect() as conn:
        yield conn


@contextmanager
def db_begin(database_url: str | None = None) -> Iterator[Connection]:
    """Yield a transactional SQLAlchemy connection that commits on clean exit."""
    with get_engine(database_url).begin() as conn:
        yield conn


async def run_db_read(
    fn: Callable[[Connection], T],
    *,
    database_url: str | None = None,
) -> T:
    """Run a short read-only DB query off the asyncio event loop and release immediately."""

    def _exec() -> T:
        with db_connect(database_url=database_url) as conn:
            return fn(conn)

    return await asyncio.to_thread(_exec)


async def run_db_write(
    fn: Callable[[Connection], T],
    *,
    database_url: str | None = None,
) -> T:
    """Run a short transactional DB write off the asyncio event loop and commit/release immediately."""

    def _exec() -> T:
        with db_begin(database_url=database_url) as conn:
            return fn(conn)

    return await asyncio.to_thread(_exec)

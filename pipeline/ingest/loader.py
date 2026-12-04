"""Idempotent and resumable Excel loader into ``import_batch`` and ``raw_rows``."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, text

from .db import get_engine
from .excel import (
    ExcelPreflight,
    inspect_excel_preflight,
    iter_excel_payload_rows,
    make_raw_id,
)


@dataclass
class PreflightResult:
    """Result returned by ``preflight_excel`` (read-only)."""

    source_file: str
    source_sha256: str
    source_size: int
    sheet: str
    row_count: int
    col_count: int
    duplicate_headers: dict[str, list[dict[str, Any]]]
    missing_required_headers: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class LoadResult:
    """Result returned by ``load_excel``."""

    batch_id: int
    source_namespace: str
    source_file: str
    source_sha256: str
    sheet: str
    row_count: int
    inserted_rows: int
    status: str
    already_loaded: bool
    resumed: bool
    duplicate_headers: dict[str, list[dict[str, Any]]]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def preflight_excel(
    xlsx_path: str | Path,
    *,
    sheet_name: str | None = None,
) -> PreflightResult:
    """Run read-only preflight inspection on an Excel workbook."""
    pf: ExcelPreflight = inspect_excel_preflight(Path(xlsx_path), sheet_name=sheet_name)
    return PreflightResult(
        source_file=pf.source_file,
        source_sha256=pf.source_sha256,
        source_size=pf.source_size,
        sheet=pf.sheet,
        row_count=pf.row_count,
        col_count=pf.col_count,
        duplicate_headers=pf.duplicate_headers,
        missing_required_headers=pf.missing_required_headers,
    )


@contextmanager
def _active_connection(
    external_conn: Connection | None,
    db_engine: Engine | None,
    *,
    transactional: bool,
) -> Iterator[Connection]:
    """Yield the caller-supplied connection, or a locally managed one.

    When ``external_conn`` is given it is reused as-is: this function never
    calls ``begin()``, ``commit()``, ``rollback()`` or ``close()`` on it, so
    the caller owns the transaction and its rollback. Otherwise ``db_engine``
    is used to open (and close) a connection or transaction as before.
    """
    if external_conn is not None:
        yield external_conn
        return
    if db_engine is None:
        raise RuntimeError("db_engine is required when conn is not provided")
    if transactional:
        with db_engine.begin() as active_conn:
            yield active_conn
    else:
        with db_engine.connect() as active_conn:
            yield active_conn


def load_excel(
    xlsx_path: str | Path,
    *,
    source_namespace: str = "legacy",
    sheet_name: str | None = None,
    imported_by: str | None = None,
    engine: Engine | None = None,
    database_url: str | None = None,
    conn: Connection | None = None,
    chunk_size: int = 500,
) -> LoadResult:
    """Idempotently load Excel rows into ``import_batch`` and ``raw_rows``.

    - If ``(source_namespace, source_sha256)`` already exists in ``import_batch``
      with ``status in ('loaded', 'reconciled', 'governed')``, returns existing
      batch immediately with ``inserted_rows=0, already_loaded=True``.
    - If an interrupted batch exists in ``('loading', 'failed')``, resumes
      inserting missing ``raw_rows`` with ``ON CONFLICT DO NOTHING`` and marks
      the batch ``'loaded'``.
    - If ``conn`` is supplied, all reads and writes reuse that connection and
      ``load_excel`` never begins, commits, rolls back or closes it; the
      caller owns the surrounding transaction.
    """
    ns = source_namespace.strip()
    if not ns:
        raise ValueError("source_namespace must not be empty")

    path = Path(xlsx_path)
    pf = inspect_excel_preflight(path, sheet_name=sheet_name)
    if pf.missing_required_headers:
        raise ValueError(
            f"Missing required Excel headers in {path}: {pf.missing_required_headers}"
        )

    db_engine: Engine | None = None
    if conn is None:
        db_engine = engine or get_engine(database_url)
    actor = imported_by or os.environ.get("USER") or "cli"

    # Check if batch already exists for (source_namespace, source_sha256)
    with _active_connection(conn, db_engine, transactional=False) as active_conn:
        existing = active_conn.execute(
            text(
                """
                SELECT batch_id, status, row_count
                FROM import_batch
                WHERE source_namespace = :ns AND source_sha256 = :sha
                ORDER BY batch_id ASC
                LIMIT 1
                """
            ),
            {"ns": ns, "sha": pf.source_sha256},
        ).mappings().first()

    if existing and existing["status"] in ("loaded", "reconciled", "governed"):
        return LoadResult(
            batch_id=int(existing["batch_id"]),
            source_namespace=ns,
            source_file=pf.source_file,
            source_sha256=pf.source_sha256,
            sheet=pf.sheet,
            row_count=int(existing["row_count"] or pf.row_count),
            inserted_rows=0,
            status=str(existing["status"]),
            already_loaded=True,
            resumed=False,
            duplicate_headers=pf.duplicate_headers,
        )

    resumed = existing is not None
    inserted_total = 0

    with _active_connection(conn, db_engine, transactional=True) as active_conn:
        if existing is None:
            row = active_conn.execute(
                text(
                    """
                    INSERT INTO import_batch (
                        source_file, source_namespace, source_sha256,
                        source_size, row_count, status, imported_by
                    )
                    VALUES (
                        :source_file, :source_namespace, :source_sha256,
                        :source_size, :row_count, 'loading', :imported_by
                    )
                    RETURNING batch_id
                    """
                ),
                {
                    "source_file": pf.source_file,
                    "source_namespace": ns,
                    "source_sha256": pf.source_sha256,
                    "source_size": pf.source_size,
                    "row_count": pf.row_count,
                    "imported_by": actor,
                },
            ).first()
            batch_id = int(row[0])
        else:
            batch_id = int(existing["batch_id"])
            active_conn.execute(
                text(
                    """
                    UPDATE import_batch
                    SET status = 'loading', row_count = :row_count
                    WHERE batch_id = :batch_id
                    """
                ),
                {"batch_id": batch_id, "row_count": pf.row_count},
            )

        insert_stmt = text(
            """
            INSERT INTO raw_rows (raw_id, batch_id, sheet, row_no, payload)
            VALUES (:raw_id, :batch_id, :sheet, :row_no, CAST(:payload AS jsonb))
            ON CONFLICT (batch_id, sheet, row_no) DO NOTHING
            """
        )

        buf: list[dict[str, Any]] = []
        for row_no, payload in iter_excel_payload_rows(
            path, sheet_name=pf.sheet, headers=pf.headers
        ):
            raw_id = make_raw_id(ns, pf.source_sha256, pf.sheet, row_no)
            buf.append(
                {
                    "raw_id": raw_id,
                    "batch_id": batch_id,
                    "sheet": pf.sheet,
                    "row_no": row_no,
                    "payload": json.dumps(payload, ensure_ascii=False),
                }
            )
            if len(buf) >= chunk_size:
                res = active_conn.execute(insert_stmt, buf)
                inserted_total += int(res.rowcount or 0)
                buf.clear()

        if buf:
            res = active_conn.execute(insert_stmt, buf)
            inserted_total += int(res.rowcount or 0)
            buf.clear()

        actual_count = int(
            active_conn.execute(
                text("SELECT COUNT(*) FROM raw_rows WHERE batch_id = :batch_id"),
                {"batch_id": batch_id},
            ).scalar_one()
        )
        active_conn.execute(
            text(
                """
                UPDATE import_batch
                SET status = 'loaded', row_count = :row_count
                WHERE batch_id = :batch_id
                """
            ),
            {"batch_id": batch_id, "row_count": actual_count},
        )

    return LoadResult(
        batch_id=batch_id,
        source_namespace=ns,
        source_file=pf.source_file,
        source_sha256=pf.source_sha256,
        sheet=pf.sheet,
        row_count=actual_count,
        inserted_rows=inserted_total,
        status="loaded",
        already_loaded=False,
        resumed=resumed,
        duplicate_headers=pf.duplicate_headers,
    )

#!/usr/bin/env python3
"""One-off cleanup of duplicate ``building_attribute_history`` rows.

A re-ingest used to append identical history rows for the same source event.
The reconciler is now idempotent, but existing duplicates must be removed.

Safety defaults:
  * dry-run unless ``--apply`` is passed;
  * ``--apply`` refuses to run unless ``--database-url`` is given explicitly,
    so a bare invocation can never delete from the ``.env`` main database;
  * the backup JSON is written before any row is deleted;
  * all deletions for one run happen in a single transaction.

Examples::

    # read-only scan (uses DATABASE_URL from .env)
    .venv/bin/python scripts/cleanup_dup_building_attr_history.py

    # explicit target, still read-only
    .venv/bin/python scripts/cleanup_dup_building_attr_history.py \
        --database-url postgresql+psycopg://user:pass@host:5432/db

    # destructive, explicit target required
    .venv/bin/python scripts/cleanup_dup_building_attr_history.py \
        --database-url postgresql+psycopg://user:pass@host:5432/db --apply
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, create_engine, text
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPORT_DIR = ROOT / "data" / "reports"

# The seven columns that define an identical history event.
_GROUP_COLUMNS = (
    "building_id",
    "field",
    "change_type",
    "observed_at",
    "source_raw_id",
    "old_value",
    "value",
)

_RANKED_SQL = text(
    f"""
    WITH ranked AS (
        SELECT
            id, building_id, field, old_value, value, change_type,
            observed_at, source_raw_id, created_at,
            COUNT(*) OVER (PARTITION BY {", ".join(_GROUP_COLUMNS)}) AS row_count,
            ROW_NUMBER() OVER (
                PARTITION BY {", ".join(_GROUP_COLUMNS)} ORDER BY id ASC
            ) AS row_rank
        FROM building_attribute_history
    )
    SELECT id, building_id, field, old_value, value, change_type,
           observed_at, source_raw_id, created_at, row_count, row_rank
    FROM ranked
    WHERE row_count > 1
    ORDER BY building_id, field, id
    """
)


def _mask_url(database_url: str) -> str:
    try:
        return make_url(database_url).render_as_string(hide_password=True)
    except Exception:  # noqa: BLE001 - never leak credentials on a malformed URL
        return "<unparseable database url>"


def _resolve_database_url(explicit: str | None, *, apply: bool) -> str:
    if explicit:
        return explicit
    if apply:
        raise SystemExit(
            "Refusing to --apply without an explicit --database-url. "
            "Dry-run is the default; pass the exact target database to delete rows."
        )
    # Read-only path may use the repository default (DATABASE_URL / .env).
    from pipeline.ingest.db import get_database_url

    return get_database_url()


def _group_key(row: Any) -> tuple[Any, ...]:
    return tuple(row[column] for column in _GROUP_COLUMNS)


def _collect(conn: Connection) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return ``(groups, delete_rows)`` for all duplicate history events."""
    rows = conn.execute(_RANKED_SQL).mappings().all()
    groups: dict[tuple[Any, ...], dict[str, Any]] = {}
    delete_rows: list[dict[str, Any]] = []

    for row in rows:
        key = _group_key(row)
        group = groups.get(key)
        if group is None:
            group = {
                "building_id": row["building_id"],
                "field": row["field"],
                "change_type": row["change_type"],
                "observed_at": row["observed_at"],
                "source_raw_id": row["source_raw_id"],
                "old_value": row["old_value"],
                "value": row["value"],
                "count": int(row["row_count"]),
                "keep_id": int(row["id"]),
                "delete_ids": [],
            }
            groups[key] = group
        if int(row["row_rank"]) > 1:
            group["delete_ids"].append(int(row["id"]))
            delete_rows.append(
                {
                    "id": int(row["id"]),
                    "building_id": row["building_id"],
                    "field": row["field"],
                    "change_type": row["change_type"],
                    "observed_at": row["observed_at"],
                    "source_raw_id": row["source_raw_id"],
                    "old_value": row["old_value"],
                    "value": row["value"],
                    "created_at": row["created_at"],
                }
            )

    ordered_groups = sorted(
        groups.values(),
        key=lambda g: (g["building_id"], g["field"], g["keep_id"]),
    )
    return ordered_groups, delete_rows


def _build_report(
    *,
    mode: str,
    database_url: str,
    groups: list[dict[str, Any]],
    delete_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "database_url": _mask_url(database_url),
        "group_count": len(groups),
        "delete_row_count": len(delete_rows),
        "groups": groups,
        "delete_rows": delete_rows,
    }


def _write_report(report: dict[str, Any], output: Path | None) -> Path:
    if output is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        output = DEFAULT_REPORT_DIR / f"cleanup_dup_building_attr_history_{stamp}.json"
    output = output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    return output


def _print_groups(groups: list[dict[str, Any]], delete_rows: list[dict[str, Any]]) -> None:
    for group in groups:
        print(
            f"  building_id={group['building_id']} field={group['field']} "
            f"change_type={group['change_type']} observed_at={group['observed_at']} "
            f"source_raw_id={group['source_raw_id']} duplicates={group['count']} "
            f"keep_id={group['keep_id']} delete_ids={group['delete_ids']}"
        )
    print(f"Duplicate groups: {len(groups)}")
    print(f"Rows to delete:   {len(delete_rows)}")


def _delete_ids(conn: Connection, ids: list[int], chunk_size: int = 500) -> int:
    from sqlalchemy import bindparam

    statement = text(
        "DELETE FROM building_attribute_history WHERE id IN :ids"
    ).bindparams(bindparam("ids", expanding=True))
    deleted = 0
    for start in range(0, len(ids), chunk_size):
        result = conn.execute(statement, {"ids": ids[start : start + chunk_size]})
        deleted += max(0, result.rowcount or 0)
    return deleted


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Remove duplicate building_attribute_history rows (dry-run by default)."
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="SQLAlchemy PostgreSQL URL. Required for --apply; dry-run falls back to .env.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually delete duplicate rows in one transaction (default: dry-run).",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Backup/report JSON path (default: data/reports/cleanup_dup_building_attr_history_<ts>.json).",
    )
    args = parser.parse_args(argv)

    database_url = _resolve_database_url(args.database_url, apply=args.apply)
    output = Path(args.output) if args.output else None
    engine = create_engine(database_url, future=True, pool_pre_ping=True)

    try:
        if not args.apply:
            # Read-only transaction: the scan cannot modify the database.
            with engine.connect() as conn:
                conn.execute(text("SET TRANSACTION READ ONLY"))
                groups, delete_rows = _collect(conn)
                report = _build_report(
                    mode="dry-run",
                    database_url=database_url,
                    groups=groups,
                    delete_rows=delete_rows,
                )
                report_path = _write_report(report, output)
                conn.rollback()
            print(f"DRY-RUN (read-only) against {_mask_url(database_url)}")
            _print_groups(groups, delete_rows)
            print(f"Backup JSON: {report_path}")
            print("No rows were deleted. Re-run with --apply and an explicit --database-url.")
            return 0

        with engine.begin() as conn:
            groups, delete_rows = _collect(conn)
            report = _build_report(
                mode="apply",
                database_url=database_url,
                groups=groups,
                delete_rows=delete_rows,
            )
            # Persist the backup before deleting so the transaction can be audited.
            report_path = _write_report(report, output)
            before = conn.execute(
                text("SELECT COUNT(*) FROM building_attribute_history")
            ).scalar_one()
            deleted = _delete_ids(conn, [row["id"] for row in delete_rows])
            after = conn.execute(
                text("SELECT COUNT(*) FROM building_attribute_history")
            ).scalar_one()
            remaining_groups = conn.execute(
                text(
                    f"""
                    SELECT COUNT(*) FROM (
                        SELECT 1 FROM building_attribute_history
                        GROUP BY {", ".join(_GROUP_COLUMNS)}
                        HAVING COUNT(*) > 1
                    ) AS dup
                    """
                )
            ).scalar_one()

        print(f"APPLY against {_mask_url(database_url)}")
        _print_groups(groups, delete_rows)
        print(f"Backup JSON: {report_path}")
        print(
            f"Rows before: {before}  deleted: {deleted}  rows after: {after} "
            f"(remaining duplicate groups: {remaining_groups})"
        )
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Synchronise ``standards_inventory.json`` status values from the database.

Authority: ``standard_edition.status`` is the single source of truth (the DB is
also what ``kb_chunk.locator->>'edition_status'`` is written from). The phase-A
inventory is a registry snapshot; ``data/standards_work/inventory/_build_phaseA.py``
only marks ``current``/``superseded`` for the replacement chains it can prove, so
editions verified later in the DB stay ``unknown`` in the inventory until this
script is rerun.

Usage::

    python -m pipeline.standards.sync_inventory_status --check   # CI: exit 1 on drift
    python -m pipeline.standards.sync_inventory_status           # rewrite statuses

Only ``status`` (and sync metadata) is touched. ``edition_id`` is never
rewritten: ``kb_chunk.edition_id`` and ``track_standard_rule.edition_id`` carry
foreign keys to it. Normalisation is used for comparison keys only:

    re.sub(r"\\s+", "", edition_id).replace("T/CECS", "CECS")
"""

from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, text

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_INVENTORY = (
    REPO_ROOT / "data" / "standards_work" / "inventory" / "standards_inventory.json"
)

DB_TO_INVENTORY_STATUS = {"现行": "current", "废止": "superseded", "unknown": "unknown"}
INVENTORY_TO_DB_STATUS = {value: key for key, value in DB_TO_INVENTORY_STATUS.items()}


def normalize_edition_key(edition_id: Any) -> str:
    """Comparison key only; never write this back to the database."""
    return re.sub(r"\s+", "", str(edition_id or "")).replace("T/CECS", "CECS")


def _load_inventory(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    editions = payload.get("editions")
    if not isinstance(editions, list):
        raise ValueError(f"{path} has no 'editions' list")
    return payload


def _index_by_normalized_key(entries: list[dict[str, Any]]) -> tuple[dict[str, dict], list[dict]]:
    indexed: dict[str, dict] = {}
    duplicates: list[dict] = []
    for entry in entries:
        key = normalize_edition_key(entry.get("edition_id"))
        if key in indexed:
            duplicates.append(
                {
                    "normalized_key": key,
                    "kept": indexed[key].get("edition_id"),
                    "duplicate": entry.get("edition_id"),
                }
            )
            continue
        indexed[key] = entry
    return indexed, duplicates


def _fetch_statuses(conn: Connection) -> tuple[dict[str, str], dict[str, str]]:
    db_rows = conn.execute(
        text("SELECT edition_id, status FROM standard_edition")
    ).all()
    locator_rows = conn.execute(
        text(
            """SELECT DISTINCT
                      c.locator->>'edition_id' AS edition_id,
                      c.locator->>'edition_status' AS edition_status
               FROM kb_chunk c
               WHERE c.corpus = 'standard'
                 AND c.active
                 AND c.locator->>'edition_id' IS NOT NULL"""
        )
    ).all()
    db_status = {normalize_edition_key(eid): str(status) for eid, status in db_rows}
    locator_status = {
        normalize_edition_key(eid): str(status)
        for eid, status in locator_rows
        if status
    }
    return db_status, locator_status


def compare(
    inventory: dict[str, Any],
    db_status: dict[str, str],
    locator_status: dict[str, str],
) -> dict[str, list[dict]]:
    editions = inventory["editions"]
    indexed, duplicates = _index_by_normalized_key(editions)
    status_diffs: list[dict] = []
    missing_in_db: list[dict] = []
    for key, entry in indexed.items():
        if key not in db_status:
            missing_in_db.append({"edition_id": entry.get("edition_id")})
            continue
        expected = DB_TO_INVENTORY_STATUS.get(db_status[key], "unknown")
        if str(entry.get("status") or "unknown") != expected:
            status_diffs.append(
                {
                    "edition_id": entry.get("edition_id"),
                    "inventory": entry.get("status"),
                    "db": db_status[key],
                    "expected": expected,
                }
            )
    missing_in_inventory = [
        {"normalized_key": key}
        for key in db_status
        if key not in indexed
    ]
    locator_diffs = [
        {"normalized_key": key, "db": db_status[key], "locator": status}
        for key, status in locator_status.items()
        if key in db_status and locator_status[key] != db_status[key]
    ]
    return {
        "duplicates": duplicates,
        "status_diffs": status_diffs,
        "missing_in_db": missing_in_db,
        "missing_in_inventory": missing_in_inventory,
        "locator_diffs": locator_diffs,
    }


def apply_statuses(inventory: dict[str, Any], db_status: dict[str, str]) -> int:
    indexed, _ = _index_by_normalized_key(inventory["editions"])
    updated = 0
    for key, entry in indexed.items():
        if key not in db_status:
            continue
        expected = DB_TO_INVENTORY_STATUS.get(db_status[key], "unknown")
        if str(entry.get("status") or "unknown") != expected:
            entry["status"] = expected
            updated += 1
    meta = inventory.setdefault("meta", {})
    meta["status_source"] = "standard_edition.status"
    meta["status_synced_at"] = datetime.now(timezone.utc).astimezone().isoformat(
        timespec="seconds"
    )
    meta["status_sync_tool"] = "pipeline/standards/sync_inventory_status.py"
    return updated


def write_inventory(path: Path, inventory: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(inventory, handle, ensure_ascii=False, indent=1)
            handle.write("\n")
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _print_report(report: dict[str, list[dict]]) -> None:
    labels = [
        ("duplicates", "归一化后重复键"),
        ("status_diffs", "状态不一致"),
        ("missing_in_db", "inventory 有而 DB 无"),
        ("missing_in_inventory", "DB 有而 inventory 无"),
        ("locator_diffs", "DB 与 locator 不一致"),
    ]
    for key, label in labels:
        items = report[key]
        print(f"{label}: {len(items)}")
        for item in items:
            print("  ", json.dumps(item, ensure_ascii=False))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--inventory",
        type=Path,
        default=DEFAULT_INVENTORY,
        help=f"inventory JSON path (default: {DEFAULT_INVENTORY})",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="compare only; exit 1 when inventory/DB/locator disagree",
    )
    args = parser.parse_args(argv)

    from app.db import get_engine

    inventory = _load_inventory(args.inventory)
    with get_engine().connect() as conn:
        db_status, locator_status = _fetch_statuses(conn)

    report = compare(inventory, db_status, locator_status)
    _print_report(report)
    has_drift = any(report[key] for key in report)

    if args.check:
        return 1 if has_drift else 0

    updated = apply_statuses(inventory, db_status)
    write_inventory(args.inventory, inventory)
    print(f"已回写状态 {updated} 条 -> {args.inventory}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

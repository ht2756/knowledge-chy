"""P1-4: inventory ↔ DB ↔ locator edition-status consistency.

``standard_edition.status`` is authoritative; the phase-A inventory is a
registry snapshot whose status is refreshed by
``pipeline/standards/sync_inventory_status.py``. These tests fail when the
three views drift, and pin the normalisation used for comparison only.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.db import get_engine
from pipeline.standards.sync_inventory_status import (
    DEFAULT_INVENTORY,
    _fetch_statuses,
    _load_inventory,
    compare,
    normalize_edition_key,
)


def test_normalize_edition_key_collapses_known_spellings():
    assert normalize_edition_key("DB11/ 509-2017") == normalize_edition_key("DB11/509-2017")
    assert normalize_edition_key("DB11/ 637-2015") == normalize_edition_key("DB11/637-2015")
    assert normalize_edition_key("T/CECS 252-2019") == normalize_edition_key("CECS 252-2019")
    assert normalize_edition_key("GB 50009-2012") == "GB50009-2012"


def test_inventory_declares_database_as_status_source():
    inventory = _load_inventory(DEFAULT_INVENTORY)
    assert inventory["meta"]["status_source"] == "standard_edition.status"


def test_inventory_normalized_keys_are_unique():
    inventory = _load_inventory(DEFAULT_INVENTORY)
    report = compare(inventory, {}, {})
    # compare() is fed empty DB maps here only to reuse the duplicate index;
    # every inventory entry is reported missing, never duplicated.
    assert report["duplicates"] == []


def test_inventory_db_and_locator_agree():
    engine = get_engine()
    try:
        with engine.connect() as conn:
            conn.scalar(text("SELECT 1"))
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"PostgreSQL is unavailable: {exc}")

    inventory = _load_inventory(DEFAULT_INVENTORY)
    with engine.connect() as conn:
        db_status, locator_status = _fetch_statuses(conn)
    report = compare(inventory, db_status, locator_status)
    assert report["status_diffs"] == []
    assert report["duplicates"] == []
    assert report["missing_in_db"] == []
    assert report["missing_in_inventory"] == []
    assert report["locator_diffs"] == []

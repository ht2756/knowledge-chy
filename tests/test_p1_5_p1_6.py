"""P1-5 / P1-6 regression: frozen reports exclude reference clauses; publish
lineage ignores snapshot-less standards-index publishes."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.services.report_freeze import _strip_preview_only_sections
from core.report.builder import (
    _sections_for_export,
    build_s3_report_json,
)
from core.tracks.seeds import STANDARD_EDITION_SEEDS, TRACK_STANDARD_RULE_SEEDS

REFERENCE_SECTION = {
    "items": [
        {
            "clause_no": "1.2",
            "edition_id": "DB11/T 849-2021",
            "citable": False,
            "reference_only": True,
        }
    ],
    "notice": "待核验参考，不可作正式引用",
}


def _sections() -> dict:
    return {
        "clause_references": {"items": []},
        "reference_clauses": REFERENCE_SECTION,
        "summary": {"text": "ok"},
    }


def _valid_repair_fund_edition() -> str:
    editions = {edition.edition_id: edition for edition in STANDARD_EDITION_SEEDS}
    for rule in TRACK_STANDARD_RULE_SEEDS:
        if rule.track != "repair_fund" or rule.valid_to is not None:
            continue
        if editions[rule.edition_id].status == "现行":
            return rule.edition_id
    raise AssertionError("no active repair_fund edition seed")


def test_builder_export_sections_drop_reference_clauses_without_mutating_input():
    sections = _sections()

    exported = _sections_for_export(sections)

    assert "reference_clauses" not in exported
    assert exported["clause_references"] == {"items": []}
    assert exported["summary"] == {"text": "ok"}
    # Input (used for the turn preview) is untouched.
    assert sections["reference_clauses"] == REFERENCE_SECTION


def test_freeze_strip_helper_drops_reference_clauses_without_mutating_input():
    sections = _sections()

    stripped = _strip_preview_only_sections(sections)

    assert "reference_clauses" not in stripped
    assert stripped["clause_references"] == {"items": []}
    assert sections["reference_clauses"] == REFERENCE_SECTION


def test_build_s3_report_json_never_contains_reference_clauses():
    payload = build_s3_report_json(
        case_id=1,
        revision_no=1,
        building_alias="测试楼",
        selected_editions=[_valid_repair_fund_edition()],
        facts_summary=[],
        report_sections=_sections(),
        claims=[],
    )

    assert "reference_clauses" not in payload["sections"]
    assert "reference_clauses" not in payload["claims"]
    assert payload["sections"]["clause_references"] == {"items": []}


def _engine():
    from app.db import get_engine

    engine = get_engine()
    try:
        with engine.connect() as conn:
            conn.scalar(text("SELECT 1"))
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"PostgreSQL is unavailable: {exc}")
    return engine


def test_timeline_publish_ignores_snapshot_less_publish():
    from pipeline.ingest.governor import LATEST_TIMELINE_PUBLISH_SQL as GOVERNOR_SQL
    from pipeline.ingest.timeline_query import LATEST_TIMELINE_PUBLISH_SQL

    engine = _engine()
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            newest = conn.scalar(
                text(
                    "SELECT max(publish_id) FROM governance_publish "
                    "WHERE status = 'published'"
                )
            )
            timeline = conn.scalar(text(LATEST_TIMELINE_PUBLISH_SQL))
            governor = conn.scalar(text(GOVERNOR_SQL))

            if newest is None:
                pytest.skip("no published governance_publish rows")
            if timeline == newest:
                pytest.skip("no snapshot-less published row in this database")

            assert timeline == governor
            assert timeline is not None
            rows = conn.scalar(
                text(
                    "SELECT count(*) FROM published_timeline_snapshot "
                    "WHERE publish_id = :pid"
                ),
                {"pid": timeline},
            )
            assert rows > 0
            snapshotless = conn.scalar(
                text(
                    "SELECT count(*) FROM published_timeline_snapshot "
                    "WHERE publish_id = :pid"
                ),
                {"pid": newest},
            )
            assert snapshotless == 0
        finally:
            trans.rollback()

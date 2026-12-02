"""Independent G0 / G1 / G2 end-to-end gate verification tests for Wave-01 S0-S2."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from sqlalchemy import text

from core.tracks import load_tier1_checklist
from pipeline.ingest.db import REPO_ROOT, get_engine
from pipeline.ingest.loader import load_excel
from pipeline.ingest.reconciler import reconcile_batch
from pipeline.ingest.timeline_query import query_timeline

GOLDEN_DIR = REPO_ROOT / "tests" / "wave01" / "golden"


def test_g0_secrets_hygiene_and_golden_signoff_approved() -> None:
    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    for required_key in (
        "LLM_BASE_URL=",
        "LLM_MODEL=",
        "DEEPSEEK_API_KEY=",
        "POSTGRES_DB=",
        "POSTGRES_USER=",
        "POSTGRES_PASSWORD=",
        "POSTGRES_PORT=",
        "DATABASE_URL=",
        "TEI_BASE_URL=",
    ):
        assert required_key in env_example, f"Missing {required_key} in .env.example"
    assert re.search(r"sk-[A-Za-z0-9_-]{16,}", env_example) is None

    llm_doc = (REPO_ROOT / "docs" / "archive" / "2026-11-30-llm-endpoint-deepseek-flash.md").read_text(
        encoding="utf-8"
    )
    assert re.search(r"sk-[A-Za-z0-9_-]{16,}", llm_doc) is None

    fixture = json.loads((GOLDEN_DIR / "s0_fixture.json").read_text(encoding="utf-8"))
    assert fixture["fixture_id"] == "S0-外墙-001"
    assert fixture["building_alias"] == "A 楼"
    assert fixture["sign_off_status"] == "approved"
    assert fixture["sign_off_date"] == "2026-11-30"
    assert fixture["signed_off_by"] == "project_owner"
    assert fixture["key_rotation_decision"] == "no_rotation_continue_local_env"


def test_g1_pg16_extensions_reconcile_and_idempotency_on_data_small() -> None:
    eng = get_engine()
    with eng.connect() as conn:
        exts = {
            r[0]
            for r in conn.execute(
                text("SELECT extname FROM pg_extension WHERE extname IN ('vector', 'pg_trgm', 'pg_jieba')")
            ).all()
        }
        assert exts == {"vector", "pg_trgm", "pg_jieba"}

        tsv = conn.execute(text("SELECT to_tsvector('jiebacfg', '外墙饰面砖脱落')::text")).scalar_one()
        assert "外墙" in tsv and "脱落" in tsv

        batch = conn.execute(
            text(
                """
                SELECT batch_id, source_namespace, source_sha256, row_count, status, error_count
                FROM import_batch
                WHERE source_namespace = 'legacy'
                ORDER BY batch_id ASC
                LIMIT 1
                """
            )
        ).mappings().one()
        assert batch["row_count"] == 4000
        assert batch["status"] == "governed"
        assert batch["error_count"] == 0

        counts = dict(
            conn.execute(
                text(
                    """
                    SELECT reconcile_status, COUNT(*)
                    FROM raw_rows
                    WHERE batch_id = :bid
                    GROUP BY reconcile_status
                    """
                ),
                {"bid": batch["batch_id"]},
            ).all()
        )
        linked = counts.get("linked", 0)
        pending_review = counts.get("pending_review", 0)
        rejected = counts.get("rejected", 0)
        assert linked == 3922
        assert pending_review == 78
        assert linked + pending_review + rejected == 4000
        assert rejected == 0

        # 0002_wave01_review_fixes constraints must be active
        connames = {
            r[0]
            for r in conn.execute(
                text(
                    "SELECT conname FROM pg_constraint "
                    "WHERE conname IN ('uq_buildings_ns_zhuang_code', 'uq_inspection_source_insp_raw')"
                )
            ).all()
        }
        assert connames == {"uq_buildings_ns_zhuang_code", "uq_inspection_source_insp_raw"}

        # P1-1: exact_hit_attr_conflict rows stay pending_review (building_id IS NULL) & excluded from timeline
        exact_conf_stats = conn.execute(
            text(
                """
                SELECT
                    COUNT(*) AS total,
                    COUNT(*) FILTER (WHERE i.building_id IS NULL AND r.reconcile_status = 'pending_review') AS isolated,
                    COUNT(*) FILTER (WHERE t.inspection_id IS NOT NULL) AS in_timeline
                FROM raw_rows r
                JOIN inspections i ON i.raw_id = r.raw_id
                LEFT JOIN building_track_timeline t ON t.inspection_id = i.inspection_id
                WHERE r.batch_id = :bid AND r.reconcile_reason = 'exact_hit_attr_conflict'
                """
            ),
            {"bid": batch["batch_id"]},
        ).mappings().one()
        assert exact_conf_stats["total"] == 3
        assert exact_conf_stats["isolated"] == 3
        assert exact_conf_stats["in_timeline"] == 0

        # Duplicate BK (col 63) & BM (col 65) preserved separately in ordered payload
        sample_payload = conn.execute(
            text("SELECT payload FROM raw_rows WHERE batch_id = :bid AND row_no = 3"),
            {"bid": batch["batch_id"]},
        ).scalar_one()
        assert len(sample_payload) == 78
        assert sample_payload[62]["col_letter"] == "BK"
        assert sample_payload[62]["header"] == "房屋综合安全鉴定名称"
        assert sample_payload[64]["col_letter"] == "BM"
        assert sample_payload[64]["header"] == "房屋综合安全鉴定名称"
        assert sample_payload[62]["value"] != sample_payload[64]["value"]

        # Pending review rows (building_id IS NULL) never enter building_track_timeline
        leaked_pending = conn.execute(
            text(
                """
                SELECT COUNT(*)
                FROM building_track_timeline t
                JOIN inspections i ON i.inspection_id = t.inspection_id
                WHERE i.building_id IS NULL
                """
            )
        ).scalar_one()
        assert leaked_pending == 0

    # Idempotent reload + re-reconcile adds 0 rows, 0 buildings, 0 inspections
    xlsx_path = REPO_ROOT / "data" / "data_small.xlsx"
    reload_res = load_excel(xlsx_path, source_namespace="legacy", engine=eng)
    assert reload_res.already_loaded is True
    assert reload_res.inserted_rows == 0

    re_rec = reconcile_batch(reload_res.batch_id, engine=eng)
    assert re_rec.processed_rows == 0
    assert re_rec.buildings_created == 0
    assert re_rec.inspections_created == 0


def test_g2_mapping_rates_timeline_traceability_and_org_isolation() -> None:
    eng = get_engine()
    with eng.connect() as conn:
        # All seeded standard rules must remain 'pending' until human review
        non_pending_rules = conn.execute(
            text("SELECT COUNT(*) FROM track_standard_rule WHERE review_status <> 'pending'")
        ).scalar_one()
        assert non_pending_rules == 0

        # Published governance stats must show >= 95% independently for both tracks
        pub = conn.execute(
            text(
                """
                SELECT gp.mapping_version, gp.stats
                FROM governance_publish gp JOIN import_batch ib USING(batch_id)
                WHERE gp.status = 'published' AND ib.source_namespace = 'legacy'
                  AND ib.source_sha256 = :sha
                ORDER BY publish_id DESC
                LIMIT 1
                """
            ), {"sha": json.loads((GOLDEN_DIR / 's0_fixture.json').read_text())['source']['file_sha256']}
        ).mappings().one()
        assert pub["stats"]["timeline_rows_written"] == 2239
        tracks_stats = pub["stats"]["tracks"]
        for tr_name in ("repair_fund", "safety"):
            st = tracks_stats[tr_name]
            assert st["denominator"] == st["mapped"] + st["unmapped"] + st["conflict"]
            assert st["denominator"] > 0
            assert st["mapping_rate"] >= 0.95

        # Timeline invariants: defect_tags='{}', NULL detection_date preserved, no /T auto-added
        non_empty_tags = conn.execute(
            text("SELECT COUNT(*) FROM building_track_timeline WHERE cardinality(defect_tags) <> 0")
        ).scalar_one()
        assert non_empty_tags == 0

        null_dates_count = conn.execute(
            text("SELECT COUNT(*) FROM building_track_timeline WHERE detection_date IS NULL")
        ).scalar_one()
        assert null_dates_count > 0

        raw_no_t_count = conn.execute(
            text(
                """
                SELECT COUNT(*)
                FROM building_track_timeline
                WHERE array_to_string(editions_raw, ',') LIKE '%DB11/637%'
                """
            )
        ).scalar_one()
        assert raw_no_t_count > 0

        # Pick an unassigned timeline record to verify org isolation against real NULL org_code
        unassigned_row = conn.execute(
            text(
                """
                SELECT t.building_id, t.track
                FROM published_building_track_timeline t
                WHERE t.org_scope = 'unassigned'
                LIMIT 1
                """
            )
        ).mappings().one()

    # Tier-1 checklist items all keep verification_status='pending'
    checklist = load_tier1_checklist()
    assert all(item.verification_status == "pending" for item in checklist.items)

    # S0-外墙-001 end-to-end cell traceability & redaction
    fixture = json.loads((GOLDEN_DIR / "s0_fixture.json").read_text(encoding="utf-8"))
    vcells = fixture["verified_cells"]

    tl_s0 = query_timeline(
        track="repair_fund",
        case_fixture="S0-外墙-001",
        org_code="01029",
        engine=eng,
    )
    assert tl_s0.building_alias == "A 楼"
    assert tl_s0.total_events == 1
    ev = tl_s0.known_date_events[0]
    assert ev.sheet == "Sheet1"
    assert ev.row_no == 9
    assert ev.detection_date == "2023-11-16"
    assert ev.grade_code == "eligible"
    assert ev.defect_tags == []
    assert ev.edition_matches_matrix is None
    for coord in ("K9", "AD9", "H9", "AH9", "AO9", "W9", "AF9", "C9"):
        assert ev.cells[coord]["value"] == vcells[coord]["value"]
    for redacted_coord in ("A9", "B9", "AM9", "AT9", "BG9"):
        assert ev.cells[redacted_coord]["redacted"] is True
        assert "value" not in ev.cells[redacted_coord]

    # Cross-org isolation on S0-外墙-001
    tl_cross = query_timeline(
        track="repair_fund",
        case_fixture="S0-外墙-001",
        org_code="99999",
        engine=eng,
    )
    assert tl_cross.total_events == 0

    # Missing / NULL / unassigned org rejected unless audit_role=True
    for bad_org in (None, "", "NULL", "unassigned"):
        with pytest.raises(PermissionError):
            query_timeline(
                track="repair_fund",
                case_fixture="S0-外墙-001",
                org_code=bad_org,
                engine=eng,
            )

    # Unassigned record hidden from normal org_code, visible to audit_role
    tl_unassigned_hidden = query_timeline(
        track=str(unassigned_row["track"]),
        building_id=int(unassigned_row["building_id"]),
        org_code="01029",
        engine=eng,
    )
    assert all(
        e.org_scope == "assigned"
        for e in tl_unassigned_hidden.known_date_events + tl_unassigned_hidden.unknown_date_events
    )

    tl_unassigned_audit = query_timeline(
        track=str(unassigned_row["track"]),
        building_id=int(unassigned_row["building_id"]),
        audit_role=True,
        engine=eng,
    )
    assert any(
        e.org_scope == "unassigned"
        for e in tl_unassigned_audit.known_date_events + tl_unassigned_audit.unknown_date_events
    )

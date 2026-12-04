"""Isolated PG16 migration and constraint tests for 0012_case_5d_upgrade.

The test runs the migration against a throwaway Docker PostgreSQL container in
two search_path configurations (``public`` and ``wave01_isolated``) so that the
dynamic extension-schema and ``current_schema()`` lookups are exercised.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

ROOT = Path(__file__).resolve().parents[2]
PREV_REV = "0011_standards_retrieval_v2"
TARGET_REV = "0012_case_5d_upgrade"

INSPECTIONS_ADDED_COLUMNS = {
    "ingest_status",
    "usage_status",
    "return_date",
    "zhuang_id",
    "unique_code",
    "structure_type",
    "build_year",
    "build_year_era",
    "floors_count",
    "building_category",
    "building_area",
    "actual_use",
    "design_use",
    "history_status",
    "appraisal_slug",
    "effective_date",
    "detection_year",
    "basis_raw",
    "seismic_basis_raw",
    "standard_edition_ids",
    "edition_era",
    "has_mapped_conclusion",
    "damage_desc_clean",
    "damage_leakage_stripped",
    "damage_pointer_stripped",
    "defect_tags",
    "suggestion_text",
    "conclusion_explain",
    "check_rating_raw",
}

KB_CHUNK_ADDED_COLUMNS = {
    "org_scope",
    "effective_date",
    "detection_year",
    "appraisal_slug",
    "display_content",
}


def _docker(*args: str) -> str:
    return subprocess.check_output(["docker", *args], text=True).strip()


def _wait_pg_ready(cid: str) -> None:
    for _ in range(100):
        if (
            subprocess.run(
                ["docker", "exec", cid, "pg_isready", "-h", "127.0.0.1"],
                capture_output=True,
            ).returncode
            == 0
        ):
            return
        time.sleep(0.2)
    raise RuntimeError("Ephemeral PG16 container did not become ready in time")


def _run_alembic(
    url: str, action: str, revision: str, *, check: bool = True
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "alembic", action, revision],
        cwd=ROOT,
        env={**os.environ, "DATABASE_URL": url},
        capture_output=True,
        text=True,
        check=check,
    )


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _halfvec_1024_type(conn) -> str:
    schema = conn.scalar(
        text(
            """
            SELECT quote_ident(n.nspname)
            FROM pg_catalog.pg_extension e
            JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
            WHERE e.extname = 'vector'
            """
        )
    )
    assert schema
    return f"{schema}.halfvec(1024)"


def _column_names(conn, table_name: str) -> set[str]:
    return set(
        conn.execute(
            text(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = :table_name
                """
            ),
            {"table_name": table_name},
        ).scalars()
    )


def _relation_exists(conn, table_name: str) -> bool:
    return bool(
        conn.execute(
            text(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM information_schema.tables
                    WHERE table_schema = current_schema()
                      AND table_name = :table_name
                )
                """
            ),
            {"table_name": table_name},
        ).scalar_one()
    )


def _index_names(conn) -> dict[str, str]:
    return dict(
        conn.execute(
            text(
                """
                SELECT indexname, indexdef
                FROM pg_indexes
                WHERE schemaname = current_schema()
                """
            )
        ).all()
    )


def _constraint_names(conn, table_name: str) -> dict[str, str]:
    return dict(
        conn.execute(
            text(
                """
                SELECT c.conname, pg_get_constraintdef(c.oid)
                FROM pg_catalog.pg_constraint c
                JOIN pg_catalog.pg_class t ON t.oid = c.conrelid
                JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace
                WHERE n.nspname = current_schema()
                  AND t.relname = :table_name
                """
            ),
            {"table_name": table_name},
        ).all()
    )


def _kb_chunk_fk_targets(conn) -> dict[str, str]:
    return dict(
        conn.execute(
            text(
                """
                SELECT c.conname, ft.relname
                FROM pg_catalog.pg_constraint c
                JOIN pg_catalog.pg_class t ON t.oid = c.conrelid
                JOIN pg_catalog.pg_class ft ON ft.oid = c.confrelid
                JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace
                WHERE n.nspname = current_schema()
                  AND t.relname = 'kb_chunk'
                  AND c.contype = 'f'
                """
            )
        ).all()
    )


@pytest.fixture(scope="module", params=["public", "wave01_isolated"])
def migrated_engine(request):
    if (
        not shutil.which("docker")
        or subprocess.run(
            ["docker", "image", "inspect", "house-safety-kb-db"],
            capture_output=True,
        ).returncode
    ):
        pytest.skip("requires Docker and locally built house-safety-kb-db image")

    password = secrets.token_hex(16)
    cid = _docker(
        "run",
        "--rm",
        "-d",
        "-p",
        "127.0.0.1::5432",
        "-e",
        "POSTGRES_DB=mig0012_test",
        "-e",
        f"POSTGRES_PASSWORD={password}",
        "house-safety-kb-db",
    )
    try:
        _wait_pg_ready(cid)
        port = _docker("port", cid, "5432/tcp").removeprefix("127.0.0.1:")
        assert port.isdecimal()
        url = f"postgresql+psycopg://postgres:{password}@127.0.0.1:{port}/mig0012_test"

        if request.param == "wave01_isolated":
            admin = create_engine(url)
            try:
                with admin.begin() as c:
                    for ext in ("vector", "pg_jieba", "pg_trgm"):
                        c.exec_driver_sql(f"CREATE EXTENSION {ext} WITH SCHEMA public")
                    c.exec_driver_sql("CREATE SCHEMA wave01_isolated")
            finally:
                admin.dispose()
            url += "?options=--search_path=wave01_isolated"

        eng = create_engine(url)
        try:
            _run_alembic(url, "upgrade", PREV_REV)
            with eng.connect() as c:
                assert c.scalar(text("SELECT version_num FROM alembic_version")) == PREV_REV
            yield eng, url
        finally:
            eng.dispose()
    finally:
        _docker("rm", "-f", cid)


def test_0012_upgrade_downgrade_roundtrip_and_constraints(migrated_engine):
    eng, url = migrated_engine

    # Pre-migration row so the effective_date/detection_year backfill is covered.
    with eng.begin() as c:
        c.execute(
            text(
                """
                INSERT INTO inspections (
                    inspection_id, org_code, detection_date, detection_end
                )
                VALUES ('insp_pre12', '01029', DATE '2024-01-01', DATE '2024-02-01')
                """
            )
        )

    # ------------------------------------------------------------------
    # 1. 0011 -> 0012
    # ------------------------------------------------------------------
    _run_alembic(url, "upgrade", TARGET_REV)

    with eng.connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == TARGET_REV

        # Every new inspections column exists and old columns are untouched.
        inspections_cols = _column_names(c, "inspections")
        assert INSPECTIONS_ADDED_COLUMNS <= inspections_cols
        assert {
            "status",
            "has_conclusion",
            "appraisal_type",
            "appraisal_name",
            "detection_date",
            "detection_end",
            "appraisal_area",
            "damage_desc",
        } <= inspections_cols

        # Backfill ran for rows that existed before the upgrade.
        backfill = c.execute(
            text(
                """
                SELECT effective_date, detection_year
                FROM inspections
                WHERE inspection_id = 'insp_pre12'
                """
            )
        ).mappings().one()
        assert str(backfill["effective_date"]) == "2024-02-01"
        assert backfill["detection_year"] == 2024

        # New tables exist.
        assert _relation_exists(c, "case_conflict_audit")
        assert _relation_exists(c, "inspection_conclusions")

        # New inspections indexes exist (and defect_tags is GIN).
        indexes = _index_names(c)
        for name in (
            "idx_inspections_ingest_scope_org",
            "idx_inspections_zhuang_date",
            "idx_inspections_defect_tags",
        ):
            assert name in indexes
        assert "USING gin" in indexes["idx_inspections_defect_tags"]

        # Corpus-partitioned HNSW indexes exist and the global one is gone.
        for name, corpus in (
            ("ix_kb_embedding_case_hnsw", "case"),
            ("ix_kb_embedding_standard_hnsw", "standard"),
        ):
            assert name in indexes
            definition = indexes[name]
            assert "hnsw" in definition
            assert "halfvec_cosine_ops" in definition
            assert "m='16'" in definition
            assert "ef_construction='64'" in definition
            assert "WHERE" in definition
            assert f"corpus = '{corpus}'" in definition
        assert "ix_kb_embedding_emb_hnsw" not in indexes

        # inspection_conclusions primary key and CHECK constraints.
        conclusion_constraints = _constraint_names(c, "inspection_conclusions")
        assert "inspection_conclusions_pkey" in conclusion_constraints
        for name in (
            "chk_inspection_conclusions_axis",
            "chk_inspection_conclusions_status",
            "chk_inspection_conclusions_freshness",
        ):
            assert name in conclusion_constraints
        conflict_constraints = _constraint_names(c, "case_conflict_audit")
        assert "chk_case_conflict_audit_type" in conflict_constraints
        assert "chk_case_conflict_audit_review_status" in conflict_constraints

        # kb_chunk gained its new columns.
        assert KB_CHUNK_ADDED_COLUMNS <= _column_names(c, "kb_chunk")

        # Snapshot FK dropped, citations FK added.
        fk_targets = _kb_chunk_fk_targets(c)
        assert "published_timeline_snapshot" not in fk_targets.values()
        assert "inspections" in fk_targets.values()
        inspection_fk = next(
            name for name, target in fk_targets.items() if target == "inspections"
        )
        inspection_fk_def = _constraint_names(c, "kb_chunk")[inspection_fk]
        assert "ON DELETE CASCADE" in inspection_fk_def

        # The four track CHECKs now accept the 8 axes plus 'unified'.
        for table_name in (
            "backtest_run",
            "case_inference_diagnostic",
            "ai_crosscheck_run",
            "field_review",
        ):
            constraint_defs = _constraint_names(c, table_name)
            relaxed = constraint_defs[f"chk_{table_name}_track_5d"]
            for value in (
                "safety",
                "seismic",
                "comprehensive",
                "dangerous",
                "repair_fund",
                "repair_scope",
                "safety_assessment",
                "condition_grade",
                "unified",
            ):
                assert value in relaxed, (table_name, value)

    # ------------------------------------------------------------------
    # 2. Row-level checks for the new tables
    # ------------------------------------------------------------------
    with eng.begin() as c:
        c.execute(
            text(
                """
                INSERT INTO inspections (inspection_id, org_code, zhuang_id)
                VALUES ('insp_mig12', '01029', 'Z-001')
                """
            )
        )
        group_id = c.scalar(
            text(
                """
                INSERT INTO case_conflict_audit (
                    conflict_type, building_key, detection_date, axis,
                    inspection_ids, grades, detail
                )
                VALUES (
                    'same_day_axis_conflict', 'Z-001', DATE '2024-05-01', 'safety',
                    ARRAY['insp_mig12'], ARRAY['B'], '{"reason": "test"}'::jsonb
                )
                RETURNING conflict_group_id
                """
            )
        )
        assert group_id is not None

        c.execute(
            text(
                """
                INSERT INTO inspection_conclusions (
                    inspection_id, axis, status, grade_code, grade_level, grade_raw,
                    source_column, edition_id, edition_freshness, vote_eligible,
                    conflict_group_id, mapping_version
                )
                VALUES (
                    'insp_mig12', 'safety', 'mapped', 'B', '2', 'B级',
                    '鉴定结论-安全性', 'GB 50023-2009', 'current', true,
                    :group_id, 'v5d-1'
                )
                """
            ),
            {"group_id": group_id},
        )
        # Legacy freshness is a valid value too.
        c.execute(
            text(
                """
                INSERT INTO inspection_conclusions (
                    inspection_id, axis, status, edition_freshness, mapping_version
                )
                VALUES ('insp_mig12', 'condition_grade', 'unmapped', 'legacy', 'v5d-1')
                """
            )
        )

        # Invalid axis rejected.
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            c.execute(
                text(
                    """
                    INSERT INTO inspection_conclusions (
                        inspection_id, axis, status, mapping_version
                    )
                    VALUES ('insp_mig12', 'not_an_axis', 'mapped', 'v5d-1')
                    """
                )
            )
        sp.rollback()

        # Invalid status rejected.
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            c.execute(
                text(
                    """
                    INSERT INTO inspection_conclusions (
                        inspection_id, axis, status, mapping_version
                    )
                    VALUES ('insp_mig12', 'seismic', 'auto_mapped', 'v5d-1')
                    """
                )
            )
        sp.rollback()

        # Invalid freshness rejected.
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            c.execute(
                text(
                    """
                    INSERT INTO inspection_conclusions (
                        inspection_id, axis, status, edition_freshness, mapping_version
                    )
                    VALUES ('insp_mig12', 'seismic', 'mapped', 'stale', 'v5d-1')
                    """
                )
            )
        sp.rollback()

        # Invalid conflict_type / review_status rejected.
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            c.execute(
                text(
                    """
                    INSERT INTO case_conflict_audit (
                        conflict_type, building_key, inspection_ids
                    )
                    VALUES ('unknown_conflict', 'Z-001', ARRAY['insp_mig12'])
                    """
                )
            )
        sp.rollback()

        # ------------------------------------------------------------------
        # 3. kb_chunk: case 'profile' accepts NULL track/building_id/org_code
        # ------------------------------------------------------------------
        batch_id = c.scalar(
            text(
                """
                INSERT INTO import_batch (
                    source_namespace, source_file, source_sha256
                )
                VALUES ('mig12_ns', 'mig12.xlsx', :sha)
                RETURNING batch_id
                """
            ),
            {"sha": "d" * 64},
        )
        publish_id = c.scalar(
            text(
                """
                INSERT INTO governance_publish (batch_id, status, mapping_version)
                VALUES (:batch_id, 'published', '1')
                RETURNING publish_id
                """
            ),
            {"batch_id": batch_id},
        )
        fingerprints = json.dumps(
            dict.fromkeys(
                ("extractor", "dictionary", "clauses", "model", "manifest"),
                "e" * 64,
            )
        )
        c.execute(
            text(
                """
                INSERT INTO wave03_index (
                    index_version, publish_id, model, fingerprints, status
                )
                VALUES ('idx_0012', :publish_id, 'test-model', CAST(:fp AS jsonb), 'ready')
                """
            ),
            {"publish_id": publish_id, "fp": fingerprints},
        )

        profile_content = "结构类型：砖混；建成年代：1990"
        c.execute(
            text(
                """
                INSERT INTO kb_chunk (
                    index_version, publish_id, corpus, source_id, view, fragment_no,
                    inspection_id, track, building_id, org_code, org_scope,
                    effective_date, detection_year, appraisal_slug,
                    citable, content, content_sha256, display_content, locator
                )
                VALUES (
                    'idx_0012', :publish_id, 'case', 'case_profile_1', 'profile', 0,
                    'insp_mig12', NULL, NULL, NULL, NULL,
                    DATE '2024-05-01', 2024, 'safety-appraisal',
                    false, :content, :sha, :content, '{"case": "profile"}'::jsonb
                )
                """
            ),
            {
                "publish_id": publish_id,
                "content": profile_content,
                "sha": _sha256_hex(profile_content),
            },
        )

        # A case chunk with citable=true must still be rejected.
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            bad_content = "invalid citable case chunk"
            c.execute(
                text(
                    """
                    INSERT INTO kb_chunk (
                        index_version, publish_id, corpus, source_id, view, fragment_no,
                        inspection_id, citable, content, content_sha256, locator
                    )
                    VALUES (
                        'idx_0012', :publish_id, 'case', 'case_bad_citable', 'summary', 0,
                        'insp_mig12', true, :content, :sha, '{"x": 1}'::jsonb
                    )
                    """
                ),
                {
                    "publish_id": publish_id,
                    "content": bad_content,
                    "sha": _sha256_hex(bad_content),
                },
            )
        sp.rollback()

        # A case chunk with an invalid org_scope must be rejected.
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            bad_scope_content = "invalid org scope case chunk"
            c.execute(
                text(
                    """
                    INSERT INTO kb_chunk (
                        index_version, publish_id, corpus, source_id, view, fragment_no,
                        inspection_id, org_scope, citable, content, content_sha256, locator
                    )
                    VALUES (
                        'idx_0012', :publish_id, 'case', 'case_bad_scope', 'summary', 0,
                        'insp_mig12', 'bogus', false, :content, :sha, '{"x": 1}'::jsonb
                    )
                    """
                ),
                {
                    "publish_id": publish_id,
                    "content": bad_scope_content,
                    "sha": _sha256_hex(bad_scope_content),
                },
            )
        sp.rollback()

        # The 0010 standard branch is copied unchanged: a clause row still works.
        c.execute(
            text(
                """
                INSERT INTO standards (standard_id, code, name)
                VALUES ('STD_12', 'DB11/T 637-2024', '房屋结构安全鉴定标准')
                """
            )
        )
        c.execute(
            text(
                """
                INSERT INTO standard_edition (edition_id, standard_id, version, status)
                VALUES ('DB11/T 637-2024', 'STD_12', '2024', '现行')
                """
            )
        )
        c.execute(
            text(
                """
                INSERT INTO clauses (clause_id, edition_id, clause_no, text)
                VALUES ('DB11/T 637-2024::正文::5.1.1', 'DB11/T 637-2024', '5.1.1', '条文内容')
                """
            )
        )
        standard_content = "5.1.1 条文内容"
        c.execute(
            text(
                """
                INSERT INTO kb_chunk (
                    index_version, publish_id, corpus, source_id, view, fragment_no,
                    edition_id, clause_id, clause_no, text_part, citable,
                    content, content_sha256, locator
                )
                VALUES (
                    'idx_0012', :publish_id, 'standard', 'std_clause_5_1_1', 'clause', 0,
                    'DB11/T 637-2024', 'DB11/T 637-2024::正文::5.1.1', '5.1.1', '正文', false,
                    :content, :sha, '{"clause_id": "DB11/T 637-2024::正文::5.1.1"}'::jsonb
                )
                """
            ),
            {
                "publish_id": publish_id,
                "content": standard_content,
                "sha": _sha256_hex(standard_content),
            },
        )

        # The 0010 standard `view='table'` branch must still accept rows.
        table_content = "表 5.1 可靠性等级"
        c.execute(
            text(
                """
                INSERT INTO kb_chunk (
                    index_version, publish_id, corpus, source_id, view, fragment_no,
                    edition_id, clause_id, clause_no, text_part, citable,
                    content, content_sha256, locator
                )
                VALUES (
                    'idx_0012', :publish_id, 'standard', 'std_table_5_1', 'table', 0,
                    'DB11/T 637-2024', NULL, NULL, '正文', false,
                    :content, :sha, '{"table_no": "5.1"}'::jsonb
                )
                """
            ),
            {
                "publish_id": publish_id,
                "content": table_content,
                "sha": _sha256_hex(table_content),
            },
        )

        # Positive org_scope value is accepted on the case branch.
        assigned_content = "已分配机构的案例摘要"
        c.execute(
            text(
                """
                INSERT INTO kb_chunk (
                    index_version, publish_id, corpus, source_id, view, fragment_no,
                    inspection_id, track, building_id, org_code, org_scope,
                    citable, content, content_sha256, locator
                )
                VALUES (
                    'idx_0012', :publish_id, 'case', 'case_assigned', 'summary', 0,
                    'insp_mig12', 'safety', NULL, '01029', 'assigned',
                    false, :content, :sha, '{"case": "assigned"}'::jsonb
                )
                """
            ),
            {
                "publish_id": publish_id,
                "content": assigned_content,
                "sha": _sha256_hex(assigned_content),
            },
        )

        # inspection -> kb_chunk -> kb_embedding must cascade end-to-end.
        c.execute(
            text(
                """
                INSERT INTO inspections (inspection_id, detection_date)
                VALUES ('insp_cascade', DATE '2024-06-01')
                """
            )
        )
        cascade_content = "级联删除测试案例"
        cascade_chunk_id = int(
            c.scalar(
                text(
                    """
                    INSERT INTO kb_chunk (
                        index_version, publish_id, corpus, source_id, view, fragment_no,
                        inspection_id, citable, content, content_sha256, locator
                    )
                    VALUES (
                        'idx_0012', :publish_id, 'case', 'case_cascade', 'summary', 0,
                        'insp_cascade', false, :content, :sha, '{"case": "cascade"}'::jsonb
                    )
                    RETURNING chunk_id
                    """
                ),
                {
                    "publish_id": publish_id,
                    "content": cascade_content,
                    "sha": _sha256_hex(cascade_content),
                },
            )
        )
        halfvec = _halfvec_1024_type(c)
        zero_vector = "[" + ",".join(["0"] * 1024) + "]"
        c.execute(
            text(
                f"""
                INSERT INTO kb_embedding (chunk_id, corpus, model, emb)
                VALUES (:chunk_id, 'case', 'test-model', CAST(:emb AS {halfvec}))
                """
            ),
            {"chunk_id": cascade_chunk_id, "emb": zero_vector},
        )
        c.execute(
            text("DELETE FROM inspections WHERE inspection_id = 'insp_cascade'")
        )
        assert (
            c.scalar(
                text("SELECT COUNT(*) FROM kb_chunk WHERE source_id = 'case_cascade'")
            )
            == 0
        )
        assert (
            c.scalar(
                text(
                    "SELECT COUNT(*) FROM kb_embedding WHERE chunk_id = :chunk_id"
                ),
                {"chunk_id": cascade_chunk_id},
            )
            == 0
        )

        # A new-track row must not abort downgrade: the rollback policy removes
        # rows the narrow 0011 CHECK cannot represent.
        c.execute(
            text(
                """
                INSERT INTO backtest_run (
                    index_version, track, run_key, split, params, metrics,
                    predictions, code_sha256
                )
                VALUES (
                    'idx_0012', 'seismic', 'run_seismic_5d',
                    '{}'::jsonb, '{}'::jsonb, '{}'::jsonb, '{}'::jsonb,
                    :sha
                )
                """
            ),
            {"sha": "f" * 64},
        )

    # ------------------------------------------------------------------
    # 4. 0012 -> 0011 must restore the 0011 schema exactly.
    # ------------------------------------------------------------------
    _run_alembic(url, "downgrade", PREV_REV)

    with eng.connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == PREV_REV

        inspections_cols = _column_names(c, "inspections")
        assert not (INSPECTIONS_ADDED_COLUMNS & inspections_cols)
        assert "status" in inspections_cols and "damage_desc" in inspections_cols

        assert not _relation_exists(c, "case_conflict_audit")
        assert not _relation_exists(c, "inspection_conclusions")

        indexes = _index_names(c)
        assert "ix_kb_embedding_emb_hnsw" in indexes
        assert "hnsw" in indexes["ix_kb_embedding_emb_hnsw"]
        assert "ix_kb_embedding_case_hnsw" not in indexes
        assert "ix_kb_embedding_standard_hnsw" not in indexes
        for name in (
            "idx_inspections_ingest_scope_org",
            "idx_inspections_zhuang_date",
            "idx_inspections_defect_tags",
        ):
            assert name not in indexes

        kb_chunk_cols = _column_names(c, "kb_chunk")
        assert not (KB_CHUNK_ADDED_COLUMNS & kb_chunk_cols)
        assert "publish_id" in kb_chunk_cols
        assert "inspection_id" in kb_chunk_cols

        fk_targets = _kb_chunk_fk_targets(c)
        assert "published_timeline_snapshot" in fk_targets.values()
        assert "inspections" not in fk_targets.values()

        # Old CASE/standard CHECK restored.
        kb_check = _constraint_names(c, "kb_chunk")["chk_kb_chunk_corpus_view"]
        assert "track IS NOT NULL" in kb_check
        assert "building_id IS NOT NULL" in kb_check
        assert "org_code IS NOT NULL" in kb_check
        assert "profile" not in kb_check
        assert "'table'::text" in kb_check

        # The NULL-track case chunk was removed by the downgrade.
        assert (
            c.scalar(
                text(
                    "SELECT COUNT(*) FROM kb_chunk WHERE source_id = 'case_profile_1'"
                )
            )
            == 0
        )
        # The standard chunk remains valid under the restored 0010 branch.
        assert (
            c.scalar(
                text(
                    "SELECT COUNT(*) FROM kb_chunk WHERE source_id = 'std_clause_5_1_1'"
                )
            )
            == 1
        )
        # 0010's view='table' branch also survives the roundtrip.
        assert (
            c.scalar(
                text(
                    "SELECT COUNT(*) FROM kb_chunk WHERE source_id = 'std_table_5_1'"
                )
            )
            == 1
        )
        # A case chunk with a NULL building_id cannot satisfy the 0011 check.
        assert (
            c.scalar(
                text(
                    "SELECT COUNT(*) FROM kb_chunk WHERE source_id = 'case_assigned'"
                )
            )
            == 0
        )
        # New-track rows are removed before the narrow CHECK is restored.
        assert (
            c.scalar(
                text(
                    "SELECT COUNT(*) FROM backtest_run WHERE run_key = 'run_seismic_5d'"
                )
            )
            == 0
        )
        # The original kb_embedding FK is restored without a cascade action.
        embedding_fks = [
            definition
            for definition in _constraint_names(c, "kb_embedding").values()
            if "REFERENCES kb_chunk" in definition
        ]
        assert embedding_fks
        assert all("CASCADE" not in definition for definition in embedding_fks)

        # Track CHECK constraints are back to the narrow vocabulary.
        for table_name in (
            "backtest_run",
            "case_inference_diagnostic",
            "ai_crosscheck_run",
            "field_review",
        ):
            constraint_defs = _constraint_names(c, table_name)
            assert f"chk_{table_name}_track_5d" not in constraint_defs
            track_checks = [
                d
                for d in constraint_defs.values()
                if "track" in d.lower()
                and "safety" in d
                and "repair_fund" in d
                and "seismic" not in d
            ]
            assert track_checks, f"no narrow track CHECK restored on {table_name}"

    # ------------------------------------------------------------------
    # 5. 0011 -> 0012 again.
    # ------------------------------------------------------------------
    _run_alembic(url, "upgrade", TARGET_REV)
    with eng.connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == TARGET_REV
        assert INSPECTIONS_ADDED_COLUMNS <= _column_names(c, "inspections")
        assert _relation_exists(c, "case_conflict_audit")
        assert _relation_exists(c, "inspection_conclusions")

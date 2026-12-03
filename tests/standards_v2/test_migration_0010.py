"""Isolated PG16 migration and constraint tests for 0010_standards_full_pipeline."""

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
from sqlalchemy.exc import DBAPIError, IntegrityError

ROOT = Path(__file__).resolve().parents[2]
PREV_REV = "0009_building_address"
TARGET_REV = "0010_standards_full_pipeline"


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


def _sha256_hex(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


@pytest.fixture(scope="module", params=["public", "wave01_isolated"])
def migrated_engine(request):
    if (
        not shutil.which("docker")
        or subprocess.run(["docker", "image", "inspect", "house-safety-kb-db"], capture_output=True).returncode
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
        "POSTGRES_DB=mig0010_test",
        "-e",
        f"POSTGRES_PASSWORD={password}",
        "house-safety-kb-db",
    )
    try:
        _wait_pg_ready(cid)
        port = _docker("port", cid, "5432/tcp").removeprefix("127.0.0.1:")
        assert port.isdecimal()
        url = f"postgresql+psycopg://postgres:{password}@127.0.0.1:{port}/mig0010_test"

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
            # Round-trip: 0009 -> 0010 -> 0009 -> 0010
            _run_alembic(url, "upgrade", PREV_REV)
            _run_alembic(url, "upgrade", TARGET_REV)
            _run_alembic(url, "downgrade", PREV_REV)
            with eng.connect() as c:
                assert c.scalar(text("SELECT version_num FROM alembic_version")) == PREV_REV
                # text_part from 0003 and standard_review_ledger from 0008 must remain intact
                assert c.scalar(
                    text(
                        """
                        SELECT EXISTS (
                            SELECT 1 FROM information_schema.columns
                            WHERE table_schema = current_schema()
                              AND table_name = 'clauses'
                              AND column_name = 'text_part'
                        )
                        """
                    )
                )
                assert c.scalar(
                    text(
                        """
                        SELECT EXISTS (
                            SELECT 1 FROM information_schema.tables
                            WHERE table_schema = current_schema()
                              AND table_name = 'standard_review_ledger'
                        )
                        """
                    )
                )
            _run_alembic(url, "upgrade", TARGET_REV)
            with eng.connect() as c:
                assert c.scalar(text("SELECT version_num FROM alembic_version")) == TARGET_REV
            yield eng, url
        finally:
            eng.dispose()
    finally:
        _docker("rm", "-f", cid)


def test_clauses_extensions_uniqueness_and_review_ledger_preserved(migrated_engine):
    eng, _ = migrated_engine
    with eng.begin() as c:
        c.execute(
            text(
                """
                INSERT INTO standards (standard_id, code, name)
                VALUES ('STD_T', 'GB 50023-2009', '建筑抗震鉴定标准')
                """
            )
        )
        c.execute(
            text(
                """
                INSERT INTO standard_edition (edition_id, standard_id, version, status)
                VALUES ('GB 50023-2009', 'STD_T', '2009', '现行')
                """
            )
        )

        # Default values for new clause columns
        c.execute(
            text(
                """
                INSERT INTO clauses (clause_id, edition_id, clause_no, text)
                VALUES ('GB 50023-2009::正文::3.1.1', 'GB 50023-2009', '3.1.1', '正文条款')
                """
            )
        )
        row = c.execute(
            text(
                """
                SELECT text_part, page_spans, synthetic_id, verification_tier,
                       source_pdf_sha256, clause_text_sha256, book_page_from,
                       book_page_to, extractor_version
                FROM clauses
                WHERE clause_id = 'GB 50023-2009::正文::3.1.1'
                """
            )
        ).mappings().one()
        assert row["text_part"] == "正文"
        assert row["page_spans"] == []
        assert row["synthetic_id"] is False
        assert row["verification_tier"] == "nav_only"

        # Same (edition_id, clause_no) allowed with different text_part
        c.execute(
            text(
                """
                INSERT INTO clauses (clause_id, edition_id, clause_no, text_part, text, verification_tier)
                VALUES ('GB 50023-2009::条文说明::3.1.1', 'GB 50023-2009', '3.1.1', '条文说明', '条文说明内容', 'nav_only')
                """
            )
        )

        # Duplicate (edition_id, clause_no, text_part) rejected by uq_clauses_edition_no_part
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            c.execute(
                text(
                    """
                    INSERT INTO clauses (clause_id, edition_id, clause_no, text_part, text)
                    VALUES ('GB 50023-2009::正文::3.1.1_dup', 'GB 50023-2009', '3.1.1', '正文', '重复条款')
                    """
                )
            )
        sp.rollback()

        # Invalid verification_tier rejected
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            c.execute(
                text(
                    """
                    INSERT INTO clauses (clause_id, edition_id, clause_no, text, verification_tier)
                    VALUES ('GB 50023-2009::正文::3.1.2', 'GB 50023-2009', '3.1.2', '内容', 'auto_verified')
                    """
                )
            )
        sp.rollback()

        # 0008 chk_clause_review_required still enforced
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            c.execute(
                text(
                    """
                    INSERT INTO clauses (clause_id, edition_id, clause_no, text, transcription_verified)
                    VALUES ('GB 50023-2009::正文::3.1.3', 'GB 50023-2009', '3.1.3', '未审核不可标记', true)
                    """
                )
            )
        sp.rollback()

        # 0008 standard_review_ledger + protect_standard_review_ledger() trigger intact
        ledger_raw = json.dumps({"edition": "GB 50023-2009"})
        ledger_sha = _sha256_hex(ledger_raw)
        doc_sha = "b" * 64
        c.execute(
            text(
                """
                INSERT INTO standard_review_ledger (
                    ledger_sha256, ledger_raw, edition_id, edition_version,
                    standard_code, doc_sha256, review_kind
                )
                VALUES (:lsha, :lraw, 'GB 50023-2009', '2009', 'GB 50023-2009', :dsha, 'synthetic')
                """
            ),
            {"lsha": ledger_sha, "lraw": ledger_raw, "dsha": doc_sha},
        )
        sp = c.begin_nested()
        with pytest.raises(DBAPIError, match="review ledger is immutable"):
            c.execute(
                text("UPDATE standard_review_ledger SET ledger_raw = 'tampered' WHERE ledger_sha256 = :lsha"),
                {"lsha": ledger_sha},
            )
        sp.rollback()

        # Valid reviewed clause + revoked_at update succeed
        c.execute(
            text(
                """
                INSERT INTO clauses (
                    clause_id, edition_id, clause_no, text, transcription_verified,
                    review_ledger_sha256, review_text_sha256, verification_tier
                )
                VALUES (
                    'GB 50023-2009::正文::3.1.4', 'GB 50023-2009', '3.1.4', '已审核条款', true,
                    :lsha, :tsha, 'verified_citable'
                )
                """
            ),
            {"lsha": ledger_sha, "tsha": _sha256_hex("已审核条款")},
        )
        c.execute(
            text("UPDATE standard_review_ledger SET revoked_at = now() WHERE ledger_sha256 = :lsha"),
            {"lsha": ledger_sha},
        )


def test_new_tables_constraints_and_cascades(migrated_engine):
    eng, _ = migrated_engine
    with eng.begin() as c:
        c.execute(
            text(
                """
                INSERT INTO standards (standard_id, code, name)
                VALUES ('STD_N', 'JGJ 125-2016', '危险房屋鉴定标准')
                ON CONFLICT DO NOTHING
                """
            )
        )
        c.execute(
            text(
                """
                INSERT INTO standard_edition (edition_id, standard_id, version, status)
                VALUES ('JGJ 125-2016', 'STD_N', '2016', '现行'),
                       ('JGJ 125-99', 'STD_N', '1999', '废止')
                ON CONFLICT DO NOTHING
                """
            )
        )
        c.execute(
            text(
                """
                INSERT INTO clauses (clause_id, edition_id, clause_no, text)
                VALUES ('JGJ 125-2016::正文::4.2.1', 'JGJ 125-2016', '4.2.1', '构件评定')
                ON CONFLICT DO NOTHING
                """
            )
        )

        # 1. clause_tables + NULLS NOT DISTINCT uniqueness
        c.execute(
            text(
                """
                INSERT INTO clause_tables (
                    table_id, edition_id, clause_id, parent_clause_no,
                    table_no, title, text_part, page_from, page_to, markdown
                )
                VALUES (
                    'JGJ 125-2016::正文::4.2-1::null', 'JGJ 125-2016', 'JGJ 125-2016::正文::4.2.1',
                    '4.2.1', '4.2-1', '评定表', '正文', NULL, NULL, '| a | b |'
                )
                """
            )
        )
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            c.execute(
                text(
                    """
                    INSERT INTO clause_tables (
                        table_id, edition_id, table_no, text_part, page_from, markdown
                    )
                    VALUES (
                        'JGJ 125-2016::正文::4.2-1::dup', 'JGJ 125-2016',
                        '4.2-1', '正文', NULL, '| a | b |'
                    )
                    """
                )
            )
        sp.rollback()

        # 2. inspection_clause_citations checks, NULLS NOT DISTINCT dedupe, CASCADE delete
        c.execute(
            text(
                """
                INSERT INTO inspections (inspection_id, org_code)
                VALUES ('insp_mig_1', '01029')
                """
            )
        )
        c.execute(
            text(
                """
                INSERT INTO inspection_clause_citations (
                    inspection_id, source_column, edition_id, clause_no, table_no,
                    cite_kind, raw_snippet, match_status, extractor_version
                )
                VALUES (
                    'insp_mig_1', '鉴定结论-验算评级结果', 'JGJ 125-2016', '4.2.1', NULL,
                    'clause', '第4.2.1条', 'matched', 'v2.0.0'
                )
                """
            )
        )
        # Duplicate with NULL table_no rejected by uq_icc_dedupe
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            c.execute(
                text(
                    """
                    INSERT INTO inspection_clause_citations (
                        inspection_id, source_column, edition_id, clause_no, table_no,
                        cite_kind, raw_snippet, match_status, extractor_version
                    )
                    VALUES (
                        'insp_mig_1', '鉴定结论-验算评级结果', 'JGJ 125-2016', '4.2.1', NULL,
                        'clause', '第4.2.1条', 'ambiguous', 'v2.0.0'
                    )
                    """
                )
            )
        sp.rollback()

        for bad_col, bad_val in (("cite_kind", "paragraph"), ("match_status", "unknown")):
            sp = c.begin_nested()
            with pytest.raises(IntegrityError):
                c.execute(
                    text(
                        """
                        INSERT INTO inspection_clause_citations (
                            inspection_id, source_column, cite_kind, raw_snippet,
                            match_status, extractor_version
                        )
                        VALUES (
                            'insp_mig_1', '处理建议结论', :ck, '第1.1条', :ms, 'v2.0.0'
                        )
                        """
                    ),
                    {
                        "ck": bad_val if bad_col == "cite_kind" else "clause",
                        "ms": bad_val if bad_col == "match_status" else "matched",
                    },
                )
            sp.rollback()

        c.execute(text("DELETE FROM inspections WHERE inspection_id = 'insp_mig_1'"))
        assert (
            c.scalar(
                text("SELECT COUNT(*) FROM inspection_clause_citations WHERE inspection_id = 'insp_mig_1'")
            )
            == 0
        )

        # 3. standard_version_diff
        c.execute(
            text(
                """
                INSERT INTO standard_version_diff (
                    old_edition_id, new_edition_id, old_clause_no, new_clause_no,
                    diff_type, summary, similarity
                )
                VALUES ('JGJ 125-99', 'JGJ 125-2016', '4.2.1', '4.2.1', 'modified', '阈值微调', 0.85)
                """
            )
        )
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            c.execute(
                text(
                    """
                    INSERT INTO standard_version_diff (
                        old_edition_id, new_edition_id, diff_type
                    )
                    VALUES ('JGJ 125-99', 'JGJ 125-2016', 'replaced')
                    """
                )
            )
        sp.rollback()

        # 4. standard_topic_map
        c.execute(
            text(
                """
                INSERT INTO standard_topic_map (
                    topic_key, edition_id, clause_id, clause_no, grade_system
                )
                VALUES ('masonry_crack', 'JGJ 125-2016', 'JGJ 125-2016::正文::4.2.1', '4.2.1', 'dangerous')
                """
            )
        )
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            c.execute(
                text(
                    """
                    INSERT INTO standard_topic_map (topic_key, edition_id, clause_no)
                    VALUES ('masonry_crack', 'JGJ 125-2016', '4.2.1')
                    """
                )
            )
        sp.rollback()


def test_kb_chunk_accepts_standard_table_view_and_rejects_invalid(migrated_engine):
    eng, _ = migrated_engine
    with eng.begin() as c:
        batch_id = c.scalar(
            text(
                """
                INSERT INTO import_batch (source_namespace, source_file, source_sha256)
                VALUES ('mig10_ns', 'mig10.xlsx', :sha)
                RETURNING batch_id
                """
            ),
            {"sha": "a" * 64},
        )
        publish_id = c.scalar(
            text(
                """
                INSERT INTO governance_publish (batch_id, status, mapping_version)
                VALUES (:b, 'published', '1')
                RETURNING publish_id
                """
            ),
            {"b": batch_id},
        )
        fp = json.dumps(dict.fromkeys(("extractor", "dictionary", "clauses", "model", "manifest"), "a" * 64))
        c.execute(
            text(
                """
                INSERT INTO wave03_index (index_version, publish_id, model, fingerprints, status)
                VALUES ('idx_0010', :p, 'test-model', CAST(:fp AS jsonb), 'ready')
                """
            ),
            {"p": publish_id, "fp": fp},
        )
        c.execute(
            text(
                """
                INSERT INTO standards (standard_id, code, name)
                VALUES ('STD_KB', 'DB11/T 637-2024', '房屋结构安全鉴定标准')
                ON CONFLICT DO NOTHING
                """
            )
        )
        c.execute(
            text(
                """
                INSERT INTO standard_edition (edition_id, standard_id, version, status)
                VALUES ('DB11/T 637-2024', 'STD_KB', '2024', '现行')
                ON CONFLICT DO NOTHING
                """
            )
        )
        c.execute(
            text(
                """
                INSERT INTO clauses (clause_id, edition_id, clause_no, text)
                VALUES ('DB11/T 637-2024::正文::5.1.1', 'DB11/T 637-2024', '5.1.1', '条文内容')
                ON CONFLICT DO NOTHING
                """
            )
        )

        # Valid standard table chunk with clause_id IS NULL and clause_no IS NULL
        tbl_content = "| 项目 | 限值 |\n| --- | --- |\n| 裂缝 | 0.3mm |"
        c.execute(
            text(
                """
                INSERT INTO kb_chunk (
                    index_version, publish_id, corpus, source_id, view, fragment_no,
                    edition_id, clause_id, clause_no, text_part, citable,
                    content, content_sha256, locator
                )
                VALUES (
                    'idx_0010', :p, 'standard', 'tbl_5_1', 'table', 0,
                    'DB11/T 637-2024', NULL, NULL, '正文', false,
                    :content, :sha, '{"table_id":"tbl_5_1"}'::jsonb
                )
                """
            ),
            {"p": publish_id, "content": tbl_content, "sha": _sha256_hex(tbl_content)},
        )

        # Valid standard table chunk with citable=true when text_part='正文'
        tbl_content2 = "| 项目 | 限值 |\n| --- | --- |\n| 倾斜 | 0.005 |"
        c.execute(
            text(
                """
                INSERT INTO kb_chunk (
                    index_version, publish_id, corpus, source_id, view, fragment_no,
                    edition_id, clause_id, clause_no, text_part, citable,
                    content, content_sha256, locator
                )
                VALUES (
                    'idx_0010', :p, 'standard', 'tbl_5_2', 'table', 0,
                    'DB11/T 637-2024', NULL, NULL, '正文', true,
                    :content, :sha, '{"table_id":"tbl_5_2"}'::jsonb
                )
                """
            ),
            {"p": publish_id, "content": tbl_content2, "sha": _sha256_hex(tbl_content2)},
        )

        # Valid standard clause chunk
        cl_content = "5.1.1 条文内容"
        c.execute(
            text(
                """
                INSERT INTO kb_chunk (
                    index_version, publish_id, corpus, source_id, view, fragment_no,
                    edition_id, clause_id, clause_no, text_part, citable,
                    content, content_sha256, locator
                )
                VALUES (
                    'idx_0010', :p, 'standard', 'cl_5_1_1', 'clause', 0,
                    'DB11/T 637-2024', 'DB11/T 637-2024::正文::5.1.1', '5.1.1', '正文', false,
                    :content, :sha, '{"clause_id":"DB11/T 637-2024::正文::5.1.1"}'::jsonb
                )
                """
            ),
            {"p": publish_id, "content": cl_content, "sha": _sha256_hex(cl_content)},
        )

        # Invalid combinations must be rejected by chk_kb_chunk_corpus_view
        invalid_cases = [
            # view='clause' with clause_id IS NULL
            dict(
                source_id="bad_clause_null",
                view="clause",
                edition_id="DB11/T 637-2024",
                clause_id=None,
                clause_no="5.1.1",
                text_part="正文",
                citable=False,
                building_id=None,
            ),
            # view='table' with edition_id IS NULL
            dict(
                source_id="bad_table_ed_null",
                view="table",
                edition_id=None,
                clause_id=None,
                clause_no=None,
                text_part="正文",
                citable=False,
                building_id=None,
            ),
            # view='table' with text_part='条文说明' and citable=true
            dict(
                source_id="bad_table_citable",
                view="table",
                edition_id="DB11/T 637-2024",
                clause_id=None,
                clause_no=None,
                text_part="条文说明",
                citable=True,
                building_id=None,
            ),
            # view='table' with building_id NOT NULL
            dict(
                source_id="bad_table_building",
                view="table",
                edition_id="DB11/T 637-2024",
                clause_id=None,
                clause_no=None,
                text_part="正文",
                citable=False,
                building_id=1,
            ),
            # corpus='standard' with view='summary'
            dict(
                source_id="bad_std_view",
                view="summary",
                edition_id="DB11/T 637-2024",
                clause_id=None,
                clause_no=None,
                text_part="正文",
                citable=False,
                building_id=None,
            ),
        ]
        bad_txt = "invalid chunk content"
        bad_sha = _sha256_hex(bad_txt)
        for case in invalid_cases:
            sp = c.begin_nested()
            with pytest.raises(IntegrityError):
                c.execute(
                    text(
                        """
                        INSERT INTO kb_chunk (
                            index_version, publish_id, corpus, source_id, view, fragment_no,
                            edition_id, clause_id, clause_no, text_part, citable,
                            building_id, content, content_sha256, locator
                        )
                        VALUES (
                            'idx_0010', :p, 'standard', :source_id, :view, 0,
                            :edition_id, :clause_id, :clause_no, :text_part, :citable,
                            :building_id, :content, :sha, jsonb_build_object('x', 1)
                        )
                        """
                    ),
                    {**case, "p": publish_id, "content": bad_txt, "sha": bad_sha},
                )
            sp.rollback()


def test_pre_migration_duplicate_clause_aborts_and_verified_tier_backfills():
    if (
        not shutil.which("docker")
        or subprocess.run(["docker", "image", "inspect", "house-safety-kb-db"], capture_output=True).returncode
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
        "POSTGRES_DB=mig0010_guard_test",
        "-e",
        f"POSTGRES_PASSWORD={password}",
        "house-safety-kb-db",
    )
    try:
        _wait_pg_ready(cid)
        port = _docker("port", cid, "5432/tcp").removeprefix("127.0.0.1:")
        url = f"postgresql+psycopg://postgres:{password}@127.0.0.1:{port}/mig0010_guard_test"
        _run_alembic(url, "upgrade", PREV_REV)

        eng = create_engine(url)
        try:
            ledger_raw = json.dumps({"edition": "GB 50023-2009", "test": True})
            ledger_sha = _sha256_hex(ledger_raw)
            verified_text = "已审核历史条款"
            with eng.begin() as c:
                c.execute(
                    text(
                        """
                        INSERT INTO standards (standard_id, code, name)
                        VALUES ('STD_GUARD', 'GB 50023-2009', '建筑抗震鉴定标准')
                        """
                    )
                )
                c.execute(
                    text(
                        """
                        INSERT INTO standard_edition (edition_id, standard_id, version, status)
                        VALUES ('GB 50023-2009', 'STD_GUARD', '2009', '现行')
                        """
                    )
                )
                c.execute(
                    text(
                        """
                        INSERT INTO standard_review_ledger (
                            ledger_sha256, ledger_raw, edition_id, edition_version,
                            standard_code, doc_sha256, review_kind
                        )
                        VALUES (:lsha, :lraw, 'GB 50023-2009', '2009', 'GB 50023-2009', :dsha, 'synthetic')
                        """
                    ),
                    {"lsha": ledger_sha, "lraw": ledger_raw, "dsha": "c" * 64},
                )
                # Verified clause existing prior to 0010
                c.execute(
                    text(
                        """
                        INSERT INTO clauses (
                            clause_id, edition_id, clause_no, text_part, text,
                            transcription_verified, review_ledger_sha256, review_text_sha256
                        )
                        VALUES (
                            'GB 50023-2009::verified', 'GB 50023-2009', '1.0.1', '正文', :txt,
                            true, :lsha, :tsha
                        )
                        """
                    ),
                    {"txt": verified_text, "lsha": ledger_sha, "tsha": _sha256_hex(verified_text)},
                )
                # Duplicate (edition_id, clause_no, text_part)
                c.execute(
                    text(
                        """
                        INSERT INTO clauses (clause_id, edition_id, clause_no, text_part, text)
                        VALUES ('GB 50023-2009::dup_1', 'GB 50023-2009', '9.9.9', '正文', '第一条'),
                               ('GB 50023-2009::dup_2', 'GB 50023-2009', '9.9.9', '正文', '第二条')
                        """
                    )
                )

            res = _run_alembic(url, "upgrade", TARGET_REV, check=False)
            assert res.returncode != 0
            assert "duplicate (edition_id, clause_no, text_part)" in res.stderr
            assert "(GB 50023-2009, 9.9.9, 正文) count=2" in res.stderr

            # Remove the duplicate, keep verified + unverified rows, and verify backfill on 0009 -> 0010
            with eng.begin() as c:
                c.execute(text("DELETE FROM clauses WHERE clause_id = 'GB 50023-2009::dup_2'"))
            _run_alembic(url, "upgrade", TARGET_REV)

            with eng.connect() as c:
                tiers = dict(
                    c.execute(
                        text("SELECT clause_id, verification_tier FROM clauses")
                    ).all()
                )
            assert tiers["GB 50023-2009::verified"] == "verified_citable"
            assert tiers["GB 50023-2009::dup_1"] == "nav_only"
        finally:
            eng.dispose()
    finally:
        _docker("rm", "-f", cid)

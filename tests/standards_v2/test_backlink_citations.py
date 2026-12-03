"""Isolated PG16 tests for Step A alias backfill, Step B citation backlinking, and idempotency."""

from __future__ import annotations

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

from pipeline.ingest.backlink_citations import run_backlink

ROOT = Path(__file__).resolve().parents[2]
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


def _run_alembic_upgrade(url: str) -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", TARGET_REV],
        cwd=ROOT,
        env={**os.environ, "DATABASE_URL": url},
        capture_output=True,
        text=True,
        check=True,
    )


@pytest.fixture(scope="module")
def pg_url():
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
        "POSTGRES_DB=backlink_test",
        "-e",
        f"POSTGRES_PASSWORD={password}",
        "house-safety-kb-db",
    )
    try:
        _wait_pg_ready(cid)
        port = _docker("port", cid, "5432/tcp").removeprefix("127.0.0.1:")
        url = f"postgresql+psycopg://postgres:{password}@127.0.0.1:{port}/backlink_test"
        _run_alembic_upgrade(url)
        yield url
    finally:
        _docker("rm", "-f", cid)


def _seed_test_fixture(url: str) -> None:
    eng = create_engine(url, future=True)
    try:
        with eng.begin() as conn:
            # Standards
            conn.execute(
                text(
                    """
                    INSERT INTO standards (standard_id, code, name) VALUES
                        ('JJF_2010_272', '京建发〔2010〕272号', '北京市住宅专项维修资金使用审核标准'),
                        ('DB11_637', 'DB11/T 637', '房屋结构综合安全性鉴定标准'),
                        ('GB55021', 'GB 55021', '既有建筑鉴定与加固通用规范'),
                        ('GB50023', 'GB 50023', '建筑抗震鉴定标准'),
                        ('GB50205', 'GB 50205', '钢结构工程施工质量验收标准'),
                        ('GB50010', 'GB 50010', '混凝土结构设计规范'),
                        ('T_CECS252', 'T/CECS 252', '火灾后工程结构鉴定标准'),
                        ('JGJ_T384', 'JGJ/T 384', '钻芯法检测混凝土强度技术规程')
                    """
                )
            )
            # Editions:
            # - JJF_2010_272, DB11/T 637-2024, GB 55021-2021 have clauses/tables
            # - GB 50023-2009 has pdf_path (scan waiting for OCR) but 0 clauses/tables -> edition_missing
            # - CECS 252-2009 has pdf_path=NULL and 0 clauses/tables -> edition_missing
            conn.execute(
                text(
                    """
                    INSERT INTO standard_edition (edition_id, standard_id, version, status, pdf_path) VALUES
                        ('京建发〔2010〕272号', 'JJF_2010_272', '2010', '现行', 'data/standards/pdfs/272.pdf'),
                        ('DB11/T 637-2024', 'DB11_637', '2024', '现行', 'data/standards/pdfs/637_2024.pdf'),
                        ('GB 55021-2021', 'GB55021', '2021', '现行', 'data/standards/pdfs/55021.pdf'),
                        ('GB 50023-2009', 'GB50023', '2009', '现行', 'data/standards/pdfs/50023_scan.pdf'),
                        ('GB 50205-2020', 'GB50205', '2020', '现行', 'data/standards/pdfs/50205.pdf'),
                        ('GB 50010-2010', 'GB50010', '2010', '现行', 'data/standards/pdfs/50010.pdf'),
                        ('CECS 252-2009', 'T_CECS252', '2009', '废止', NULL),
                        ('JGJ/T 384-2016', 'JGJ_T384', '2016', '现行', 'data/standards/pdfs/384.pdf')
                    """
                )
            )
            # Aliases (including yearless unambiguous, space/no-space, old title)
            conn.execute(
                text(
                    """
                    INSERT INTO standard_aliases (alias, standard_id, edition_id) VALUES
                        ('京建发〔2010〕272号', 'JJF_2010_272', '京建发〔2010〕272号'),
                        ('北京市住宅专项维修资金使用审核标准', 'JJF_2010_272', '京建发〔2010〕272号'),
                        ('DB11/T 637-2024', 'DB11_637', 'DB11/T 637-2024'),
                        ('DB11/T637-2024', 'DB11_637', 'DB11/T 637-2024'),
                        ('房屋结构综合安全性鉴定标准', 'DB11_637', NULL),
                        ('既有通规', 'GB55021', 'GB 55021-2021'),
                        ('GB 55021-2021', 'GB55021', 'GB 55021-2021'),
                        ('GB 50023-2009', 'GB50023', 'GB 50023-2009'),
                        ('建筑抗震鉴定标准', 'GB50023', 'GB 50023-2009'),
                        ('GB 50205-2020', 'GB50205', 'GB 50205-2020'),
                        ('钢结构工程施工质量验收规范', 'GB50205', NULL),
                        ('GB 50010-2010', 'GB50010', 'GB 50010-2010'),
                        ('CECS 252-2009', 'T_CECS252', 'CECS 252-2009'),
                        ('JGJ/T 384-2016', 'JGJ_T384', 'JGJ/T 384-2016'),
                        ('999999', 'DB11_637', 'DB11/T 637-2024')
                    """
                )
            )
            # Ingested clauses & tables for 3 editions
            conn.execute(
                text(
                    """
                    INSERT INTO clauses (clause_id, edition_id, clause_no, parent_id, text) VALUES
                        ('JJF_2010_272:4.5.1', '京建发〔2010〕272号', '4.5.1', '4', '外墙饰面砖空鼓开裂'),
                        ('JJF_2010_272:4.5.3', '京建发〔2010〕272号', '4.5.3', '4', '外墙饰面砖脱落'),
                        ('DB11/T 637-2024::正文::4.5.1', 'DB11/T 637-2024', '4.5.1', '4.5', '结构构件外观质量检查'),
                        ('DB11/T 637-2024::正文::11.2.9', 'DB11/T 637-2024', '11.2.9', '11.2', '综合安全性评定'),
                        ('GB 55021-2021::正文::3.1.2', 'GB 55021-2021', '3.1.2', '3.1', '既有建筑鉴定要求')
                    """
                )
            )
            conn.execute(
                text(
                    """
                    INSERT INTO clause_tables (table_id, edition_id, parent_clause_no, table_no, title, markdown) VALUES
                        ('DB11/T 637-2024::正文::3.2.4::18', 'DB11/T 637-2024', '3.2.4', '3.2.4', '检测抽样表', '|a|b|\n|---|---|')
                    """
                )
            )

            batch_id = conn.scalar(
                text(
                    """
                    INSERT INTO import_batch (source_namespace, source_file, source_sha256, status)
                    VALUES ('test_ns', 'test.xlsx', :sha, 'governed')
                    RETURNING batch_id
                    """
                ),
                {"sha": "a" * 64},
            )

            def _make_payload(ah: str | None = None, ad: str | None = None, ag: str | None = None, c: str | None = None) -> str:
                return json.dumps(
                    [
                        {"col_idx": 3, "col_letter": "C", "header": "处理建议结论", "value": c},
                        {"col_idx": 30, "col_letter": "AD", "header": "鉴定结论-现场检查检测情况及主要损坏", "value": ad},
                        {"col_idx": 33, "col_letter": "AG", "header": "鉴定结论-鉴定结论解释", "value": ag},
                        {"col_idx": 34, "col_letter": "AH", "header": "鉴定结论-验算评级结果", "value": ah},
                    ],
                    ensure_ascii=False,
                )

            cases = [
                # insp_1: Step A alias backfill (unmapped/missing/editionless/collision) + single-bound matched clauses/sections/tables
                (
                    "insp_1",
                    "raw_1",
                    1,
                    _make_payload(
                        ah="依据《北京市住宅专项维修资金使用审核标准》（京建发【2010】272号）第4.5.1条及第4.5.3条。",
                        ad="详见报告第4.1节，现场未见明显沉降。",
                        ag="依据DB11/T 637-2024第4.5节、表3.2.4及第99.9.9条进行评定。",
                        c="建议按DB11/T 637-2024第11.2.9条执行。",
                    ),
                ),
                # insp_2: Multi-bound (>=2) without sentence anchor -> ambiguous; with anchor -> matched
                (
                    "insp_2",
                    "raw_2",
                    2,
                    _make_payload(
                        ah="第4.5.1条不满足要求。依据《房屋结构综合安全性鉴定标准》DB11/T 637-2024第11.2.9条评定。",
                    ),
                ),
                # insp_3: Bound to scan edition (GB 50023-2009 has pdf_path!=NULL, 0 clauses -> clause_not_in_db)
                #       + fileless edition (CECS 252-2009 has pdf_path=NULL -> edition_missing)
                #       + unknown standard anchor (-> edition_missing with edition_id=None)
                (
                    "insp_3",
                    "raw_3",
                    3,
                    _make_payload(
                        ah=(
                            "依据《建筑抗震鉴定标准》GB 50023-2009第5.2.1条评定。"
                            "另参照CECS 252-2009第4.1.1条及《未知测试规程》XY 9999-2025第1.1条。"
                        ),
                    ),
                ),
                # insp_4: 'missing' row gets backfilled to GB 50205-2020 (pdf_path!=NULL, 0 clauses -> clause_not_in_db)
                (
                    "insp_4",
                    "raw_4",
                    4,
                    _make_payload(
                        ag="参照第3.1.2条执行。",
                    ),
                ),
                # insp_5: 0 bound editions and no anchor in text -> edition_missing (edition_id IS NULL)
                (
                    "insp_5",
                    "raw_5",
                    5,
                    _make_payload(
                        ag="参照第3.1.2条执行。",
                    ),
                ),
            ]
            for insp_id, raw_id, row_no, payload_json in cases:
                conn.execute(
                    text(
                        """
                        INSERT INTO raw_rows (raw_id, batch_id, sheet, row_no, payload, reconcile_status)
                        VALUES (:rid, :bid, 'Sheet1', :rno, CAST(:payload AS jsonb), 'linked')
                        """
                    ),
                    {"rid": raw_id, "bid": batch_id, "rno": row_no, "payload": payload_json},
                )
                conn.execute(
                    text(
                        """
                        INSERT INTO inspections (inspection_id, batch_id, source_namespace, source_record_id, raw_id)
                        VALUES (:iid, :bid, 'test_ns', :iid, :rid)
                        """
                    ),
                    {"iid": insp_id, "bid": batch_id, "rid": raw_id},
                )

            # Seed inspection_standards:
            # - insp_1 has:
            #   * 1 already-mapped 京建发〔2010〕272号
            #   * several unmapped rows to backfill (50205, 50010, CECS252:2009, JGJ T384-2016, 999999)
            #   * 1 missing row (GB 50205-2020)
            #   * 1 mapped editionless row (《既有通规》 -> GB 55021-2021)
            #   * 1 unmapped collision row ('GB 50205-2020') colliding with an already-mapped ('GB50205', 'GB 50205-2020')
            #   * 2 noise/unknown unmapped rows ('其他', '《实施规定》')
            conn.execute(
                text(
                    """
                    INSERT INTO inspection_standards
                        (inspection_id, standard_id, edition_id, role, raw_segment, mapping_status, mapping_version)
                    VALUES
                        ('insp_1', 'JJF_2010_272', '京建发〔2010〕272号', 'primary', '《北京市住宅专项维修资金使用审核标准》京建发〔2010〕272号', 'mapped', 'wave01-v1'),
                        ('insp_1', NULL, NULL, 'supporting', '《钢结构工程施工质量验收规范》GB 50205-2020', 'unmapped', 'wave01-v1'),
                        ('insp_1', NULL, NULL, 'supporting', '《混凝土结构设计规范》GB 50010-2010（2015年版）', 'unmapped', 'wave01-v1'),
                        ('insp_1', NULL, NULL, 'supporting', '《火灾后建筑结构鉴定标准》CECS252:2009', 'unmapped', 'wave01-v1'),
                        ('insp_1', NULL, NULL, 'supporting', 'JGJ T384-2016。', 'unmapped', 'wave01-v1'),
                        ('insp_1', NULL, NULL, 'supporting', '999999', 'unmapped', 'wave01-v1'),
                        ('insp_1', NULL, NULL, 'supporting', 'GB 50205-2020', 'unmapped', 'wave01-v1'),
                        ('insp_1', 'GB50205', NULL, 'supporting', 'GB 50205-2020', 'mapped', 'wave01-v1'),
                        ('insp_1', 'GB55021', NULL, 'supporting', '《既有通规》', 'mapped', 'wave01-v1'),
                        ('insp_1', NULL, NULL, 'supporting', '（GB 50205-2020）', 'unmapped', 'wave01-v1'),
                        ('insp_1', NULL, NULL, 'supporting', '其他', 'unmapped', 'wave01-v1'),
                        ('insp_1', NULL, NULL, 'supporting', '《实施规定》', 'unmapped', 'wave01-v1'),
                        ('insp_2', 'DB11_637', 'DB11/T 637-2024', 'primary', 'DB11/T 637-2024', 'mapped', 'wave01-v1'),
                        ('insp_2', 'GB55021', 'GB 55021-2021', 'supporting', 'GB 55021-2021', 'mapped', 'wave01-v1'),
                        ('insp_3', 'GB50023', 'GB 50023-2009', 'primary', 'GB 50023-2009', 'mapped', 'wave01-v1'),
                        ('insp_4', NULL, NULL, 'primary', '《实施规定》', 'unmapped', 'wave01-v1'),
                        ('insp_4', NULL, NULL, 'supporting', 'GB 50205-2020', 'missing', 'wave01-v1'),
                        ('insp_5', NULL, NULL, 'primary', '《实施规定》', 'unmapped', 'wave01-v1')
                    """
                )
            )
    finally:
        eng.dispose()


def test_backlink_alias_backfill_match_statuses_and_idempotence(pg_url: str) -> None:
    _seed_test_fixture(pg_url)
    eng = create_engine(pg_url, future=True)
    try:
        # 1. Dry-run makes zero DB mutations
        dry_res = run_backlink(dry_run=True, engine=eng, extractor_version="v2.0.0-test")
        assert dry_res.dry_run is True
        assert dry_res.inspections_scanned == 5
        assert dry_res.standards_rows_updated == 9
        assert dry_res.standards_rows_deduped == 1
        assert dry_res.citations_upserted == 0
        assert dry_res.citations_deleted == 0
        with eng.connect() as conn:
            assert conn.scalar(text("SELECT COUNT(*) FROM inspection_clause_citations")) == 0
            assert (
                conn.scalar(
                    text("SELECT COUNT(*) FROM inspection_standards WHERE mapping_status = 'unmapped'")
                )
                == 11
            )

        # 2. First real run: Step A backfills aliases & dedupes collision; Step B writes citations
        res1 = run_backlink(dry_run=False, engine=eng, extractor_version="v2.0.0-test")
        assert res1.dry_run is False
        assert res1.standards_rows_updated == 9
        assert res1.standards_rows_deduped == 1
        assert res1.standards_rows_still_unmapped == 4  # '其他' + 3 x '《实施规定》'
        assert res1.citations_upserted > 0
        assert res1.citations_deleted == 0

        with eng.connect() as conn:
            # Verify Step A results
            insp1_rows = conn.execute(
                text(
                    """
                    SELECT raw_segment, standard_id, edition_id, mapping_status
                    FROM inspection_standards
                    WHERE inspection_id = 'insp_1'
                    ORDER BY raw_segment, id
                    """
                )
            ).mappings().all()
            by_seg = {}
            for r in insp1_rows:
                by_seg.setdefault(r["raw_segment"], []).append(dict(r))

            assert by_seg["《钢结构工程施工质量验收规范》GB 50205-2020"][0]["standard_id"] == "GB50205"
            assert by_seg["《钢结构工程施工质量验收规范》GB 50205-2020"][0]["edition_id"] == "GB 50205-2020"
            assert by_seg["《混凝土结构设计规范》GB 50010-2010（2015年版）"][0]["edition_id"] == "GB 50010-2010"
            assert by_seg["《火灾后建筑结构鉴定标准》CECS252:2009"][0]["edition_id"] == "CECS 252-2009"
            assert by_seg["JGJ T384-2016。"][0]["edition_id"] == "JGJ/T 384-2016"
            assert by_seg["999999"][0]["edition_id"] == "DB11/T 637-2024"
            assert by_seg["《既有通规》"][0]["edition_id"] == "GB 55021-2021"
            assert by_seg["（GB 50205-2020）"][0]["edition_id"] == "GB 50205-2020"
            assert by_seg["（GB 50205-2020）"][0]["mapping_status"] == "mapped"
            # Collision row was deduplicated into 1 surviving mapped row with backfilled edition_id
            assert len(by_seg["GB 50205-2020"]) == 1
            assert by_seg["GB 50205-2020"][0]["edition_id"] == "GB 50205-2020"
            assert by_seg["GB 50205-2020"][0]["mapping_status"] == "mapped"
            # Noise remains unmapped
            assert by_seg["其他"][0]["mapping_status"] == "unmapped"
            assert by_seg["《实施规定》"][0]["mapping_status"] == "unmapped"

            # Verify Step B results across all 4 match_status values + all 4 columns
            cit_rows = conn.execute(
                text(
                    """
                    SELECT inspection_id, source_column, edition_id, clause_no, table_no, cite_kind, match_status
                    FROM inspection_clause_citations
                    ORDER BY inspection_id, source_column, cite_kind, clause_no NULLS LAST, table_no NULLS LAST
                    """
                )
            ).mappings().all()

            statuses = {r["match_status"] for r in cit_rows}
            assert statuses == {"matched", "ambiguous", "edition_missing", "clause_not_in_db"}

            # Report-internal reference '详见报告第4.1节' must NOT appear
            assert not any(
                r["inspection_id"] == "insp_1" and r["clause_no"] == "4.1"
                for r in cit_rows
            )

            def _find(insp_id: str, **kw):
                return [
                    r
                    for r in cit_rows
                    if r["inspection_id"] == insp_id and all(r[k] == v for k, v in kw.items())
                ]

            # matched: clause (272 + DB11/T 637-2024), section (4.5), table (3.2.4)
            assert _find("insp_1", source_column="鉴定结论-验算评级结果", clause_no="4.5.1", match_status="matched")
            assert _find("insp_1", source_column="鉴定结论-验算评级结果", clause_no="4.5.3", match_status="matched")
            assert _find(
                "insp_1",
                source_column="鉴定结论-鉴定结论解释",
                edition_id="DB11/T 637-2024",
                clause_no="4.5",
                cite_kind="section",
                match_status="matched",
            )
            assert _find(
                "insp_1",
                source_column="鉴定结论-鉴定结论解释",
                edition_id="DB11/T 637-2024",
                table_no="3.2.4",
                cite_kind="table",
                match_status="matched",
            )
            assert _find(
                "insp_1",
                source_column="处理建议结论",
                edition_id="DB11/T 637-2024",
                clause_no="11.2.9",
                cite_kind="clause",
                match_status="matched",
            )

            # clause_not_in_db: 99.9.9 in insp_1 (anchored to DB11/T 637-2024 which has clauses, 99.9.9 absent)
            assert _find(
                "insp_1",
                source_column="鉴定结论-鉴定结论解释",
                edition_id="DB11/T 637-2024",
                clause_no="99.9.9",
                match_status="clause_not_in_db",
            )

            # insp_4: 'missing' row was backfilled to GB 50205-2020 (pdf_path!=NULL, 0 clauses -> clause_not_in_db)
            assert _find(
                "insp_4",
                source_column="鉴定结论-鉴定结论解释",
                edition_id="GB 50205-2020",
                clause_no="3.1.2",
                match_status="clause_not_in_db",
            )
            # insp_5: 0 bound editions & no anchor -> edition_missing (edition_id=None)
            assert _find(
                "insp_5",
                source_column="鉴定结论-鉴定结论解释",
                edition_id=None,
                clause_no="3.1.2",
                match_status="edition_missing",
            )

            # insp_2: 2 bound standards -> unanchored 4.5.1 is ambiguous; anchored 11.2.9 is matched
            assert _find("insp_2", clause_no="4.5.1", edition_id=None, match_status="ambiguous")
            assert _find("insp_2", clause_no="11.2.9", edition_id="DB11/T 637-2024", match_status="matched")

            # insp_3: scan edition GB 50023-2009 has pdf_path!=NULL and 0 clauses -> clause_not_in_db
            assert _find("insp_3", clause_no="5.2.1", edition_id="GB 50023-2009", match_status="clause_not_in_db")
            # fileless edition CECS 252-2009 (pdf_path IS NULL) -> edition_missing (with edition_id set!)
            assert _find("insp_3", clause_no="4.1.1", edition_id="CECS 252-2009", match_status="edition_missing")
            # unknown standard anchor -> edition_missing (edition_id=None)
            assert _find("insp_3", clause_no="1.1", edition_id=None, match_status="edition_missing")

            count_after_run1 = conn.scalar(text("SELECT COUNT(*) FROM inspection_clause_citations"))
            breakdown_run1 = dict(
                conn.execute(
                    text("SELECT match_status, COUNT(*) FROM inspection_clause_citations GROUP BY 1")
                ).all()
            )

        # 3. Second run must be 100% idempotent (0 row growth, 0 upserts/deletes, identical counts)
        res2 = run_backlink(dry_run=False, engine=eng, extractor_version="v2.0.0-test")
        assert res2.standards_rows_updated == 0
        assert res2.standards_rows_deduped == 0
        assert res2.citations_upserted == 0
        assert res2.citations_deleted == 0
        assert res2.match_status_counts == res1.match_status_counts

        with eng.connect() as conn:
            count_after_run2 = conn.scalar(text("SELECT COUNT(*) FROM inspection_clause_citations"))
            breakdown_run2 = dict(
                conn.execute(
                    text("SELECT match_status, COUNT(*) FROM inspection_clause_citations GROUP BY 1")
                ).all()
            )
        assert count_after_run2 == count_after_run1
        assert breakdown_run2 == breakdown_run1

        # 4. Simulate OCR later ingesting GB 50023-2009 5.2.1 -> rerun updates match_status without row growth
        with eng.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO clauses (clause_id, edition_id, clause_no, parent_id, text)
                    VALUES ('GB 50023-2009::正文::5.2.1', 'GB 50023-2009', '5.2.1', '5.2', '抗震鉴定条款')
                    """
                )
            )
        res_ocr = run_backlink(dry_run=False, engine=eng, extractor_version="v2.0.0-test")
        assert res_ocr.citations_upserted == 1
        assert res_ocr.citations_deleted == 0
        with eng.connect() as conn:
            assert conn.scalar(text("SELECT COUNT(*) FROM inspection_clause_citations")) == count_after_run1
            status_521 = conn.scalar(
                text(
                    """
                    SELECT match_status FROM inspection_clause_citations
                    WHERE inspection_id = 'insp_3' AND edition_id = 'GB 50023-2009' AND clause_no = '5.2.1'
                    """
                )
            )
            assert status_521 == "matched"

        # 5. Stale citation cleanup when source cell changes (including dropping to 0 citations)
        #    and extractor_version changes
        with eng.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE raw_rows
                    SET payload = CAST(:payload AS jsonb)
                    WHERE raw_id = 'raw_5'
                    """
                ),
                {
                    "payload": json.dumps(
                        [
                            {
                                "col_idx": 33,
                                "col_letter": "AG",
                                "header": "鉴定结论-鉴定结论解释",
                                "value": "现场无补充说明。",
                            }
                        ],
                        ensure_ascii=False,
                    )
                },
            )
            conn.execute(
                text(
                    """
                    UPDATE raw_rows
                    SET payload = CAST(:payload AS jsonb)
                    WHERE raw_id = 'raw_2'
                    """
                ),
                {
                    "payload": json.dumps(
                        [
                            {
                                "col_idx": 34,
                                "col_letter": "AH",
                                "header": "鉴定结论-验算评级结果",
                                "value": "依据《房屋结构综合安全性鉴定标准》DB11/T 637-2024第11.2.9条评定。",
                            }
                        ],
                        ensure_ascii=False,
                    )
                },
            )
        res_stale = run_backlink(dry_run=False, engine=eng, extractor_version="v2.0.1-test")
        assert res_stale.citations_deleted == 2  # raw_5's 3.1.2 + raw_2's 4.5.1
        with eng.connect() as conn:
            assert (
                conn.scalar(
                    text("SELECT COUNT(*) FROM inspection_clause_citations WHERE inspection_id = 'insp_5'")
                )
                == 0
            )
            insp2_cits = conn.execute(
                text(
                    """
                    SELECT clause_no, extractor_version
                    FROM inspection_clause_citations
                    WHERE inspection_id = 'insp_2'
                    """
                )
            ).all()
            assert insp2_cits == [("11.2.9", "v2.0.1-test")]

        # 5. CLI invocation works cleanly
        cli_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "pipeline.ingest.backlink_citations",
                "--dry-run",
                "--database-url",
                pg_url,
                "--extractor-version",
                "v2.0.0-cli",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        cli_payload = json.loads(cli_proc.stdout)
        assert cli_payload["dry_run"] is True
        assert cli_payload["extractor_version"] == "v2.0.0-cli"
        assert cli_payload["inspections_scanned"] == 5
    finally:
        eng.dispose()


def test_backlink_chinese_clause_appendix_and_collision_order(pg_url: str) -> None:
    eng = create_engine(pg_url, future=True)
    try:
        with eng.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO standards (standard_id, code, name)
                    VALUES ('JSB_110', '建设部令第110号', '住宅室内装饰装修管理办法')
                    ON CONFLICT (standard_id) DO NOTHING
                    """
                )
            )
            conn.execute(
                text(
                    """
                    INSERT INTO standard_edition (edition_id, standard_id, version, status, pdf_path)
                    VALUES ('建设部令第110号', 'JSB_110', '2002', '现行', 'data/standards/pdfs/110.pdf')
                    ON CONFLICT (edition_id) DO NOTHING
                    """
                )
            )
            conn.execute(
                text(
                    """
                    INSERT INTO clauses (clause_id, edition_id, clause_no, parent_id, text) VALUES
                        ('建设部令第110号::正文::第四条', '建设部令第110号', '第四条', '正文', '装饰装修规定'),
                        ('DB11/T 637-2024::附录::A.0.1', 'DB11/T 637-2024', 'A.0.1', 'A', '附录A条款')
                    ON CONFLICT (edition_id, clause_no, text_part) DO NOTHING
                    """
                )
            )
            batch_id = conn.scalar(
                text(
                    """
                    INSERT INTO import_batch (source_namespace, source_file, source_sha256, status)
                    VALUES ('test_ns2', 'test2.xlsx', :sha, 'governed')
                    RETURNING batch_id
                    """
                ),
                {"sha": "b" * 64},
            )
            payload_json = json.dumps(
                [
                    {
                        "col_idx": 34,
                        "col_letter": "AH",
                        "header": "鉴定结论-验算评级结果",
                        "value": "依据建设部令第110号第四条执行；另按DB11/T 637-2024附录A及附录A.0.1核查。",
                    }
                ],
                ensure_ascii=False,
            )
            conn.execute(
                text(
                    """
                    INSERT INTO raw_rows (raw_id, batch_id, sheet, row_no, payload, reconcile_status)
                    VALUES ('raw_6', :bid, 'Sheet1', 1, CAST(:payload AS jsonb), 'linked')
                    """
                ),
                {"bid": batch_id, "payload": payload_json},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO inspections (inspection_id, batch_id, source_namespace, source_record_id, raw_id)
                    VALUES ('insp_6', :bid, 'test_ns2', 'insp_6', 'raw_6')
                    """
                ),
                {"bid": batch_id},
            )
            # Reverse collision order: mapped row has lower id than unmapped row
            conn.execute(
                text(
                    """
                    INSERT INTO inspection_standards
                        (inspection_id, standard_id, edition_id, role, raw_segment, mapping_status, mapping_version)
                    VALUES
                        ('insp_6', 'JSB_110', '建设部令第110号', 'primary', '建设部令第110号', 'mapped', 'wave01-v1'),
                        ('insp_6', NULL, NULL, 'supporting', '建设部令第110号', 'unmapped', 'wave01-v1')
                    """
                )
            )

        res = run_backlink(dry_run=False, engine=eng, extractor_version="v2.0.0-test")
        assert res.standards_rows_deduped == 1

        with eng.connect() as conn:
            cnt_std = conn.scalar(
                text("SELECT COUNT(*) FROM inspection_standards WHERE inspection_id = 'insp_6'")
            )
            assert cnt_std == 1
            rows = conn.execute(
                text(
                    """
                    SELECT edition_id, clause_no, cite_kind, match_status
                    FROM inspection_clause_citations
                    WHERE inspection_id = 'insp_6'
                    ORDER BY edition_id, clause_no
                    """
                )
            ).mappings().all()
            by_key = {(r["edition_id"], r["clause_no"]): r["match_status"] for r in rows}
            assert by_key[("建设部令第110号", "第四条")] == "matched"
            assert by_key[("DB11/T 637-2024", "附录A")] == "matched"
            assert by_key[("DB11/T 637-2024", "A.0.1")] == "matched"
    finally:
        eng.dispose()

"""Unit tests for Wave-01 Excel loading and 4-step building identity reconciliation."""

from __future__ import annotations

import os
import uuid
from datetime import date
from pathlib import Path
from typing import Any, Iterator

import openpyxl
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text

from pipeline.ingest.db import REPO_ROOT, get_database_url
from pipeline.ingest.excel import PayloadAccessor
from pipeline.ingest.loader import load_excel, preflight_excel
from pipeline.ingest.reconciler import reconcile_batch

# Exact 78 headers from data/data_small.xlsx (including duplicate BK & BM)
HEADERS_78 = [
    "id", "幢id", "处理建议结论", "处理建议", "处理建议名称", "创建时间戳",
    "房屋安全鉴定依据", "房屋安全鉴定依据名称", "房屋层数", "房屋鉴定面积",
    "房屋检测日期", "房屋鉴定类型", "房屋鉴定类型名称", "房屋结构类型",
    "房屋结构类型名称", "房屋建造年代", "房屋建筑类别", "房屋建筑类别名称",
    "房屋建筑面积", "房屋抗震鉴定依据", "房屋抗震设计设防类别",
    "房屋抗震设计设防类别名称", "房屋历史状况", "房屋设计使用年限",
    "房屋实际使用性质", "房屋实际使用性质名称", "房屋设计用途",
    "房屋抗震设计设防烈度", "房屋抗震设计设防烈度名称",
    "鉴定结论-现场检查检测情况及主要损坏", "鉴定结论-鉴定结论",
    "鉴定结论-鉴定结论名称", "鉴定结论-鉴定结论解释",
    "鉴定结论-验算评级结果", "鉴定类型", "项目类型", "项目类型名称",
    "使用状态", "唯一标记code", "房屋属性", "质量保修期限", "消防防雷系统",
    "外墙表层", "图纸资料现场测绘", "图纸资料委托方提供", "建委用户的id",
    "房屋抗震现行设防烈度名称", "房屋抗震现行设防烈度", "屋面形式",
    "房屋建筑设备种类", "房屋抗震现行设防类别名称", "房屋抗震现行设防类别",
    "抗震设计依据名称", "抗震设计依据", "房屋地质情况名称", "房屋地质情况",
    "工程项目范围", "备注", "机构编码", "房屋安全鉴定结论名称",
    "鉴定结论-鉴定结论解释1", "鉴定结论-鉴定结论解释2",
    "房屋综合安全鉴定名称", "房屋安全鉴定结论", "房屋综合安全鉴定名称",
    "评估范围和内容", "退回日期", "危房鉴定结论", "危房备注",
    "危房鉴定结论名称", "房屋检测日期结束日期", "危房产权类别",
    "危房产权类别名称", "危房使用性质", "危房使用性质名称", "gettime",
    "x_coordbj2", "y_coordbj2",
]


def _make_row(
    rec_id: str | None,
    zhuang_id: str | None,
    *,
    unique_code: str | None = None,
    structure_name: str | None = None,
    structure_code: str | None = None,
    build_year: str | None = None,
    floors: str | None = None,
    detection_date: date | None = None,
    org_code: str | None = "01029",
    appraisal_name: str | None = "安全评估",
    project_type: str | None = "专项维修",
    basis_name: str | None = "《北京市住宅专项维修资金使用审核标准》(京建发【2010】272号)",
    conclusion_name: str | None = "符合维修条件",
    conclusion_code: str | None = "114100100100",
    safety_name: str | None = None,
    safety_code: str | None = None,
    bk_val: str | None = None,
    bm_val: str | None = None,
    damage_desc: str | None = "外墙饰面砖局部脱落",
    suggestion: str | None = "建议修复。",
) -> list[Any]:
    row: list[Any] = [None] * 78
    row[0] = rec_id
    row[1] = zhuang_id
    row[2] = suggestion
    row[7] = basis_name
    row[8] = floors
    row[10] = detection_date
    row[12] = appraisal_name
    row[13] = structure_code
    row[14] = structure_name
    row[15] = build_year
    row[29] = damage_desc
    row[30] = conclusion_code
    row[31] = conclusion_name
    row[36] = project_type
    row[38] = unique_code
    row[58] = org_code
    row[59] = safety_name
    row[62] = bk_val
    row[63] = safety_code
    row[64] = bm_val
    return row


def write_test_xlsx(path: Path, rows: list[list[Any]], sheet_name: str = "Sheet1") -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name
    ws.append(HEADERS_78)
    for r in rows:
        ws.append(r)
    wb.save(path)
    wb.close()
    return path


def _create_isolated_schema_engine() -> tuple[Engine, str]:
    base_url = get_database_url()
    schema_name = f"test_wave01_{uuid.uuid4().hex[:12]}"
    admin_engine = create_engine(base_url, isolation_level="AUTOCOMMIT")
    with admin_engine.connect() as conn:
        conn.execute(text(f"CREATE SCHEMA {schema_name}"))
    admin_engine.dispose()

    sep = "&" if "?" in base_url else "?"
    scoped_url = f"{base_url}{sep}options=--search_path={schema_name}"
    old_db_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = scoped_url
    try:
        cfg = Config(str(REPO_ROOT / "alembic.ini"))
        command.upgrade(cfg, "head")
    finally:
        if old_db_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = old_db_url

    eng = create_engine(scoped_url, future=True)
    return eng, schema_name


def _drop_isolated_schema(eng: Engine, schema_name: str) -> None:
    eng.dispose()
    admin_engine = create_engine(get_database_url(), isolation_level="AUTOCOMMIT")
    with admin_engine.connect() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {schema_name} CASCADE"))
    admin_engine.dispose()


@pytest.fixture()
def pg_engine() -> Iterator[Engine]:
    eng, schema = _create_isolated_schema_engine()
    try:
        yield eng
    finally:
        _drop_isolated_schema(eng, schema)


def test_bk_bm_preservation_and_idempotent_rerun(pg_engine: Engine, tmp_path: Path) -> None:
    xlsx = write_test_xlsx(
        tmp_path / "bk_bm.xlsx",
        [
            _make_row(
                "rec-1",
                "Z-100",
                unique_code="UC-100",
                bk_val="Ceu级",
                bm_val="10910072",
                detection_date=date(2024, 5, 10),
            )
        ],
    )
    pf = preflight_excel(xlsx)
    assert pf.col_count == 78
    assert pf.row_count == 1
    assert "房屋综合安全鉴定名称" in pf.duplicate_headers
    assert [c["col_letter"] for c in pf.duplicate_headers["房屋综合安全鉴定名称"]] == ["BK", "BM"]

    res1 = load_excel(xlsx, source_namespace="unit", engine=pg_engine)
    assert res1.inserted_rows == 1
    assert res1.already_loaded is False

    # Verify BK (63) & BM (65) are preserved separately in raw_rows.payload
    with pg_engine.connect() as conn:
        payload = conn.execute(
            text("SELECT payload FROM raw_rows WHERE batch_id = :bid"),
            {"bid": res1.batch_id},
        ).scalar_one()
    acc = PayloadAccessor(payload)
    assert len(payload) == 78
    assert acc.get_field(header="房屋综合安全鉴定名称", col_letter="BK") == "Ceu级"
    assert acc.get_field(header="房屋综合安全鉴定名称", col_letter="BM") == "10910072"

    # Re-run load with identical file + namespace -> idempotent
    res2 = load_excel(xlsx, source_namespace="unit", engine=pg_engine)
    assert res2.batch_id == res1.batch_id
    assert res2.inserted_rows == 0
    assert res2.already_loaded is True

    # Reconcile twice -> zero duplicate buildings/inspections/revisions
    rec1 = reconcile_batch(res1.batch_id, engine=pg_engine)
    assert rec1.linked_count == 1
    assert rec1.buildings_created == 1
    assert rec1.inspections_created == 1

    rec2 = reconcile_batch(res1.batch_id, engine=pg_engine)
    assert rec2.processed_rows == 0
    assert rec2.buildings_created == 0
    assert rec2.inspections_created == 0


def test_null_code_backfill_and_reverse_order_attachment(
    pg_engine: Engine, tmp_path: Path
) -> None:
    # Batch 1: (A, NULL) arrives first
    xlsx1 = write_test_xlsx(
        tmp_path / "b1.xlsx",
        [
            _make_row(
                "r-null-first",
                "Z-BF",
                unique_code=None,
                structure_name="砖混结构",
                build_year="1995年",
                floors=None,
                detection_date=date(2020, 1, 15),
            ),
            # Reverse order: (B, X) arrives before (B, NULL)
            _make_row(
                "r-code-first",
                "Z-REV",
                unique_code="UC-REV-1",
                structure_name="钢筋混凝土结构",
                build_year="2008",
                floors="18",
                detection_date=date(2021, 3, 10),
            ),
        ],
    )
    l1 = load_excel(xlsx1, source_namespace="ns1", engine=pg_engine)
    r1 = reconcile_batch(l1.batch_id, engine=pg_engine)
    assert r1.linked_count == 2
    assert r1.buildings_created == 2

    # Batch 2: (A, X) backfills (A, NULL) in-place; (B, NULL) attaches to (B, X)
    xlsx2 = write_test_xlsx(
        tmp_path / "b2.xlsx",
        [
            _make_row(
                "r-backfill-code",
                "Z-BF",
                unique_code="UC-BF-1",
                structure_name="砖混结构",
                build_year=None,
                floors="6",
                detection_date=date(2022, 6, 1),
            ),
            _make_row(
                "r-null-second",
                "Z-REV",
                unique_code=None,
                structure_name="钢筋混凝土结构",
                build_year="2008年",
                floors="地上18层",
                detection_date=date(2023, 7, 1),
            ),
        ],
    )
    l2 = load_excel(xlsx2, source_namespace="ns1", engine=pg_engine)
    r2 = reconcile_batch(l2.batch_id, engine=pg_engine)
    assert r2.linked_count == 2
    assert r2.buildings_created == 0
    assert r2.buildings_backfilled == 1

    with pg_engine.connect() as conn:
        bf_bldg = conn.execute(
            text("SELECT building_id, unique_code, floors_count FROM buildings WHERE zhuang_id = 'Z-BF'")
        ).mappings().all()
        assert len(bf_bldg) == 1
        assert bf_bldg[0]["unique_code"] == "UC-BF-1"
        assert bf_bldg[0]["floors_count"] == 6

        hist = conn.execute(
            text(
                """
                SELECT field, old_value, value, change_type
                FROM building_attribute_history
                WHERE building_id = :bid AND change_type = 'backfill'
                ORDER BY id ASC
                """
            ),
            {"bid": bf_bldg[0]["building_id"]},
        ).mappings().all()
        assert {(h["field"], h["value"]) for h in hist} == {
            ("unique_code", "UC-BF-1"),
            ("floors_count", "6"),
        }

        rev_insp_bids = conn.execute(
            text(
                """
                SELECT DISTINCT i.building_id
                FROM inspections i
                JOIN buildings b ON b.building_id = i.building_id
                WHERE b.zhuang_id = 'Z-REV'
                """
            )
        ).scalars().all()
        assert len(rev_insp_bids) == 1


def test_multi_null_attr_mismatch_multi_entity_and_exact_conflict(
    pg_engine: Engine, tmp_path: Path
) -> None:
    xlsx = write_test_xlsx(
        tmp_path / "conflicts.xlsx",
        [
            # 1) Multi-null compatible + incompatible
            _make_row("c1", "Z-MN", unique_code=None, structure_name="砖混结构", build_year="1992", floors="5"),
            _make_row("c2", "Z-MN", unique_code=None, structure_name="砖混结构", build_year="1992年", floors="5层"),
            _make_row("c3", "Z-MN", unique_code=None, structure_name="钢筋混凝土结构", build_year="2015", floors="12"),
            # 2) Multi-entity then NULL -> multi_entity pending_review
            _make_row("m1", "Z-ME", unique_code="UC-1", structure_name="砖混结构", build_year="1990", floors="4"),
            _make_row("m2", "Z-ME", unique_code="UC-2", structure_name="砖混结构", build_year="1990", floors="4"),
            _make_row("m3", "Z-ME", unique_code=None, structure_name="砖混结构", build_year="1990", floors="4"),
            # 3) Exact (A, X) with attr mismatch -> reuse building_id, keep master, mark identity_conflict
            _make_row("e1", "Z-EX", unique_code="UC-EX", structure_name="砖混结构", build_year="1998", floors="6"),
            _make_row("e2", "Z-EX", unique_code="UC-EX", structure_name="砖混结构", build_year="2005", floors="6"),
        ],
    )
    loaded = load_excel(xlsx, source_namespace="unit", engine=pg_engine)
    rec = reconcile_batch(loaded.batch_id, engine=pg_engine)

    assert rec.total_rows == 8
    assert rec.linked_count == 5
    assert rec.pending_review_count == 3
    assert rec.rejected_count == 0
    assert rec.linked_count + rec.pending_review_count + rec.rejected_count == 8

    with pg_engine.connect() as conn:
        # Pending review rows (including exact_hit_attr_conflict e2) MUST have building_id IS NULL
        pr_rows = conn.execute(
            text(
                """
                SELECT i.source_record_id, i.building_id, r.reconcile_status, q.conflict_type
                FROM inspections i
                JOIN raw_rows r ON r.raw_id = i.raw_id
                JOIN building_conflict_queue q ON q.id = r.conflict_id
                WHERE r.reconcile_status = 'pending_review'
                ORDER BY i.source_record_id
                """
            )
        ).mappings().all()
        assert [(r["source_record_id"], r["building_id"], r["conflict_type"]) for r in pr_rows] == [
            ("c3", None, "attr_mismatch"),
            ("e2", None, "attr_mismatch"),
            ("m3", None, "multi_entity"),
        ]

        # Exact (A, X) conflict must NOT overwrite master build_year=1998
        ex_bldg = conn.execute(
            text("SELECT build_year, identity_conflict FROM buildings WHERE zhuang_id = 'Z-EX'")
        ).mappings().one()
        assert ex_bldg["build_year"] == 1998
        assert ex_bldg["identity_conflict"] is True


def test_p1_1_namespace_isolation_and_no_cross_ns_merge(
    pg_engine: Engine, tmp_path: Path
) -> None:
    xlsx_a = write_test_xlsx(
        tmp_path / "ns_a.xlsx",
        [
            _make_row(
                "nsa-1",
                "Z-SHARED",
                unique_code="UC-SHARED",
                structure_name="砖混结构",
                build_year="1990",
                floors="5",
            ),
            _make_row(
                "nsa-null",
                "Z-SHARED",
                unique_code=None,
                structure_name="砖混结构",
                build_year="1990",
                floors="5",
            ),
        ],
    )
    xlsx_b = write_test_xlsx(
        tmp_path / "ns_b.xlsx",
        [
            _make_row(
                "nsb-1",
                "Z-SHARED",
                unique_code="UC-SHARED",
                structure_name="钢筋混凝土结构",
                build_year="2020",
                floors="18",
            ),
        ],
    )

    la = load_excel(xlsx_a, source_namespace="ns_a", engine=pg_engine)
    ra = reconcile_batch(la.batch_id, engine=pg_engine)
    assert ra.linked_count == 2
    assert ra.conflicts_created == 0

    lb = load_excel(xlsx_b, source_namespace="ns_b", engine=pg_engine)
    rb = reconcile_batch(lb.batch_id, engine=pg_engine)
    assert rb.linked_count == 1
    assert rb.buildings_created == 1
    assert rb.conflicts_created == 0

    with pg_engine.connect() as conn:
        bldgs = conn.execute(
            text(
                """
                SELECT source_namespace, building_id, build_year, identity_conflict
                FROM buildings
                WHERE zhuang_id = 'Z-SHARED'
                ORDER BY source_namespace
                """
            )
        ).mappings().all()
        assert len(bldgs) == 2
        assert bldgs[0]["source_namespace"] == "ns_a"
        assert bldgs[0]["build_year"] == 1990
        assert bldgs[0]["identity_conflict"] is False
        assert bldgs[1]["source_namespace"] == "ns_b"
        assert bldgs[1]["build_year"] == 2020
        assert bldgs[1]["identity_conflict"] is False
        assert bldgs[0]["building_id"] != bldgs[1]["building_id"]


def test_p2_1_multi_file_provenance_for_unchanged_duplicate_event(
    pg_engine: Engine, tmp_path: Path
) -> None:
    dup_row = _make_row(
        "dup-ev-1",
        "Z-DUP",
        unique_code="UC-DUP",
        structure_name="砖混结构",
        build_year="1998",
        floors="6",
        detection_date=date(2023, 5, 1),
    )
    extra_row = _make_row(
        "extra-ev-2",
        "Z-EXTRA",
        unique_code="UC-EXTRA",
        structure_name="砖混结构",
        build_year="1999",
        floors="5",
        detection_date=date(2023, 6, 1),
    )

    file1 = write_test_xlsx(tmp_path / "file1.xlsx", [dup_row])
    file2 = write_test_xlsx(tmp_path / "file2.xlsx", [dup_row, extra_row])

    l1 = load_excel(file1, source_namespace="legacy", engine=pg_engine)
    r1 = reconcile_batch(l1.batch_id, engine=pg_engine)
    assert r1.inspections_created == 1

    l2 = load_excel(file2, source_namespace="legacy", engine=pg_engine)
    r2 = reconcile_batch(l2.batch_id, engine=pg_engine)
    assert r2.inspections_created == 1  # only extra-ev-2 is new
    assert r2.inspections_updated == 0

    with pg_engine.connect() as conn:
        insp_cnt = conn.execute(
            text("SELECT COUNT(*) FROM inspections WHERE source_record_id = 'dup-ev-1'")
        ).scalar_one()
        rev_cnt = conn.execute(
            text("SELECT COUNT(*) FROM inspection_revision WHERE inspection_id = 'legacy:dup-ev-1'")
        ).scalar_one()
        src_rows = conn.execute(
            text(
                """
                SELECT s.raw_id, s.batch_id, r.row_no, ib.source_file
                FROM inspection_source s
                JOIN raw_rows r ON r.raw_id = s.raw_id
                JOIN import_batch ib ON ib.batch_id = s.batch_id
                WHERE s.inspection_id = 'legacy:dup-ev-1'
                ORDER BY s.batch_id ASC
                """
            )
        ).mappings().all()
        assert insp_cnt == 1
        assert rev_cnt == 1
        assert len(src_rows) == 2
        assert src_rows[0]["raw_id"] != src_rows[1]["raw_id"]
        assert src_rows[0]["source_file"].endswith("file1.xlsx")
        assert src_rows[1]["source_file"].endswith("file2.xlsx")

    # Re-importing file2 adds 0 rows and 0 provenance links
    l2_again = load_excel(file2, source_namespace="legacy", engine=pg_engine)
    assert l2_again.already_loaded is True
    assert l2_again.inserted_rows == 0
    r2_again = reconcile_batch(l2_again.batch_id, engine=pg_engine)
    assert r2_again.processed_rows == 0
    with pg_engine.connect() as conn:
        src_cnt_after = conn.execute(
            text("SELECT COUNT(*) FROM inspection_source WHERE inspection_id = 'legacy:dup-ev-1'")
        ).scalar_one()
        assert src_cnt_after == 2


def test_interrupt_and_resume_consistency(tmp_path: Path) -> None:
    rows = [
        _make_row("i1", "Z-1", unique_code=None, structure_name="砖混结构", build_year="1990", floors="4"),
        _make_row("i2", "Z-1", unique_code="UC-1", structure_name="砖混结构", build_year="1990", floors="4"),
        _make_row("i3", "Z-2", unique_code="UC-2", structure_name="钢结构", build_year="2010", floors="3"),
        _make_row("i4", "Z-2", unique_code=None, structure_name="钢结构", build_year="2010", floors="3"),
        _make_row("i5", "Z-2", unique_code=None, structure_name="砖混结构", build_year="1985", floors="2"),
        _make_row("i6", None, unique_code=None),  # missing zhuang_id -> rejected
    ]
    xlsx = write_test_xlsx(tmp_path / "resume.xlsx", rows)

    eng1, schema1 = _create_isolated_schema_engine()
    eng2, schema2 = _create_isolated_schema_engine()
    try:
        l1 = load_excel(xlsx, source_namespace="res", engine=eng1)
        full = reconcile_batch(l1.batch_id, engine=eng1, chunk_size=2)
        assert full.status == "reconciled"

        l2 = load_excel(xlsx, source_namespace="res", engine=eng2)
        partial = reconcile_batch(l2.batch_id, engine=eng2, chunk_size=2, stop_after_rows=3)
        assert partial.processed_rows == 3
        assert partial.status == "loaded"

        resumed = reconcile_batch(l2.batch_id, engine=eng2, chunk_size=2)
        assert resumed.status == "reconciled"
        assert (resumed.linked_count, resumed.pending_review_count, resumed.rejected_count) == (
            full.linked_count,
            full.pending_review_count,
            full.rejected_count,
        )

        def _snapshot(eng: Engine) -> dict[str, Any]:
            with eng.connect() as c:
                bldgs = c.execute(
                    text(
                        "SELECT zhuang_id, unique_code, structure_type, build_year, floors_count "
                        "FROM buildings ORDER BY building_id"
                    )
                ).all()
                insps = c.execute(
                    text(
                        "SELECT inspection_id, building_id IS NOT NULL AS has_b, org_scope "
                        "FROM inspections ORDER BY inspection_id"
                    )
                ).all()
                raws = c.execute(
                    text(
                        "SELECT row_no, reconcile_status, reconcile_reason "
                        "FROM raw_rows ORDER BY row_no"
                    )
                ).all()
                confs = c.execute(
                    text(
                        "SELECT zhuang_id, unique_code, conflict_type "
                        "FROM building_conflict_queue ORDER BY id"
                    )
                ).all()
                return {
                    "buildings": [tuple(x) for x in bldgs],
                    "inspections": [tuple(x) for x in insps],
                    "raw_rows": [tuple(x) for x in raws],
                    "conflicts": [tuple(x) for x in confs],
                }

        assert _snapshot(eng1) == _snapshot(eng2)
    finally:
        _drop_isolated_schema(eng1, schema1)
        _drop_isolated_schema(eng2, schema2)

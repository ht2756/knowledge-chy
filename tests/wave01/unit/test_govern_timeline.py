"""Unit tests for Wave-01 atomic governance publish, org isolation, and S0 traceability."""

from __future__ import annotations

import json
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
from typer.testing import CliRunner

from pipeline.ingest.cli import app
from pipeline.ingest.db import REPO_ROOT, get_database_url
from pipeline.ingest.governor import govern_batch
from pipeline.ingest.loader import load_excel
from pipeline.ingest.reconciler import reconcile_batch
from pipeline.ingest.timeline_query import query_timeline
from tests.wave01.release_fixture import release_options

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
    row[14] = structure_name
    row[15] = build_year
    row[29] = damage_desc
    row[30] = conclusion_code
    row[31] = conclusion_name
    row[36] = project_type
    row[38] = unique_code
    row[58] = org_code
    row[59] = safety_name
    row[63] = safety_code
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


@pytest.fixture()
def pg_engine_and_url() -> Iterator[tuple[Engine, str]]:
    base_url = get_database_url()
    schema_name = f"test_wave01_gov_{uuid.uuid4().hex[:12]}"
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
    try:
        yield eng, scoped_url
    finally:
        eng.dispose()
        admin_engine = create_engine(base_url, isolation_level="AUTOCOMMIT")
        with admin_engine.connect() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {schema_name} CASCADE"))
        admin_engine.dispose()


def test_atomic_govern_rollback_preserves_previous_published_version(
    pg_engine_and_url: tuple[Engine, str], tmp_path: Path
) -> None:
    eng, _ = pg_engine_and_url
    xlsx = write_test_xlsx(
        tmp_path / "govern.xlsx",
        [
            _make_row(
                "g-rf-1",
                "Z-GOV-1",
                unique_code="UC-G1",
                detection_date=date(2023, 11, 16),
                org_code="01029",
                appraisal_name="安全评估",
                project_type="专项维修",
                basis_name="《北京市住宅专项维修资金使用审核标准》(京建发【2010】272号)",
                conclusion_name="符合维修条件",
                conclusion_code="114100100100",
            ),
            _make_row(
                "g-sf-1",
                "Z-GOV-2",
                unique_code="UC-G2",
                detection_date=None,  # Unknown date MUST stay NULL
                org_code="01029",
                appraisal_name="安全性",
                project_type="日常",
                basis_name="《房屋结构综合安全性鉴定标准》DB11/637-2024",
                conclusion_name="Bsu级",
                conclusion_code="108100101101",
                safety_name="Bsu级",
                safety_code="10910163",
            ),
        ],
    )
    loaded = load_excel(xlsx, source_namespace="gov", engine=eng)
    reconcile_batch(loaded.batch_id, engine=eng)

    opts = release_options(eng, 'gov', 'full', [(xlsx, ['repair_fund', 'safety'])])
    gov_v1 = govern_batch(loaded.batch_id, mapping_version="wave01-v1", engine=eng, **opts)
    assert gov_v1.status == "governed"
    assert gov_v1.mapping_version == "wave01-v1"
    assert gov_v1.timeline_rows_written == 2

    # Simulated failure before commit MUST roll back and preserve wave01-v1
    with pytest.raises(RuntimeError, match="Simulated govern failure"):
        govern_batch(
            loaded.batch_id,
            mapping_version="wave01-v2-failed",
            fail_before_commit=True,
            **opts,
            engine=eng,
        )

    with eng.connect() as conn:
        batch_row = conn.execute(
            text("SELECT status, mapping_version FROM import_batch WHERE batch_id = :bid"),
            {"bid": loaded.batch_id},
        ).mappings().one()
        assert batch_row["status"] == "governed"
        assert batch_row["mapping_version"] == "wave01-v1"

        pub_rows = conn.execute(
            text("SELECT mapping_version, status FROM governance_publish WHERE batch_id = :bid"),
            {"bid": loaded.batch_id},
        ).mappings().all()
        assert [(r["mapping_version"], r["status"]) for r in pub_rows] == [
            ("wave01-v1", "published")
        ]

        tl_rows = conn.execute(
            text(
                """
                SELECT track, detection_date, editions_raw, defect_tags, mapping_version
                FROM published_building_track_timeline
                ORDER BY track
                """
            )
        ).mappings().all()
        assert len(tl_rows) == 2
        sf_row = [r for r in tl_rows if r["track"] == "safety"][0]
        assert sf_row["detection_date"] is None
        assert sf_row["editions_raw"] == ["《房屋结构综合安全性鉴定标准》DB11/637-2024"]
        assert "/T" not in sf_row["editions_raw"][0]
        assert sf_row["defect_tags"] == []
        assert sf_row["mapping_version"] == "wave01-v1"

    # Idempotent rebuild with same mapping_version produces identical keys/content
    gov_v1_again = govern_batch(loaded.batch_id, mapping_version="wave01-v1", engine=eng, **opts)
    assert gov_v1_again.timeline_rows_written == 2
    assert gov_v1_again.published is True


def test_p1_2_below_threshold_trial_preserves_published_timeline(
    pg_engine_and_url: tuple[Engine, str], tmp_path: Path
) -> None:
    eng, scoped_url = pg_engine_and_url
    # Batch 1: valid 100% repair_fund + safety -> published as wave01-v1
    xlsx = write_test_xlsx(
        tmp_path / "p1_2_base.xlsx",
        [
            _make_row(
                "b1-rf",
                "Z-P12-1",
                unique_code="UC-P12-1",
                detection_date=date(2023, 11, 16),
                org_code="01029",
            ),
            _make_row(
                "b1-sf",
                "Z-P12-2",
                unique_code="UC-P12-2",
                detection_date=date(2023, 11, 16),
                org_code="01029",
                appraisal_name="安全性",
                project_type="日常",
                basis_name="《房屋结构综合安全性鉴定标准》DB11/ 637-2015",
                conclusion_name="Bsu级",
                conclusion_code="108100101101",
                safety_name="Bsu级",
                safety_code="10910163",
            ),
        ],
    )
    loaded = load_excel(xlsx, source_namespace="p12", engine=eng)
    reconcile_batch(loaded.batch_id, engine=eng)
    gov1 = govern_batch(loaded.batch_id, mapping_version="wave01-v1", engine=eng,
                        **release_options(eng, 'p12', 'full', [(xlsx, ['repair_fund', 'safety'])]))
    assert gov1.published is True
    assert gov1.status == "governed"
    orig_pub_id = gov1.publish_id

    # Trial run (--allow-below-threshold / enforce_min_rate=False) must NEVER overwrite published state
    trial = govern_batch(
        loaded.batch_id,
        mapping_version="wave01-v2-trial",
        enforce_min_rate=False,
        engine=eng,
    )
    assert trial.status == "trial"
    assert trial.published is False
    assert trial.publish_id == orig_pub_id
    assert trial.timeline_rows_written == 0
    assert trial.track_stats["repair_fund"].mapping_rate == 1.0

    # Also test a second batch with < 95% rate via CLI --allow-below-threshold
    xlsx_low = write_test_xlsx(
        tmp_path / "p1_2_low.xlsx",
        [
            _make_row(
                "low-1",
                "Z-LOW-1",
                unique_code="UC-LOW-1",
                conclusion_name="详见鉴定结论内容",  # unmapped -> 0% rate
                conclusion_code=None,
            ),
        ],
    )
    l_low = load_excel(xlsx_low, source_namespace="p12low", engine=eng)
    reconcile_batch(l_low.batch_id, engine=eng)

    # Default govern raises & rolls back
    with pytest.raises(RuntimeError, match="below required threshold"):
        govern_batch(l_low.batch_id, mapping_version="low-v1", engine=eng,
                     **release_options(eng, 'p12low', 'full', [(xlsx_low, ['repair_fund'])],
                                       index_exclusions={'low-1': 'unmapped'}))

    runner = CliRunner()
    cli_trial = runner.invoke(
        app,
        [
            "govern",
            "--batch",
            str(l_low.batch_id),
            "--mapping-version",
            "low-trial",
            "--allow-below-threshold",
            "--database-url",
            scoped_url,
        ],
    )
    assert cli_trial.exit_code == 0, cli_trial.stdout + cli_trial.stderr
    cli_payload = json.loads(cli_trial.stdout)
    assert cli_payload["status"] == "trial"
    assert cli_payload["published"] is False
    assert cli_payload["timeline_rows_written"] == 0
    assert cli_payload["track_stats"]["repair_fund"]["mapping_rate"] == 0.0

    with eng.connect() as conn:
        # Original batch 1 published state is 100% preserved
        b1_row = conn.execute(
            text("SELECT status, mapping_version FROM import_batch WHERE batch_id = :bid"),
            {"bid": loaded.batch_id},
        ).mappings().one()
        assert b1_row["status"] == "governed"
        assert b1_row["mapping_version"] == "wave01-v1"

        pub_rows = conn.execute(
            text("SELECT publish_id, mapping_version, status FROM governance_publish WHERE batch_id = :bid"),
            {"bid": loaded.batch_id},
        ).mappings().all()
        assert [(r["publish_id"], r["mapping_version"], r["status"]) for r in pub_rows] == [
            (orig_pub_id, "wave01-v1", "published")
        ]

        # Low batch remains 'reconciled' with 0 timeline rows
        low_row = conn.execute(
            text("SELECT status, mapping_version FROM import_batch WHERE batch_id = :bid"),
            {"bid": l_low.batch_id},
        ).mappings().one()
        assert low_row["status"] == "reconciled"
        assert low_row["mapping_version"] is None
        low_tl = conn.execute(
            text("SELECT COUNT(*) FROM building_track_timeline WHERE batch_id = :bid"),
            {"bid": l_low.batch_id},
        ).scalar_one()
        assert low_tl == 0


def test_p1_1_exact_conflict_excluded_from_published_timeline(
    pg_engine_and_url: tuple[Engine, str], tmp_path: Path
) -> None:
    eng, _ = pg_engine_and_url
    xlsx = write_test_xlsx(
        tmp_path / "exact_conflict_tl.xlsx",
        [
            _make_row(
                "ec-1",
                "Z-EC",
                unique_code="UC-EC",
                structure_name="砖混结构",
                build_year="1995",
                floors="6",
                detection_date=date(2020, 5, 1),
                org_code="01029",
            ),
            _make_row(
                "ec-2-conflict",
                "Z-EC",
                unique_code="UC-EC",
                structure_name="钢筋混凝土结构",
                build_year="2015",
                floors="12",
                detection_date=date(2024, 5, 1),
                org_code="01029",
            ),
            _make_row(
                "ec-sf",
                "Z-EC-SF",
                unique_code="UC-EC-SF",
                detection_date=date(2023, 1, 1),
                org_code="01029",
                appraisal_name="安全性",
                project_type="日常",
                basis_name="《房屋结构综合安全性鉴定标准》DB11/ 637-2015",
                conclusion_name="Bsu级",
                conclusion_code="108100101101",
                safety_name="Bsu级",
                safety_code="10910163",
            ),
        ],
    )
    loaded = load_excel(xlsx, source_namespace="ec", engine=eng)
    rec = reconcile_batch(loaded.batch_id, engine=eng)
    assert rec.linked_count == 2
    assert rec.pending_review_count == 1
    govern_batch(loaded.batch_id, mapping_version="wave01-v1", engine=eng,
                 **release_options(eng, 'ec', 'full', [(xlsx, ['repair_fund', None, 'safety'])],
                                   raw_exclusions={'ec-2-conflict': 'identity conflict'}))

    with eng.connect() as conn:
        bid = int(
            conn.execute(
                text("SELECT building_id FROM buildings WHERE zhuang_id = 'Z-EC'")
            ).scalar_one()
        )
        # Raw row & conflict queue record are inspectable, but conflicted event is NOT on timeline
        q_cnt = conn.execute(
            text("SELECT COUNT(*) FROM building_conflict_queue WHERE zhuang_id = 'Z-EC'")
        ).scalar_one()
        assert q_cnt == 1

    tl = query_timeline(track="repair_fund", building_id=bid, org_code="01029", engine=eng)
    assert tl.total_events == 1
    assert [e.inspection_id for e in tl.known_date_events] == ["ec:ec-1"]


def test_org_code_and_unassigned_isolation_and_date_sorting(
    pg_engine_and_url: tuple[Engine, str], tmp_path: Path
) -> None:
    eng, _ = pg_engine_and_url
    xlsx = write_test_xlsx(
        tmp_path / "isolation.xlsx",
        [
            _make_row(
                "t-2023",
                "Z-ISO",
                unique_code="UC-ISO",
                detection_date=date(2023, 11, 16),
                org_code="01029",
            ),
            _make_row(
                "t-2021",
                "Z-ISO",
                unique_code="UC-ISO",
                detection_date=date(2021, 5, 1),
                org_code="01029",
            ),
            _make_row(
                "t-nodate",
                "Z-ISO",
                unique_code="UC-ISO",
                detection_date=None,
                org_code="01029",
            ),
            _make_row(
                "t-other-org",
                "Z-ISO",
                unique_code="UC-ISO",
                detection_date=date(2022, 8, 8),
                org_code="01018",
            ),
            _make_row(
                "t-unassigned",
                "Z-ISO",
                unique_code="UC-ISO",
                detection_date=date(2020, 1, 1),
                org_code=None,
            ),
            # Pending review row on same zhuang_id MUST NOT enter building_track_timeline
            _make_row(
                "t-pending",
                "Z-ISO",
                unique_code=None,
                structure_name="钢结构",
                build_year="2019",
                floors="2",
                detection_date=date(2024, 1, 1),
                org_code="01029",
            ),
            # Valid safety row on separate building so both tracks pass >=95% gate
            _make_row(
                "t-safety-dummy",
                "Z-ISO-SF",
                unique_code="UC-ISO-SF",
                structure_name="钢筋混凝土结构",
                build_year="2015",
                floors="10",
                detection_date=date(2023, 5, 1),
                org_code="01029",
                appraisal_name="安全性",
                project_type="日常",
                basis_name="《房屋结构综合安全性鉴定标准》DB11/ 637-2015",
                conclusion_name="Bsu级",
                conclusion_code="108100101101",
                safety_name="Bsu级",
                safety_code="10910163",
            ),
        ],
    )
    # Give Z-ISO consistent core attrs on the first 5 rows so t-pending conflicts on attr_mismatch
    wb = openpyxl.load_workbook(xlsx)
    ws = wb["Sheet1"]
    for row_idx in range(2, 7):
        ws.cell(row=row_idx, column=15, value="钢筋混凝土结构")
        ws.cell(row=row_idx, column=16, value="2003")
        ws.cell(row=row_idx, column=9, value="31")
    wb.save(xlsx)
    wb.close()

    loaded = load_excel(xlsx, source_namespace="iso", engine=eng)
    rec = reconcile_batch(loaded.batch_id, engine=eng)
    assert rec.linked_count == 6
    assert rec.pending_review_count == 1

    govern_batch(
        loaded.batch_id,
        **release_options(eng, 'iso', 'full', [(xlsx, ['repair_fund'] * 5 + [None, 'safety'])],
                          raw_exclusions={'t-pending': 'identity conflict'},
                          index_exclusions={'t-unassigned': 'unassigned org'}),
        mapping_version="wave01-v1",
        engine=eng,
    )

    with eng.connect() as conn:
        bid = int(
            conn.execute(
                text("SELECT building_id FROM buildings WHERE zhuang_id = 'Z-ISO'")
            ).scalar_one()
        )

    # Normal org '01029': sees ONLY its 3 linked rows (known sorted + unknown separate)
    res_01029 = query_timeline(
        track="repair_fund", building_id=bid, org_code="01029", engine=eng
    )
    assert res_01029.total_events == 3
    assert [e.inspection_id for e in res_01029.known_date_events] == ["iso:t-2021", "iso:t-2023"]
    assert [e.detection_date for e in res_01029.known_date_events] == ["2021-05-01", "2023-11-16"]
    assert [e.inspection_id for e in res_01029.unknown_date_events] == ["iso:t-nodate"]
    assert all(e.org_scope == "assigned" for e in res_01029.known_date_events)

    # Cross-org '99999' sees zero events
    res_other = query_timeline(
        track="repair_fund", building_id=bid, org_code="99999", engine=eng
    )
    assert res_other.total_events == 0

    # Missing / NULL / 'unassigned' org rejected without audit_role
    for bad_org in (None, "", "NULL", "null", "unassigned"):
        with pytest.raises(PermissionError):
            query_timeline(track="repair_fund", building_id=bid, org_code=bad_org, engine=eng)

    # Audit role CAN see all 5 linked rows (including 01018 and unassigned), never pending_review
    res_audit = query_timeline(
        track="repair_fund", building_id=bid, audit_role=True, engine=eng
    )
    assert res_audit.total_events == 5
    assert any(e.org_scope == "unassigned" for e in res_audit.known_date_events)

    # CLI missing --org must exit non-zero
    runner = CliRunner()
    cli_res = runner.invoke(app, ["timeline", "--building-id", str(bid), "--track", "repair_fund"])
    assert cli_res.exit_code != 0


def test_s0_row9_cell_traceability_against_golden_fixture(
    pg_engine_and_url: tuple[Engine, str], tmp_path: Path
) -> None:
    eng, _ = pg_engine_and_url
    fixture = json.loads(
        (REPO_ROOT / "tests" / "wave01" / "golden" / "s0_fixture.json").read_text(encoding="utf-8")
    )
    vcells = fixture["verified_cells"]

    # Build a workbook where row 9 holds the exact S0 verified cell values (plus 1 safety row)
    rows = [
        _make_row(f"pad-{i}", f"Z-PAD-{i}", unique_code=f"UC-PAD-{i}")
        for i in range(2, 9)
    ]
    s0_row = _make_row(
        "s0-synthetic-id",
        "Z-S0-SYNTH",
        unique_code="UC-S0-SYNTH",
        structure_name="钢筋混凝土结构",
        build_year="2003",
        floors="31",
        detection_date=date(2023, 11, 16),
        org_code="01029",
        appraisal_name="安全评估",
        project_type="专项维修",
        basis_name=vcells["H9"]["value"],
        conclusion_name=vcells["AF9"]["value"],
        conclusion_code="114100100100",
        damage_desc=vcells["AD9"]["value"],
        suggestion=vcells["C9"]["value"],
    )
    s0_row[22] = vcells["W9"]["value"]  # W9
    s0_row[33] = vcells["AH9"]["value"]  # AH9
    s0_row[40] = vcells["AO9"]["value"]  # AO9
    rows.append(s0_row)
    rows.append(
        _make_row(
            "s0-safety-pad",
            "Z-S0-SF",
            unique_code="UC-S0-SF",
            detection_date=date(2023, 11, 16),
            org_code="01029",
            appraisal_name="安全性",
            project_type="日常",
            basis_name="《房屋结构综合安全性鉴定标准》DB11/ 637-2015",
            conclusion_name="Bsu级",
            conclusion_code="108100101101",
            safety_name="Bsu级",
            safety_code="10910163",
        )
    )

    xlsx = write_test_xlsx(tmp_path / "s0_trace.xlsx", rows)
    loaded = load_excel(xlsx, source_namespace="s0test", engine=eng)
    reconcile_batch(loaded.batch_id, engine=eng)
    govern_batch(
        loaded.batch_id,
        **release_options(eng, 's0test', 'full', [(xlsx, ['repair_fund'] * 8 + ['safety'])]),
        mapping_version="wave01-v1",
        engine=eng,
    )

    with eng.connect() as conn:
        bid = int(
            conn.execute(
                text("SELECT building_id FROM buildings WHERE zhuang_id = 'Z-S0-SYNTH'")
            ).scalar_one()
        )

    tl = query_timeline(
        track="repair_fund",
        building_id=bid,
        org_code="01029",
        redacted=True,
        engine=eng,
    )
    assert tl.total_events == 1
    ev = tl.known_date_events[0]
    assert ev.sheet == "Sheet1"
    assert ev.row_no == 9
    assert ev.detection_date == "2023-11-16"
    assert ev.grade_code == "eligible"
    assert ev.defect_tags == []

    # Verify all 8 S0 verified cells + redaction of A9/B9/AM9/BG9
    for coord in ("K9", "AD9", "H9", "AH9", "AO9", "W9", "AF9", "C9"):
        assert ev.cells[coord]["value"] == vcells[coord]["value"]
    for redacted_coord in ("A9", "B9", "AM9", "BG9"):
        assert ev.cells[redacted_coord]["redacted"] is True
        assert "value" not in ev.cells[redacted_coord]

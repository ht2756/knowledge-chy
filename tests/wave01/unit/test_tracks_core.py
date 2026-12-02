"""Unit and data-integrity tests for pure-Python ``core.tracks``."""

from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from datetime import date
from pathlib import Path

import openpyxl

from core.tracks import (
    TrackStandardRuleSeed,
    are_attributes_compatible,
    assign_tracks,
    extract_standard_candidates,
    get_checklist_items_for_track,
    get_seed_bundle,
    load_tier1_checklist,
    map_grade_for_track,
    map_repair_fund_grade,
    map_safety_grade,
    normalize_build_year,
    normalize_building_attrs,
    normalize_floors_count,
    normalize_structure_type,
    split_standard_segments,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_pure_python_zero_web_or_db_imports() -> None:
    """core and core.tracks MUST NOT import fastapi or sqlalchemy."""
    code = (
        "import sys; "
        "import core; "
        "import core.tracks; "
        "bad = [m for m in sys.modules if m.startswith(('fastapi', 'sqlalchemy', 'starlette'))]; "
        "assert not bad, f'Forbidden imports found: {bad}'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_track_assignment_rules_and_separation() -> None:
    # S0-外墙-001 style 272号 record
    rf = assign_tracks(
        project_type="专项维修",
        appraisal_name="安全评估",
        historical_basis="《北京市住宅专项维修资金使用审核标准》(京建发【2010】272号)",
        conclusion_name="符合维修条件",
        conclusion_code="114100100100",
    )
    assert rf.tracks == ["repair_fund"]
    assert rf.primary_track == "repair_fund"
    assert not rf.is_unmapped
    assert rf.project_type == "专项维修"
    assert rf.appraisal_name == "安全评估"
    assert "272" in (rf.historical_basis or "")
    assert "272" in rf.assignment_reason

    # "专项维修" alone with DB11/509-2017 or 930号 must NOT assign repair_fund
    non_272 = assign_tracks(
        project_type="专项维修",
        appraisal_name="安全评估",
        historical_basis="《房屋建筑修缮工程定案和施工质量验收规程》DB11/509-2017",
        conclusion_name="大修",
        conclusion_code="114100100200",
    )
    assert non_272.tracks == []
    assert non_272.is_unmapped
    assert "专项维修" in (non_272.project_type or "")

    # safety via DB11/T 637 + BH Asu grade even when appraisal_name is A类
    sf = assign_tracks(
        project_type="日常",
        appraisal_name="A类",
        historical_basis="《建筑抗震鉴定标准》GB50023-2009,《房屋结构综合安全性鉴定标准》DB11/ T637-2024",
        conclusion_name="Dse级",
        conclusion_code="1091003",
        safety_conclusion_name="Bsu级",
        safety_conclusion_code="10910163",
    )
    assert sf.tracks == ["safety"]

    # JGJ 125 dangerous-building record must NOT be mapped to safety
    jgj125 = assign_tracks(
        project_type="日常",
        appraisal_name="安全性",
        historical_basis="《危险房屋鉴定标准》JGJ125-2016",
        conclusion_name="A级",
        conclusion_code="108100100104",
    )
    assert "safety" not in jgj125.tracks
    assert jgj125.is_unmapped

    # Multi-track when both repair_fund and safety evidence are present
    both = assign_tracks(
        project_type="专项维修",
        appraisal_name="安全性",
        historical_basis="《北京市住宅专项维修资金使用审核标准》(京建发【2010】272号),《房屋结构综合安全性鉴定标准》DB11/T 637-2024",
        conclusion_name="符合维修条件",
        safety_conclusion_name="Bsu级",
    )
    assert set(both.tracks) == {"repair_fund", "safety"}


def test_grade_mapping_axis_isolation_and_conflicts() -> None:
    # Priority: BH/BL overrides AF/AE seismic/comprehensive text
    g1 = map_safety_grade(
        safety_conclusion_name="Bsu级",
        safety_conclusion_code="10910163",
        conclusion_name="Dse级",
        conclusion_code="1091003",
    )
    assert g1.status == "mapped"
    assert g1.grade_code == "Bsu"
    assert g1.source_column == "房屋安全鉴定结论名称"

    # Parenthetical explanation mentioning Asu while grade is Bsu
    g_paren = map_safety_grade(
        safety_conclusion_name=(
            "安全性鉴定等级为Bsu级（房屋结构安全性略低于《民用建筑可靠性鉴定标准》"
            "（GB 50292-2015）对Asu级的安全性要求，尚不显著影响整体安全）。"
        ),
        safety_conclusion_code="-1",
    )
    assert g_paren.status == "mapped"
    assert g_paren.grade_code == "Bsu"

    # DB11/T 637-2009 safety unit labels map to Asu..Dsu
    g_2009 = map_safety_grade(
        conclusion_name="B级（有缺陷）房屋",
        conclusion_code="108100101101",
        basis_raw="《房屋结构安全鉴定标准》DB11/T637-2009",
    )
    assert g_2009.status == "mapped"
    assert g_2009.grade_code == "Bsu"

    # Strict axis isolation: Ase / Aeu / JGJ125 dangerous A..D / repair_fund NEVER map to safety
    for bad_txt, bad_code, basis in [
        ("Ase级", "1091000", "《房屋结构综合安全性鉴定标准》DB11/ 637-2015"),
        ("Deu级", "10910071", "《房屋结构综合安全性鉴定标准》DB11/T 637-2024"),
        ("A级", "108100100104", "《危险房屋鉴定标准》JGJ125-2016"),
        ("符合维修条件", "114100100100", "《北京市住宅专项维修资金使用审核标准》"),
    ]:
        res = map_safety_grade(
            conclusion_name=bad_txt,
            conclusion_code=bad_code,
            basis_raw=basis,
        )
        assert res.status == "unmapped", f"Unexpectedly mapped {bad_txt} into safety: {res}"
        assert res.grade_code is None

    # BH/BL conflict
    g_conflict = map_safety_grade(
        safety_conclusion_name="Asu级",
        safety_conclusion_code="10910163",  # 10910163 == Bsu
    )
    assert g_conflict.status == "conflict"
    assert g_conflict.grade_code is None

    # BH contaminated with seismic axis ("Ase级") + BL="10910163" (row 2250 pattern) -> conflict
    g_bh_ase_bl = map_safety_grade(
        safety_conclusion_name="Ase级",
        safety_conclusion_code="10910163",
        conclusion_name="Bsu级",
    )
    assert g_bh_ase_bl.status == "conflict"
    assert g_bh_ase_bl.grade_code is None

    # BH contaminated with seismic axis ("Bse级") + BL=None/"-1" + AF="Bsu级" -> fallback to AF
    g_bh_bse_fb = map_safety_grade(
        safety_conclusion_name="Bse级",
        safety_conclusion_code="-1",
        conclusion_name="Bsu级",
    )
    assert g_bh_bse_fb.status == "mapped"
    assert g_bh_bse_fb.grade_code == "Bsu"
    assert g_bh_bse_fb.source_column == "鉴定结论-鉴定结论名称"

    # BH="Bse级" + BL=None + AF="Cse级" -> stays unmapped (strict axis isolation)
    g_bh_bse_no_fb = map_safety_grade(
        safety_conclusion_name="Bse级",
        safety_conclusion_code=None,
        conclusion_name="Cse级",
    )
    assert g_bh_bse_no_fb.status == "unmapped"
    assert g_bh_bse_no_fb.grade_code is None

    # Multi-grade text conflict
    g_multi = map_safety_grade(
        conclusion_name="该建筑一区、二区主体结构安全性等级评为Asu级，三区主体结构安全性等级评为Dsu级。",
    )
    assert g_multi.status == "conflict"

    # Non-grade placeholders stay unmapped (never missing or dropped)
    for ph in ("详见鉴定结论内容", "无鉴定结论", "只做结构检测，不评级。", "见报告正文。"):
        res_sf = map_safety_grade(conclusion_name=ph)
        res_rf = map_repair_fund_grade(conclusion_name=ph)
        assert res_sf.status == "unmapped"
        assert res_rf.status == "unmapped"

    # Missing
    assert map_safety_grade().status == "missing"
    assert map_repair_fund_grade().status == "missing"

    # Repair fund valid mapping + conflict
    rf_ok = map_repair_fund_grade(conclusion_name="符合维修条件", conclusion_code="114100100100")
    assert rf_ok.status == "mapped"
    assert rf_ok.grade_code == "eligible"

    rf_no = map_repair_fund_grade(conclusion_name="不符合维修条件", conclusion_code="114100100101")
    assert rf_no.status == "mapped"
    assert rf_no.grade_code == "ineligible"

    rf_conf = map_repair_fund_grade(conclusion_name="不符合维修条件", conclusion_code="114100100100")
    assert rf_conf.status == "conflict"


def test_standard_splitting_no_t_rewrite_and_matrix_null_cases() -> None:
    # Must NOT split inside 《北京市城镇住宅楼房大、中修定案标准》
    segs_930 = split_standard_segments("《北京市城镇住宅楼房大、中修定案标准》京房地修字（1999）第930号")
    assert segs_930 == ["《北京市城镇住宅楼房大、中修定案标准》京房地修字（1999）第930号"]

    # Must split adjacent 《...》 entries and comma/semicolon entries without adding /T
    raw_multi = "《建筑抗震鉴定标准》GB50023-2009《房屋结构综合安全性鉴定标准》DB11/637-2024,其他"
    res = extract_standard_candidates(raw_multi, detection_date=date(2024, 11, 1), track="safety")
    assert res.editions_raw == [
        "《建筑抗震鉴定标准》GB50023-2009",
        "《房屋结构综合安全性鉴定标准》DB11/637-2024",
        "其他",
    ]
    # Verbatim check: DB11/637-2024 MUST NOT be rewritten to DB11/T 637-2024 in editions_raw
    assert "/T" not in res.editions_raw[1]
    assert "DB11/T 637-2024" in res.editions
    # Pending seed rules MUST yield edition_matches_matrix=None (no verifiable basis)
    assert res.edition_matches_matrix is None

    # Missing date -> None even with verified rules
    verified_rules = [
        TrackStandardRuleSeed(
            track="safety",
            edition_id="DB11/T 637-2024",
            role="primary",
            valid_from=date(2024, 10, 1),
            valid_to=None,
            source_note="verified test rule",
            review_status="verified",
        )
    ]
    res_no_date = extract_standard_candidates(
        "《房屋结构综合安全性鉴定标准》DB11/637-2024",
        detection_date=None,
        track="safety",
        rules=verified_rules,
    )
    assert res_no_date.edition_matches_matrix is None

    # Missing edition -> None even with verified rules and date
    res_no_ed = extract_standard_candidates(
        "《房屋结构综合安全性鉴定标准》",
        detection_date=date(2024, 11, 1),
        track="safety",
        rules=verified_rules,
    )
    assert res_no_ed.edition_matches_matrix is None

    # Verified rule + date in window -> True; outside window -> False
    res_true = extract_standard_candidates(
        "《房屋结构综合安全性鉴定标准》DB11/637-2024",
        detection_date=date(2024, 11, 1),
        track="safety",
        rules=verified_rules,
    )
    assert res_true.edition_matches_matrix is True

    res_false = extract_standard_candidates(
        "《房屋结构综合安全性鉴定标准》DB11/637-2024",
        detection_date=date(2023, 5, 1),
        track="safety",
        rules=verified_rules,
    )
    assert res_false.edition_matches_matrix is False


def test_core_attribute_normalization_and_compatibility() -> None:
    assert normalize_structure_type("钢筋混凝土结构", "103") == ("钢筋混凝土结构", "钢筋混凝土结构")
    assert normalize_structure_type(None, "103") == ("钢筋混凝土结构", "103")
    assert normalize_structure_type(None, None) == (None, None)

    assert normalize_build_year("2003年") == (2003, "2003年")
    assert normalize_build_year("约建于2006年") == (2006, "约建于2006年")
    # Decade / multi-year / floor-area typo -> None with raw preserved
    assert normalize_build_year("二十世纪八十年代") == (None, "二十世纪八十年代")
    assert normalize_build_year("2002年、2009年") == (None, "2002年、2009年")
    assert normalize_build_year("12426.95") == (None, "12426.95")

    assert normalize_floors_count("6") == (6, "6")
    assert normalize_floors_count("地上六层") == (6, "地上六层")
    assert normalize_floors_count("地下1层，地上5层") == (5, "地下1层，地上5层")
    assert normalize_floors_count("单层房屋") == (1, "单层房屋")
    assert normalize_floors_count("22/-2") == (22, "22/-2")
    assert normalize_floors_count("甲段7层，乙段5层") == (None, "甲段7层，乙段5层")

    a = normalize_building_attrs("钢筋混凝土结构", "103", "2003年", "6")
    b = normalize_building_attrs(None, None, "二十世纪八十年代", None)
    compat, mismatches = are_attributes_compatible(a, b)
    assert compat is True
    assert mismatches == []

    c = normalize_building_attrs("砖混结构", "102", "1998", "6")
    compat2, mismatches2 = are_attributes_compatible(a, c)
    assert compat2 is False
    assert mismatches2 == ["structure_type", "build_year"]


def test_seeds_and_tier1_checklist_validity() -> None:
    bundle = get_seed_bundle()
    std_ids = {s.standard_id for s in bundle["standards"]}
    ed_ids = {e.edition_id for e in bundle["standard_edition"]}

    # All 5 core standards + 637-2009 present
    for req_ed in (
        "京建发〔2010〕272号",
        "DB11/T 637-2009",
        "DB11/ 637-2015",
        "DB11/T 637-2024",
        "GB 50292-2015",
        "GB 55021-2021",
    ):
        assert req_ed in ed_ids, f"Missing core edition {req_ed}"

    for ed in bundle["standard_edition"]:
        assert ed.standard_id in std_ids
    for al in bundle["standard_aliases"]:
        assert al.standard_id in std_ids
        if al.edition_id is not None:
            assert al.edition_id in ed_ids
    for rule in bundle["track_standard_rule"]:
        assert rule.edition_id in ed_ids
        # Never fake verified
        assert rule.review_status == "pending"

    # Tier-1 checklist validation & alignment with data/standards_work/elements/
    checklist = load_tier1_checklist()
    rf_items = get_checklist_items_for_track("repair_fund", checklist)
    sf_items = get_checklist_items_for_track("safety", checklist)
    assert len(rf_items) >= 4
    assert len(sf_items) >= 3

    clause_nos_rf = {i.clause_no for i in rf_items}
    assert "1.2" in clause_nos_rf
    assert "2.1,2.2" in clause_nos_rf
    assert "2.3" in clause_nos_rf

    for item in checklist.items:
        assert item.verification_status == "pending"
        el_path = REPO_ROOT / item.element_file
        assert el_path.exists(), f"Missing element JSON: {el_path}"
        with el_path.open("r", encoding="utf-8") as f:
            el_data = json.load(f)
        by_cid: dict[str, list[int]] = {}
        for cl in el_data["clauses"]:
            if cl.get("part") == "正文":
                by_cid.setdefault(cl["clause_id"], []).append(cl["page"])
        for part_cid in item.clause_no.split(","):
            assert part_cid in by_cid, f"Clause {part_cid} not found in {el_path.name}"
            assert any(item.page_from <= p <= item.page_to for p in by_cid[part_cid])


def test_data_small_4000_mapping_rates_and_s0_row9() -> None:
    xlsx_path = REPO_ROOT / "data" / "data_small.xlsx"
    assert xlsx_path.exists()
    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    ws = wb["Sheet1"]
    rows = list(ws.iter_rows(values_only=True))
    data = rows[1:]
    assert len(data) == 4000

    # Verify S0-外墙-001 (Excel row 9 -> data[7])
    row9 = data[7]
    ta9 = assign_tracks(
        project_type=row9[36],
        appraisal_name=row9[12],
        historical_basis=row9[7],
        conclusion_name=row9[31],
        conclusion_code=row9[30],
        safety_conclusion_name=row9[59],
        safety_conclusion_code=row9[63],
    )
    assert ta9.tracks == ["repair_fund"]
    gm9 = map_grade_for_track(
        "repair_fund",
        conclusion_name=row9[31],
        conclusion_code=row9[30],
    )
    assert gm9.status == "mapped"
    assert gm9.grade_code == "eligible"

    rf_stats: Counter[str] = Counter()
    sf_stats: Counter[str] = Counter()
    for r in data:
        ta = assign_tracks(
            project_type=r[36],
            appraisal_name=r[12],
            historical_basis=r[7],
            conclusion_name=r[31],
            conclusion_code=r[30],
            safety_conclusion_name=r[59],
            safety_conclusion_code=r[63],
        )
        for tr in ta.tracks:
            gm = map_grade_for_track(
                tr,
                safety_conclusion_name=r[59],
                safety_conclusion_code=r[63],
                conclusion_name=r[31],
                conclusion_code=r[30],
                basis_raw=r[7],
                appraisal_name=r[12],
            )
            if tr == "repair_fund":
                rf_stats[gm.status] += 1
            elif tr == "safety":
                sf_stats[gm.status] += 1

    rf_denom = rf_stats["mapped"] + rf_stats["unmapped"] + rf_stats["conflict"]
    sf_denom = sf_stats["mapped"] + sf_stats["unmapped"] + sf_stats["conflict"]
    assert rf_denom > 0 and sf_denom > 0
    assert rf_stats["mapped"] / rf_denom >= 0.95
    assert sf_stats["mapped"] / sf_denom >= 0.95

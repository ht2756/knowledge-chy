"""Eight-axis strict isolation, multi-value cells, conflicts, and editions."""

from __future__ import annotations

import pytest

from core.cases_5d.conclusions import (
    AXES,
    CURRENT,
    CURRENT_AXIS_EDITIONS,
    CURRENT_EDITION_IDS,
    LEGACY,
    LIBRARY_THICKNESS_WARNING,
    MIN_NEW_EVIDENCE,
    UNKNOWN,
    AxisConclusion,
    ConclusionInput,
    classify_sample_sufficiency,
    conclusion_records,
    extract_conclusions,
    freshness_distribution,
    summarize_row_editions,
)


def test_current_axis_edition_shortlist_is_seed_backed():
    assert set(CURRENT_AXIS_EDITIONS) == set(AXES)
    for axis, edition_ids in CURRENT_AXIS_EDITIONS.items():
        assert edition_ids <= CURRENT_EDITION_IDS, axis
    assert "DB11/T 637-2024" in CURRENT_AXIS_EDITIONS["safety"]
    assert "DB11/T 509-2025" in CURRENT_AXIS_EDITIONS["repair_scope"]
    assert "JGJ 125-2016" in CURRENT_AXIS_EDITIONS["dangerous"]
    assert "DB11/T 882-2023" in CURRENT_AXIS_EDITIONS["safety_assessment"]
    assert "京建发〔2010〕272号" in CURRENT_AXIS_EDITIONS["repair_fund"]

BASE = "DB11/T 637-2024"
LEGACY_BASE = "DB11/T 637-2009"
JGJ = "JGJ 125-2016"


def _mapped(**kwargs) -> dict[str, str]:
    result = extract_conclusions(ConclusionInput(**kwargs))
    return {
        axis: conclusion.grade_code
        for axis, conclusion in result.items()
        if conclusion.status == "mapped"
    }


def _conflicts(**kwargs) -> set[str]:
    result = extract_conclusions(ConclusionInput(**kwargs))
    return {
        axis for axis, conclusion in result.items() if conclusion.status == "conflict"
    }


# ---------------------------------------------------------------------------
# 47 multi-value / multi-axis cells
# ---------------------------------------------------------------------------

MULTI_VALUE_CASES: list[dict] = [
    {"text": "Csu级、Dse级、Deu级", "basis": BASE,
     "mapped": {"safety": "Csu", "seismic": "Dse", "comprehensive": "Deu"}, "conflict": []},
    {"text": "安全性鉴定评级：Bsu级；抗震鉴定评级：Bse级；综合安全性鉴定评级：Beu级。", "basis": BASE,
     "mapped": {"safety": "Bsu", "seismic": "Bse", "comprehensive": "Beu"}, "conflict": []},
    {"text": "安全性Asu级，抗震Ase级，综合安全性Aeu级", "basis": BASE,
     "mapped": {"safety": "Asu", "seismic": "Ase", "comprehensive": "Aeu"}, "conflict": []},
    {"text": "安全性鉴定结论：Bsu级，抗震鉴定结论：Cse级，综合安全性鉴定结论：Ceu级", "basis": BASE,
     "mapped": {"safety": "Bsu", "seismic": "Cse", "comprehensive": "Ceu"}, "conflict": []},
    {"text": "安全性为Asu级；抗震为Ase级；综合安全性为Aeu级", "basis": BASE,
     "mapped": {"safety": "Asu", "seismic": "Ase", "comprehensive": "Aeu"}, "conflict": []},
    {"text": "Bsu级；Bse级；Beu级", "basis": BASE,
     "mapped": {"safety": "Bsu", "seismic": "Bse", "comprehensive": "Beu"}, "conflict": []},
    {"text": "结构安全性等级为Csu级，建筑抗震等级为Dse级，房屋结构综合安全性等级为Deu级。", "basis": BASE,
     "mapped": {"safety": "Csu", "seismic": "Dse", "comprehensive": "Deu"}, "conflict": []},
    {"text": "安全性等级为Bsu级，抗震能力等级评定为Bse级，综合安全性鉴定等级评定为Beu级", "basis": BASE,
     "mapped": {"safety": "Bsu", "seismic": "Bse", "comprehensive": "Beu"}, "conflict": []},
    {"text": "安全性鉴定评级为Bsu级；抗震鉴定评级为Cse级；综合安全性评级为Ceu级。", "basis": BASE,
     "mapped": {"safety": "Bsu", "seismic": "Cse", "comprehensive": "Ceu"}, "conflict": []},
    {"text": "该建筑安全性等级评为Asu级，抗震能力等级评为Dse级，综合安全性鉴定评为Deu级", "basis": BASE,
     "mapped": {"safety": "Asu", "seismic": "Dse", "comprehensive": "Deu"}, "conflict": []},
    {"text": "Bsu级；Dse级；Deu级。", "basis": BASE,
     "mapped": {"safety": "Bsu", "seismic": "Dse", "comprehensive": "Deu"}, "conflict": []},
    {"text": "14号楼-II段安全性鉴定结论为Dsu级；抗震鉴定评级为Dse级；综合安全性评级为Deu级。", "basis": BASE,
     "mapped": {"safety": "Dsu", "seismic": "Dse", "comprehensive": "Deu"}, "conflict": []},
    {"text": "房屋结构安全性评级为Bsu级；抗震鉴定评级为 Cse 级；综合安全性评级为Ceu 级。", "basis": BASE,
     "mapped": {"safety": "Bsu", "seismic": "Cse", "comprehensive": "Ceu"}, "conflict": []},
    {"text": "结构安全性评级为Dsu级，房屋抗震鉴定评级为Dse级，房屋综合安全性评级为Deu级。", "basis": BASE,
     "mapped": {"safety": "Dsu", "seismic": "Dse", "comprehensive": "Deu"}, "conflict": []},
    {"text": "结构安全性等级评为Bsu级，建筑抗震等级评为Cse级，结构综合安全性鉴定评为Ceu级", "basis": BASE,
     "mapped": {"safety": "Bsu", "seismic": "Cse", "comprehensive": "Ceu"}, "conflict": []},
    {"text": "安全性评定等级（Asu级）\n抗震能力评定等级（Dse级）\n综合安全性等级为Deu级。", "basis": BASE,
     "mapped": {"safety": "Asu", "seismic": "Dse", "comprehensive": "Deu"}, "conflict": []},
    {"text": "依据《房屋结构综合安全性鉴定标准》DB11/637-2024第11.4.1条规定，综合该房屋安全性评定等级(Asu级)与抗震能力评定等级(Ase级)，评定该房屋的综合安全性等级为Aeu级。", "basis": BASE,
     "mapped": {"safety": "Asu", "seismic": "Ase", "comprehensive": "Aeu"}, "conflict": []},
    {"text": "安全性鉴定结论：\n本工程结构安全性等级评定均为Bsu级。（Bsu级：安全性略低于《民用建筑可靠性鉴定标准》（GB 50292-2015）对Asu级的规定，尚不影响整体承载。）\n抗震鉴定结论：\n本工程抗震承载力满足《既有建筑鉴定与加固通用规范》（GB 55021-2021）要求；本工程抗震措施满足。", "basis": BASE,
     "mapped": {"safety": "Bsu", "seismic": "满足抗震要求"}, "conflict": []},
    {"text": "该建筑房屋结构安全性鉴定等级评定为Dsu级；抗震能力评定为Bse级；综合安全性评定为Deu级；危险性等级评定为B级。", "basis": JGJ,
     "mapped": {"seismic": "Bse", "comprehensive": "Deu", "dangerous": "B"}, "conflict": []},
    {"text": "教学楼安全性等级为Csu级，办公楼安全性等级为Bsu级，图书馆安全性等级为Bsu级", "basis": BASE,
     "mapped": {}, "conflict": ["safety"]},
    {"text": "洗衣房结构综合安全性鉴定评级Beu级，污水站结构综合安全性鉴定评级Aeu级。", "basis": BASE,
     "mapped": {}, "conflict": ["comprehensive"]},
    {"text": "该房屋Ⅰ区结构抗震能力等级Dse级；Ⅱ区Ase级", "basis": BASE,
     "mapped": {}, "conflict": ["seismic"]},
    {"text": "安全性结论：均为Bsu级；抗震结论：南楼及北楼为Cse级，东厢楼为Bse级；综合安全性：南楼及北楼为Ceu级，东厢楼为Beu级。", "basis": BASE,
     "mapped": {"safety": "Bsu"}, "conflict": ["seismic", "comprehensive"]},
    {"text": "au或bu级。", "basis": BASE, "mapped": {}, "conflict": ["safety"]},
    # JGJ 125 is a dangerous-building standard: a stray `Dsu` in AF is not
    # promoted to the safety axis without a safety-standard basis.
    {"text": "B级；Dsu级；Dse级；Deu级。", "basis": JGJ,
     "mapped": {"seismic": "Dse", "comprehensive": "Deu", "dangerous": "B"}, "conflict": []},
    {"text": "au级；bu级；", "basis": BASE, "mapped": {}, "conflict": ["safety"]},
    {"text": "au级占比0，bu级占比35%，cu级占比22%，du级占比43%；cu、du级占所有屋面板21.3%。", "basis": BASE,
     "mapped": {}, "conflict": ["safety"]},
    {"text": "该建筑检测区域Ⅰ、Ⅵ评为du级构件，其余构件均评为au级构件", "basis": BASE,
     "mapped": {}, "conflict": ["safety"]},
    {"text": "安全性评级为Bu级", "basis": BASE, "mapped": {"safety": "Bu"}, "conflict": []},
    {"text": "安全性评级为Cu级", "basis": BASE, "mapped": {"safety": "Cu"}, "conflict": []},
    {"text": "安全性评级为au级", "basis": BASE, "mapped": {"safety": "au"}, "conflict": []},
    {"text": "安全性评级为du级", "basis": BASE, "mapped": {"safety": "du"}, "conflict": []},
    {"text": "安全性等级为B级（有缺陷）房屋", "basis": LEGACY_BASE,
     "mapped": {"safety": "Bsu"}, "conflict": []},
    {"text": "安全性等级为A级（安全）房屋", "basis": LEGACY_BASE,
     "mapped": {"safety": "Asu"}, "conflict": []},
    {"text": "安全性等级为C级（局部危险）房屋", "basis": LEGACY_BASE,
     "mapped": {"safety": "Csu"}, "conflict": []},
    {"text": "安全性等级为D级（整体危险）房屋", "basis": LEGACY_BASE,
     "mapped": {"safety": "Dsu"}, "conflict": []},
    {"text": "抗震鉴定评级为Ase级", "basis": BASE, "mapped": {"seismic": "Ase"}, "conflict": []},
    {"text": "抗震鉴定评级为Cse级", "basis": BASE, "mapped": {"seismic": "Cse"}, "conflict": []},
    {"text": "综合安全性鉴定评级为Aeu级", "basis": BASE,
     "mapped": {"comprehensive": "Aeu"}, "conflict": []},
    {"text": "综合安全性鉴定评级为Deu级", "basis": BASE,
     "mapped": {"comprehensive": "Deu"}, "conflict": []},
    {"text": "安全性鉴定评级为Bsu级，抗震鉴定评级为Bse级", "basis": BASE,
     "mapped": {"safety": "Bsu", "seismic": "Bse"}, "conflict": []},
    {"text": "安全性鉴定评级为Csu级，综合安全性鉴定评级为Ceu级", "basis": BASE,
     "mapped": {"safety": "Csu", "comprehensive": "Ceu"}, "conflict": []},
    {"text": "房屋安全性等级为Dsu级，抗震能力等级为Dse级", "basis": BASE,
     "mapped": {"safety": "Dsu", "seismic": "Dse"}, "conflict": []},
    {"text": "危险性等级评定为C级", "basis": JGJ, "mapped": {"dangerous": "C"}, "conflict": []},
    {"text": "危房鉴定结论为D级", "basis": JGJ, "mapped": {"dangerous": "D"}, "conflict": []},
    {"text": "Bsu级；Csu级", "basis": BASE, "mapped": {}, "conflict": ["safety"]},
    {"text": "安全性鉴定评级：Bsu级；抗震鉴定评级：Dse级；综合安全性鉴定评级：Deu级。", "basis": BASE,
     "mapped": {"safety": "Bsu", "seismic": "Dse", "comprehensive": "Deu"}, "conflict": []},
]


def test_multi_value_cell_corpus_has_47_cases():
    assert len(MULTI_VALUE_CASES) == 47


@pytest.mark.parametrize(
    "case", MULTI_VALUE_CASES, ids=[str(index) for index in range(len(MULTI_VALUE_CASES))]
)
def test_multi_value_and_multi_axis_cells(case):
    mapped = _mapped(conclusion_name=case["text"], basis_name=case["basis"])
    conflicts = _conflicts(conclusion_name=case["text"], basis_name=case["basis"])
    assert mapped == case["mapped"]
    assert conflicts == set(case["conflict"])


# ---------------------------------------------------------------------------
# Eight-axis isolation
# ---------------------------------------------------------------------------


def test_signboard_243_never_enters_safety_vote():
    # DB11/T 243 is an outdoor-advertising standard; its Au-style labels are not
    # building-safety grades (ground truth map_safety_grade returns unmapped).
    result = extract_conclusions(
        ConclusionInput(
            conclusion_name="安全性评级为Au级",
            basis_name="DB11/T 243-2014",
        )
    )
    assert "safety" not in result or result["safety"].status != "mapped"


def test_jgj_only_safety_code_does_not_enter_safety_vote():
    # JGJ 125-only rows keep AF/AE out of safety even when AE uses a safety code.
    result = extract_conclusions(
        ConclusionInput(
            conclusion_name="B级",
            conclusion_code="108100101101",
            basis_name=JGJ,
        )
    )
    assert "safety" not in result or result["safety"].status != "mapped"
    assert result["dangerous"].grade_code == "B"


def test_repair_fund_not_applicable_maps_ineligible():
    result = extract_conclusions(
        ConclusionInput(
            conclusion_name="本项目不适用",
            basis_name="京建发〔2010〕272号",
        )
    )
    assert result["repair_fund"].status == "mapped"
    assert result["repair_fund"].grade_code == "ineligible"


def test_all_eight_axes_isolated_in_one_row():
    text = (
        "安全性鉴定评级为Bsu级；抗震鉴定评级为Cse级；"
        "综合安全性鉴定评级为Deu级；危房鉴定结论为C级；"
        "符合维修资金使用条件；建议大修；基本符合安全使用要求；一般损坏房。"
    )
    basis = "DB11/T 637-2024, JGJ 125-2016, 房屋完损等级评定标准"
    result = extract_conclusions(
        ConclusionInput(
            conclusion_name=text,
            basis_name=basis,
            appraisal_name="安全评估",
        )
    )
    assert set(result) == set(AXES)
    assert {axis: conclusion.grade_code for axis, conclusion in result.items()} == {
        "safety": "Bsu",
        "seismic": "Cse",
        "comprehensive": "Deu",
        "dangerous": "C",
        "repair_fund": "eligible",
        "repair_scope": "大修",
        "safety_assessment": "基本符合安全使用要求",
        "condition_grade": "一般损坏房",
    }
    assert all(conclusion.status == "mapped" for conclusion in result.values())


def test_safety_axis_never_accepts_seismic_or_comprehensive_labels():
    result = extract_conclusions(
        ConclusionInput(conclusion_name="Ase级、Aeu级", basis_name=BASE)
    )
    assert result["safety"].status == "unmapped"
    assert result["seismic"].grade_code == "Ase"
    assert result["comprehensive"].grade_code == "Aeu"


def test_definitional_asu_mention_is_ignored():
    text = (
        "安全性鉴定评级为Bsu级。"
        "（Bsu级：安全性略低于《民用建筑可靠性鉴定标准》（GB 50292-2015）对Asu级的规定。）"
    )
    result = extract_conclusions(
        ConclusionInput(conclusion_name=text, basis_name="GB 50292-2015")
    )
    assert result["safety"].status == "mapped"
    assert result["safety"].grade_code == "Bsu"


def test_cross_source_safety_contradiction_is_conflict():
    result = extract_conclusions(
        ConclusionInput(
            safety_conclusion_name="Bsu级",
            conclusion_name="Csu级",
            basis_name=BASE,
        )
    )
    assert result["safety"].status == "conflict"
    assert result["safety"].vote_eligible is False


def test_bh_mixed_axes_keeps_safety_and_routes_other_axes():
    # Real sample: BH mixes safety/seismic/comprehensive labels and BL agrees on
    # the safety code.  The other-axis labels are not a safety conflict.
    result = extract_conclusions(
        ConclusionInput(
            safety_conclusion_name=(
                "安全性鉴定评级：Bsu级；抗震鉴定评级：Dse级；"
                "综合安全性鉴定评级：Deu级。"
            ),
            safety_conclusion_code="10910163",
            basis_name=BASE,
        )
    )
    assert result["safety"].status == "mapped"
    assert result["safety"].grade_code == "Bsu"
    assert result["seismic"].grade_code == "Dse"
    assert result["comprehensive"].grade_code == "Deu"


def test_bh_non_safety_label_with_safety_code_is_conflict():
    result = extract_conclusions(
        ConclusionInput(
            safety_conclusion_name="Ase级",
            safety_conclusion_code="10910163",
            basis_name=BASE,
        )
    )
    assert result["safety"].status == "conflict"


def test_seismic_grade_is_not_downgraded_by_ambiguous_explanation():
    # Real sample: Bse itself means "slightly below the requirement", so the
    # explanatory prose "局部不符合/略低于" is consistent with the grade.
    text = (
        "抗震鉴定评级：Bse级，略低于现行国家标准《建筑抗震鉴定标准》"
        "（GB 50023-2009）的抗震能力要求，尚不显著影响整体抗震性能；"
        "或建筑抗震能力局部不符合现行国家标准的要求。"
    )
    result = extract_conclusions(
        ConclusionInput(conclusion_name=text, basis_name="DB11/T 637-2024")
    )
    assert result["seismic"].status == "mapped"
    assert result["seismic"].grade_code == "Bse"


def test_br_not_applicable_with_af_grade_is_conflict():
    result = extract_conclusions(
        ConclusionInput(
            dangerous_name="不适用",
            conclusion_name="B级",
            conclusion_code="108100100101",
            basis_name=JGJ,
        )
    )
    assert result["dangerous"].status == "conflict"


def test_dangerous_code_namespace_does_not_leak_into_safety():
    result = extract_conclusions(
        ConclusionInput(
            conclusion_name="B级",
            conclusion_code="108100100101",
            basis_name=JGJ,
        )
    )
    assert "safety" not in result
    assert result["dangerous"].grade_code == "B"


def test_missing_vs_unmapped_distinction():
    missing = extract_conclusions(
        ConclusionInput(basis_name="JGJ 125-2016")
    )
    assert missing["dangerous"].status == "missing"

    unmapped = extract_conclusions(
        ConclusionInput(conclusion_name="现场检查未见异常", basis_name=BASE)
    )
    assert unmapped["safety"].status == "unmapped"


# ---------------------------------------------------------------------------
# Edition freshness and H ∪ T
# ---------------------------------------------------------------------------


def test_seismic_axis_unions_h_and_t_and_prefers_t_edition():
    result = extract_conclusions(
        ConclusionInput(
            conclusion_name="抗震鉴定评级为Bse级",
            basis_name=BASE,
            seismic_basis="GB 50023-2009",
        )
    )
    seismic = result["seismic"]
    assert seismic.grade_code == "Bse"
    assert seismic.edition_id == "GB 50023-2009"
    assert seismic.edition_freshness == CURRENT


def test_current_legacy_unknown_freshness():
    current = extract_conclusions(
        ConclusionInput(conclusion_name="安全性鉴定评级为Bsu级", basis_name=BASE)
    )["safety"]
    legacy = extract_conclusions(
        ConclusionInput(
            conclusion_name="安全性鉴定评级为Bsu级", basis_name="DB11/ 637-2015"
        )
    )["safety"]
    unknown = extract_conclusions(
        ConclusionInput(
            conclusion_name="安全性鉴定评级为Bsu级", basis_name="房屋结构综合安全性鉴定标准"
        )
    )["safety"]
    assert (current.edition_freshness, current.edition_id) == (CURRENT, BASE)
    assert (legacy.edition_freshness, legacy.edition_id) == (
        LEGACY,
        "DB11/ 637-2015",
    )
    assert (unknown.edition_freshness, unknown.edition_id) == (UNKNOWN, None)


def test_row_edition_summary_unions_h_and_t():
    summary = summarize_row_editions(BASE, "", "GB 50023-2009")
    assert set(summary.edition_ids) == {BASE, "GB 50023-2009"}
    assert summary.freshness == CURRENT
    assert summary.edition_id == BASE


def test_freshness_distribution_reports_explicit_shares():
    records = [
        AxisConclusion("safety", "mapped", grade_code="Bsu", edition_freshness=CURRENT),
        AxisConclusion("safety", "mapped", grade_code="Bsu", edition_freshness=CURRENT),
        AxisConclusion("safety", "mapped", grade_code="Bsu", edition_freshness=LEGACY),
        AxisConclusion("safety", "mapped", grade_code="Bsu", edition_freshness=UNKNOWN),
    ]
    distribution = freshness_distribution(records)["safety"]
    assert distribution["current"] == 2
    assert distribution["legacy"] == 1
    assert distribution["unknown"] == 1
    assert distribution["shares"] == {"current": 50.0, "legacy": 25.0, "unknown": 25.0}


def test_sample_sufficiency_locks_5_and_30():
    assert (MIN_NEW_EVIDENCE, LIBRARY_THICKNESS_WARNING) == (5, 30)
    thin_new = classify_sample_sufficiency(4, 100)
    assert thin_new.has_min_new is False
    assert thin_new.library_thin is False

    thin_library = classify_sample_sufficiency(5, 29)
    assert thin_library.has_min_new is True
    assert thin_library.library_thin is True
    assert thin_library.warning is not None

    healthy = classify_sample_sufficiency(30, 30)
    assert healthy.has_min_new is True
    assert healthy.library_thin is False
    assert healthy.warning is None

    with pytest.raises(ValueError):
        classify_sample_sufficiency(6, 5)


# ---------------------------------------------------------------------------
# DB record shape
# ---------------------------------------------------------------------------


def test_conclusion_records_are_upsert_ready():
    records = conclusion_records(
        ConclusionInput(conclusion_name="Csu级、Dse级、Deu级", basis_name=BASE)
    )
    by_axis = {record["axis"]: record for record in records}
    assert set(by_axis) == {"safety", "seismic", "comprehensive"}
    for record in records:
        assert record["mapping_version"] == "case-5d-v1"
        assert record["status"] in {"mapped", "unmapped", "missing", "conflict"}
        assert record["edition_freshness"] in {"current", "legacy", "unknown"}
        assert record["vote_eligible"] is True
        assert record["conflict_group_id"] is None

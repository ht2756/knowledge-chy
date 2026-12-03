"""Regression tests for safety near-tie display, neighbor negation noise, and 637 guardrails."""

from __future__ import annotations

from app.services.inference_service import (
    _extract_fact_values,
    _keyword_hit_ratio,
    _strip_negated_clauses,
)
from core.report import build_excel_conclusion
from core.rules import evaluate_case_rules

_NEAR_TIE_DIST = {
    "Asu": 0.0185,
    "Bsu": 0.0429,
    "Csu": 0.4327,
    "Dsu": 0.5058,
}
_CLEAR_DSU_DIST = {"Asu": 0.01, "Bsu": 0.04, "Csu": 0.15, "Dsu": 0.80}


def _fact_map(**overrides: str) -> dict[str, str]:
    facts = {
        "assessment.purpose_type": "房屋安全鉴定",
        "building.build_year_era": "1990_2001",
        "building.structure_type": "砖混结构",
        "damage.part": "承重墙",
        "damage.load_bearing_part": "承重墙",
        "damage.involves_load_bearing": "是",
        "crack.width_bin": ">1.5mm",
        "damage.extent_bin": "多处分散",
        "damage.trend": "持续扩展",
        "repair.active_falling_risk": "否",
    }
    facts.update(overrides)
    return facts


def _fact_rows(**overrides: str) -> list[dict[str, object]]:
    return [
        {
            "fact_key": key,
            "fact_value": {"value": value},
            "verify_status": "confirmed",
        }
        for key, value in _fact_map(**overrides).items()
    ]


def _safety_inference(
    distribution: dict[str, float],
    grade: str,
    *,
    outcome: str = "preliminary_tendency",
) -> list[dict[str, object]]:
    return [
        {
            "track": "safety",
            "tendency_grade": grade,
            "distribution": distribution,
            "sample_count": 17,
            "n_eff": 13.2,
            "outcome": outcome,
            "neighbors": [],
        }
    ]


def test_csu_dsu_near_tie_does_not_publish_single_dsu_headline() -> None:
    result = build_excel_conclusion(
        tracks=["safety"],
        facts=_fact_rows(),
        inference_tracks=_safety_inference(_NEAR_TIE_DIST, "Dsu"),
    )

    assert result["conclusion_code"] == (
        "108100101102 / 108100101103（倾向接近，待现场定级）"
    )
    assert "Csu 与 Dsu 接近" in result["conclusion_name"]
    assert "Csu 为主、Dsu 警示" in result["conclusion_name"]
    assert "整幢危险待排除" in result["severity_badge"]
    assert result["severity_badge"] != "高风险（整幢危险）"

    explanation = result["conclusion_explanation"]
    assert "地基基础" not in explanation
    assert "历史相似样本分布" not in explanation
    assert "加权后的倾向" in explanation


def test_csu_top_with_dsu_runner_up_uses_same_range_wording() -> None:
    result = build_excel_conclusion(
        tracks=["safety"],
        facts=_fact_rows(),
        inference_tracks=_safety_inference(
            {"Asu": 0.01, "Bsu": 0.04, "Csu": 0.57, "Dsu": 0.38}, "Csu"
        ),
    )

    assert result["conclusion_code"] == (
        "108100101102 / 108100101103（倾向接近，待现场定级）"
    )
    assert "Csu 为主、Dsu 警示" in result["conclusion_name"]
    assert "整幢危险待排除" in result["severity_badge"]


def test_wide_gap_dsu_is_not_demoted_by_top_probability_alone() -> None:
    result = build_excel_conclusion(
        tracks=["safety"],
        facts=_fact_rows(),
        inference_tracks=_safety_inference(
            {"Asu": 0.1001, "Bsu": 0.15, "Csu": 0.15, "Dsu": 0.5999}, "Dsu"
        ),
    )

    assert result["conclusion_code"] == "108100101103"
    assert result["severity_badge"] == "高风险（整幢危险）"


def test_exact_near_tie_boundaries_are_not_flipped_by_float_noise() -> None:
    from core.inference import is_near_tie_distribution

    assert not is_near_tie_distribution({"Csu": 0.60, "Dsu": 0.50})
    assert is_near_tie_distribution({"Csu": 0.59, "Dsu": 0.50})


def test_multi_way_tie_band_includes_all_statistically_tied_grades() -> None:
    result = build_excel_conclusion(
        tracks=["safety"],
        facts=_fact_rows(),
        inference_tracks=_safety_inference(
            {"Asu": 0.294, "Bsu": 0.235, "Csu": 0.235, "Dsu": 0.235}, "Asu"
        ),
    )

    for grade in ("Asu", "Bsu", "Csu", "Dsu"):
        assert grade in result["conclusion_name"]


def test_confirmed_whole_building_instability_keeps_dsu_headline() -> None:
    result = build_excel_conclusion(
        tracks=["safety"],
        facts=_fact_rows(**{"repair.active_falling_risk": "是"}),
        inference_tracks=_safety_inference(_NEAR_TIE_DIST, "Dsu"),
    )

    assert result["conclusion_code"] == "108100101103"
    assert result["severity_badge"] == "高风险（整幢危险）"


def test_emergency_signal_keeps_dsu_headline_without_explicit_tilt_fact() -> None:
    result = build_excel_conclusion(
        tracks=["safety"],
        facts=_fact_rows(),
        inference_tracks=_safety_inference(_NEAR_TIE_DIST, "Dsu"),
        emergency_active=True,
    )

    assert result["conclusion_code"] == "108100101103"
    assert result["severity_badge"] == "高风险（整幢危险）"


def test_affirmative_tilt_fact_keeps_dsu_headline() -> None:
    result = build_excel_conclusion(
        tracks=["safety"],
        facts=_fact_rows(**{"damage.obvious_danger_or_tilt": "有"}),
        inference_tracks=_safety_inference(_NEAR_TIE_DIST, "Dsu"),
    )

    assert result["conclusion_code"] == "108100101103"
    assert result["severity_badge"] == "高风险（整幢危险）"


def test_emergency_active_adds_prompt_even_for_clear_csu() -> None:
    result = build_excel_conclusion(
        tracks=["safety"],
        facts=_fact_rows(),
        inference_tracks=_safety_inference(
            {"Asu": 0.05, "Bsu": 0.05, "Csu": 0.70, "Dsu": 0.20}, "Csu"
        ),
        emergency_active=True,
    )

    assert result["conclusion_code"] == "108100101102"
    assert "现场应急处置提示" in result["suggestion_conclusion"]


def test_clear_dsu_keeps_single_grade_without_inventing_foundation_facts() -> None:
    result = build_excel_conclusion(
        tracks=["safety"],
        facts=_fact_rows(),
        inference_tracks=_safety_inference(_CLEAR_DSU_DIST, "Dsu"),
    )

    assert result["conclusion_code"] == "108100101103"
    assert result["severity_badge"] == "高风险（整幢危险）"
    assert "地基基础" not in result["conclusion_explanation"]
    assert "主要承重体系存在严重安全隐患" in result["conclusion_explanation"]


def test_extract_fact_values_accepts_db_and_api_rows() -> None:
    db_rows = [
        {
            "fact_key": "crack.width_bin",
            "fact_value": {"value": ">1.5mm"},
            "verify_status": "confirmed",
        }
    ]
    api_rows = [
        {"fact_key": "crack.width_bin", "value": ">1.5mm", "verify_status": "confirmed"}
    ]
    assert _extract_fact_values(db_rows) == {"crack.width_bin": ">1.5mm"}
    assert _extract_fact_values(api_rows) == {"crack.width_bin": ">1.5mm"}


def test_negative_damage_sentences_do_not_count_as_keyword_hits() -> None:
    all_negative = (
        "未见上部承重结构存在因沉降引起的裂缝和倾斜；"
        "未见主体结构构件存在因抗力不足引起的裂缝、变形等受损现象。"
    )
    filtered = _strip_negated_clauses(all_negative)
    assert "裂缝" not in filtered
    assert _keyword_hit_ratio(["裂缝", "倾斜", "沉降"], filtered) == 0.0

    mixed = "未见上部结构沉降裂缝，但承重墙存在贯通斜裂缝，宽度大于1.5mm"
    filtered_mixed = _strip_negated_clauses(mixed)
    assert "承重墙" in filtered_mixed
    assert _keyword_hit_ratio(["承重墙", "裂缝"], filtered_mixed) == 1.0

    # 常见但此前漏掉的否定形式
    for negative in (
        "地基无明显不均匀沉降",
        "未产生裂缝",
        "未发生明显地基变形和不均匀沉降",
        "未存在基础不均匀沉降造成的承重构件开裂、倾斜",
        "未 发现钢筋存在锈蚀",
        "未发现该建筑主体承重结构、围护结构及附属构件存在因材料老化、施工质量或"
        "使用不当等原因造成的裂缝",
    ):
        assert "裂缝" not in _strip_negated_clauses(negative)
        assert "沉降" not in _strip_negated_clauses(negative)

    # 肯定证据不能被同句的否定片段一起删掉
    assert "空鼓" in _strip_negated_clauses("外墙饰面砖空鼓、脱落、无渗漏")
    assert "脱落" in _strip_negated_clauses("外墙饰面砖空鼓、脱落、无渗漏")
    assert "渗漏" not in _strip_negated_clauses("外墙饰面砖空鼓、脱落、无渗漏")
    assert "斜裂缝" in _strip_negated_clauses(
        "整体结构未见明显变形但局部承重墙存在斜裂缝"
    )
    assert "开裂" in _strip_negated_clauses("墙体开裂但无脱落")
    assert "倾斜" in _strip_negated_clauses("未见裂缝但存在倾斜")
    # 无梁楼盖是结构形式，不是否定句
    assert "裂缝" in _strip_negated_clauses("无梁楼盖板底有裂缝")

    # 用户自述的否定句也不应变成检索关键词
    user_text = (
        "1995年砖混结构，承重墙有超过1.5mm的裂缝，持续扩展，没有掉块，"
        "需要做房屋安全鉴定"
    )
    filtered_user_text = _strip_negated_clauses(user_text)
    assert "掉块" not in filtered_user_text
    assert "承重墙" in filtered_user_text
    assert "裂缝" in filtered_user_text


def test_safety_rules_require_subsystem_evidence_before_dsu() -> None:
    result = evaluate_case_rules(
        tracks=["safety"],
        facts=_fact_map(),
        intent="new_case",
    )

    assert any("倾斜" in m and "沉降" in m for m in result.missing_materials)
    assert any("表 11.2.2-1" in m for m in result.missing_materials)
    assert any("第 4.3.3、5.2.2、11.2.6 条" in m for m in result.missing_materials)
    assert any("Dsu 只能作为风险上限" in note for note in result.boundary_notes)
    assert any(
        "11.1.1" in note and "11.2.9" in note for note in result.boundary_notes
    )
    assert not any("11.3" in m for m in result.missing_materials)


def test_safety_guardrail_does_not_apply_wall_wording_to_beams() -> None:
    result = evaluate_case_rules(
        tracks=["safety"],
        facts=_fact_map(
            **{
                "damage.load_bearing_part": "梁",
                "building.structure_type": "钢筋混凝土结构",
            }
        ),
        intent="new_case",
    )

    assert any("主要构件集" in m for m in result.missing_materials)
    assert not any("承重墙段" in m or "受损墙段" in m for m in result.missing_materials)


def test_safety_guardrail_fires_when_crack_width_is_unmeasurable() -> None:
    result = evaluate_case_rules(
        tracks=["safety"],
        facts=_fact_map(**{"crack.width_bin": "无法现场测得"}),
        intent="new_case",
    )

    assert any("倾斜" in m and "沉降" in m for m in result.missing_materials)


def test_emergency_guardrail_prefixes_materials_for_post_emergency() -> None:
    result = evaluate_case_rules(
        tracks=["safety"],
        facts=_fact_map(**{"repair.active_falling_risk": "是"}),
        intent="new_case",
    )

    assert any(m.startswith("待应急排险稳定后：") for m in result.missing_materials)
    assert not any(
        "Dsu 只能作为风险上限" in note for note in result.boundary_notes
    )


def test_safety_rules_keep_emergency_whole_building_path_open() -> None:
    result = evaluate_case_rules(
        tracks=["safety"],
        facts=_fact_map(**{"repair.active_falling_risk": "是"}),
        intent="new_case",
    )

    assert result.emergency_active is True
    assert not any(
        "Dsu 只能作为风险上限" in note for note in result.boundary_notes
    )

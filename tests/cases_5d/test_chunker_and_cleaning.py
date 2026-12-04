"""Focused tests for the 5D observation chunker and profile builder.

The chunker is a production port of the validated exploratory rules in
``pipeline/explore/compare_excel_chunking.py``.  These tests pin the behaviours
that the port must preserve: the 14 anti-false-kill cases, dual cleaning,
semantic block bounds, polarity-aware defect tags, and a conclusion-free
profile.
"""

from __future__ import annotations

import pytest

from core.cases_5d.chunker import (
    MAX_BLOCK_CHARS,
    MIN_BLOCK_TARGET,
    build_house_header,
    build_observations,
    extract_defect_tags,
    has_label_leakage,
    rule_self_check,
    split_semantic_blocks,
    strip_rating_clauses,
)
from core.cases_5d.profile import (
    FORBIDDEN_PROFILE_RE,
    ProfileInput,
    build_profile,
)

FORBIDDEN_WORDS = ("建议", "处理", "结论", "评级", "等级", "评为", "评定为", "符合", "不符合", "维修条件", "维修资金")

LONG_DAMAGE_DESC = (
    "外墙存在裂缝，宽度2mm，长度1.5m；"
    "楼板存在渗漏，面积约3平方米；"
    "墙体存在空鼓，面积约2平方米。"
) * 20


def _assert_no_forbidden(text: str) -> None:
    assert FORBIDDEN_PROFILE_RE.search(text) is None, text
    for word in FORBIDDEN_WORDS:
        assert word not in text, (word, text)


# ---------------------------------------------------------------------------
# 1. Rule self-check
# ---------------------------------------------------------------------------


def test_rule_self_check_has_exactly_14_passing_cases() -> None:
    cases = rule_self_check()
    assert len(cases) == 14
    assert all(case["pass"] for case in cases), [
        case for case in cases if not case["pass"]
    ]
    assert all(
        case["intercepted"] == case["expected_intercepted"]
        and case["guard_saved"] == case["expected_guard_saved"]
        for case in cases
    )


# ---------------------------------------------------------------------------
# 2. Dual cleaning
# ---------------------------------------------------------------------------


def test_dual_cleaning_strips_rating_and_pointer_but_keeps_display() -> None:
    ad = "安全性鉴定评级为Bsu级；外墙存在裂缝，宽度2mm，详见报告4.1节。"
    chunks = build_observations(ad)

    assert len(chunks) == 1
    chunk = chunks[0]
    # The raw block stays available for traceability.
    assert chunk.display_content == ad
    assert "Bsu级" in chunk.display_content
    assert "详见报告" in chunk.display_content
    # The index body has neither the rating clause nor the pointer sentence.
    assert has_label_leakage(chunk.content) is False
    assert "Bsu" not in chunk.content
    assert "详见报告" not in chunk.content
    assert "裂缝" in chunk.content
    assert "2mm" in chunk.content
    assert chunk.had_rating is True
    assert chunk.pointer_stripped is True


def test_dangerous_house_and_reliability_labels_are_leakage() -> None:
    assert has_label_leakage("D级危房")
    assert has_label_leakage("危房等级为B级")
    assert has_label_leakage("可靠性等级C级")
    cleaned, had_rating = strip_rating_clauses("危房等级为B级；外墙存在裂缝")
    assert had_rating is True
    assert "B级" not in cleaned
    assert "裂缝" in cleaned


# ---------------------------------------------------------------------------
# 3. build_observations block bounds and gates
# ---------------------------------------------------------------------------


def test_build_observations_long_text_blocks_are_bounded() -> None:
    header = build_house_header(
        structure_type="砖混结构", floors_count=6, build_year=1985
    )
    chunks = build_observations(
        LONG_DAMAGE_DESC,
        structure_type="砖混结构",
        floors_count=6,
        build_year=1985,
    )

    assert len(LONG_DAMAGE_DESC) > MAX_BLOCK_CHARS
    assert len(chunks) > 1
    assert [chunk.block_index for chunk in chunks] == list(range(len(chunks)))
    for chunk in chunks:
        # Header prefix is present and the raw block is untouched.
        assert chunk.content.startswith(f"{header}\n")
        assert not chunk.display_content.startswith(header)
        # Header adds at most len(header) + 1 to the original block.
        assert len(chunk.content) <= MAX_BLOCK_CHARS + len(header) + 1
        # A long AD must not leave a short tail after rebalancing.
        body = chunk.content[len(header) + 1:]
        assert len(body) >= MIN_BLOCK_TARGET
        assert "裂缝" in body or "渗漏" in body or "空鼓" in body
        assert chunk.had_rating is False
        assert chunk.pointer_stripped is False


def test_build_observations_does_not_let_newline_reflow_exceed_450() -> None:
    # 60 short clauses (~420 chars) fit one source block, but pointer_residual
    # re-joins them with 59 newlines and would otherwise produce a 479-char body.
    text = "外墙存在裂缝，" * 60
    assert MAX_BLOCK_CHARS < len(text) + 60
    chunks = build_observations(text)
    assert chunks
    for chunk in chunks:
        body = chunk.content.split("\n", 1)[1] if "\n" in chunk.content else chunk.content
        assert len(body) <= MAX_BLOCK_CHARS
        assert chunk.display_content == text


def test_build_observations_intercepts_pointer_only_ad() -> None:
    assert build_observations("详见报告4.1节") == []


def test_build_observations_guard_saves_short_defect() -> None:
    chunks = build_observations("墙体裂缝")

    assert len(chunks) == 1
    assert chunks[0].content.endswith("墙体裂缝")
    assert chunks[0].display_content == "墙体裂缝"
    assert chunks[0].had_rating is False
    assert chunks[0].pointer_stripped is False


def test_build_observations_returns_empty_for_blank_input() -> None:
    assert build_observations(None) == []
    assert build_observations("   ") == []


# ---------------------------------------------------------------------------
# 4. Polarity-aware defect tags
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "未见裂缝、无掉块",
        "未见外墙开裂及楼板渗水",
        "我家墙面没有裂缝",
        "没有发现裂缝",
        "未发现有裂缝",
        "未发现存在裂缝",
        "疑似裂缝",
        "裂缝待核",
        "依据《房屋裂缝检测标准》未见裂缝",
    ],
)
def test_defect_tags_ignore_negated_or_uncertain_mentions(text: str) -> None:
    assert extract_defect_tags(text) == []


def test_defect_tags_are_canonical_and_in_first_occurrence_order() -> None:
    assert extract_defect_tags("外墙空鼓开裂，存在渗漏") == ["空鼓", "裂缝", "渗漏"]
    assert extract_defect_tags("房屋出现倾斜和沉降") == ["倾斜", "沉降"]
    assert extract_defect_tags("未发现明显裂缝，但存在渗漏") == ["渗漏"]
    assert extract_defect_tags("墙体开裂") == ["裂缝"]
    assert extract_defect_tags("面层掉块") == ["脱落"]


def test_defect_tags_ignore_standard_titles() -> None:
    assert extract_defect_tags("《空鼓检测标准》外墙存在裂缝") == ["裂缝"]
    assert extract_defect_tags("依据《房屋结构综合安全性鉴定标准》，未见裂缝") == []


def test_defect_tags_handle_empty_input() -> None:
    assert extract_defect_tags(None) == []
    assert extract_defect_tags("") == []


# ---------------------------------------------------------------------------
# 5. Header
# ---------------------------------------------------------------------------


def test_build_house_header_formats_known_and_unknown_parts() -> None:
    assert (
        build_house_header(
            structure_type="砖混结构", floors_count=6, build_year=1985
        )
        == "[砖混结构|6层|1985年]"
    )
    assert build_house_header() == "[未知|未知|未知]"
    assert build_house_header(build_year_era="pre_1980") == "[未知|未知|1980年前]"
    assert build_house_header(build_year_era="1980s") == "[未知|未知|1980年代]"
    assert build_house_header(build_year_era="post_2011") == "[未知|未知|2011年后]"


# ---------------------------------------------------------------------------
# 6. Profile
# ---------------------------------------------------------------------------


def test_profile_renders_available_fields_as_prose() -> None:
    result = build_profile(
        ProfileInput(
            structure_type="砖混结构",
            floors_count=6,
            build_year=1985,
            building_area=3200,
            building_category="住宅",
            actual_use="住宅",
            design_use="住宅",
            appraisal_name="安全性",
            detection_date="2019-05-06",
            damage_desc="外墙存在裂缝，楼板渗漏。",
        )
    )

    assert "砖混结构" in result.text
    assert "地上6层" in result.text
    assert "建于1985年" in result.text
    assert "建筑面积3200平方米" in result.text
    assert "本次鉴定类型为安全性" in result.text
    assert "检测日期为2019-05-06" in result.text
    assert "裂缝" in result.text and "渗漏" in result.text
    assert result.defect_tags == ("裂缝", "渗漏")
    assert result.used_fields == (
        "structure_type",
        "floors_count",
        "build_year",
        "building_area",
        "building_category",
        "actual_use",
        "design_use",
        "appraisal_name",
        "detection_date",
        "damage_desc",
    )
    _assert_no_forbidden(result.text)


def test_profile_omits_missing_fields() -> None:
    result = build_profile(ProfileInput(structure_type="框架结构"))

    assert "检测日期" not in result.text
    assert "建筑面积" not in result.text
    assert "鉴定类型" not in result.text
    assert result.used_fields == ("structure_type",)
    assert result.defect_tags == ()
    _assert_no_forbidden(result.text)


def test_profile_falls_back_when_nothing_is_usable() -> None:
    result = build_profile(ProfileInput())

    assert result.text == "该房屋暂无可用画像字段。"
    assert result.defect_tags == ()
    assert result.used_fields == ()


def test_profile_rating_rich_damage_desc_does_not_leak() -> None:
    result = build_profile(
        ProfileInput(
            structure_type="砖混结构",
            appraisal_name="安全性鉴定评级",
            damage_desc=(
                "安全性鉴定评级为Bsu级；外墙存在裂缝，宽度2mm；"
                "结论为建议处理，符合维修条件。"
            ),
        )
    )

    _assert_no_forbidden(result.text)
    assert "Bsu" not in result.text
    assert "裂缝" in result.text
    assert result.defect_tags == ("裂缝",)
    # The unsafe appraisal label is omitted rather than rewritten.
    assert "appraisal_name" not in result.used_fields
    assert "damage_desc" in result.used_fields


def test_profile_drops_rating_laden_structure_value() -> None:
    result = build_profile(
        ProfileInput(
            structure_type="砖混结构Bsu级",
            damage_desc="外墙存在裂缝。",
        )
    )

    _assert_no_forbidden(result.text)
    assert "Bsu" not in result.text
    assert "structure_type" not in result.used_fields
    assert "裂缝" in result.text


def test_profile_drops_dangerous_house_label_from_structure() -> None:
    result = build_profile(
        ProfileInput(
            structure_type="砖混结构（D级危房）",
            damage_desc="外墙存在裂缝。",
        )
    )

    _assert_no_forbidden(result.text)
    assert "D级" not in result.text
    assert "危房" not in result.text
    assert "structure_type" not in result.used_fields


def test_profile_uses_era_and_explicit_tags() -> None:
    result = build_profile(
        ProfileInput(
            structure_type="砖木结构",
            floors_count=1,
            build_year_era="pre_1980",
            damage_desc="安全性建议处理",
        ),
        defect_tags=["裂缝", "空鼓"],
    )

    assert "建于1980年前" in result.text
    assert result.defect_tags == ("裂缝", "空鼓")
    assert result.used_fields == ("structure_type", "floors_count", "build_year_era")
    _assert_no_forbidden(result.text)


# ---------------------------------------------------------------------------
# 7. Ported block splitter stays within the advertised envelope
# ---------------------------------------------------------------------------


def test_split_semantic_blocks_respects_size_targets() -> None:
    blocks = split_semantic_blocks(LONG_DAMAGE_DESC)

    assert len(blocks) > 1
    assert all(len(block) <= MAX_BLOCK_CHARS for block in blocks)
    assert all(len(block) >= MIN_BLOCK_TARGET for block in blocks)

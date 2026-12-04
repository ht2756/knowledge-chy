"""Column-contract and mutually exclusive ingest-gate tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.cases_5d.columns import (
    APPRAISAL_AREA_KEY,
    BUILDING_AREA_KEY,
    CODE_NAME_PAIRS,
    COLUMN_SPECS,
    ColumnContractError,
    cell_value,
    column_index,
    row_to_dict,
    validate_headers,
)
from core.cases_5d.gates import (
    GateDecision,
    IngestStatus,
    classify_ingest_status,
    classify_row,
    summarize,
)

WIDTH = max(spec.index for spec in COLUMN_SPECS) + 1


def header_row() -> list[str]:
    row = [""] * WIDTH
    for spec in COLUMN_SPECS:
        row[spec.index] = spec.header
    return row


def make_row(**values: object) -> list[object]:
    row: list[object] = [None] * WIDTH
    for key, value in values.items():
        row[column_index(key)] = value
    return row


# ---------------------------------------------------------------------------
# Column contract
# ---------------------------------------------------------------------------


def test_header_contract_resolves_every_required_column():
    index = validate_headers(header_row())
    for spec in COLUMN_SPECS:
        if spec.required:
            assert index[spec.key] == spec.index


def test_code_and_name_columns_never_share_a_letter():
    for pair, (code_key, name_key) in CODE_NAME_PAIRS.items():
        code = next(spec for spec in COLUMN_SPECS if spec.key == code_key)
        name = next(spec for spec in COLUMN_SPECS if spec.key == name_key)
        assert code.kind == "code", pair
        assert name.kind == "name", pair
        assert code.letter != name.letter, pair


def test_area_columns_are_frozen():
    building = next(spec for spec in COLUMN_SPECS if spec.key == BUILDING_AREA_KEY)
    appraisal = next(spec for spec in COLUMN_SPECS if spec.key == APPRAISAL_AREA_KEY)
    assert (building.letter, building.header) == ("S", "房屋建筑面积")
    assert (appraisal.letter, appraisal.header) == ("J", "房屋鉴定面积")


def test_structure_category_type_project_use_letters():
    expected = {
        "structure_type_code": "N",
        "structure_type_name": "O",
        "building_category_code": "Q",
        "building_category_name": "R",
        "appraisal_type_code": "L",
        "appraisal_type_name": "M",
        "appraisal_slug": "AI",
        "project_type_code": "AJ",
        "project_type_name": "AK",
        "actual_use_code": "Y",
        "actual_use_name": "Z",
    }
    by_key = {spec.key: spec for spec in COLUMN_SPECS}
    assert {key: by_key[key].letter for key in expected} == expected


def test_duplicate_comprehensive_header_resolves_by_letter():
    index = validate_headers(header_row())
    assert index["comprehensive_name"] == column_index("comprehensive_name")
    assert index["comprehensive_code"] == column_index("comprehensive_code")
    assert index["comprehensive_name"] != index["comprehensive_code"]

    shifted = header_row()
    bk = column_index("comprehensive_name")
    shifted[bk] = "错误的表头"
    with pytest.raises(ColumnContractError, match="BK"):
        validate_headers(shifted)


def test_missing_required_header_raises():
    header = header_row()
    header[column_index("detection_date")] = ""
    with pytest.raises(ColumnContractError, match="房屋检测日期"):
        validate_headers(header)


def test_unique_header_outside_expected_letter_raises():
    header = header_row()
    source = column_index("floors_raw")
    # 房屋层数 is unique, but moving it still breaks the frozen letter contract
    # that cell_value/row_to_dict rely on.
    spare = column_index("suggestion_name")
    header[spare] = header[source]
    header[source] = ""
    with pytest.raises(ColumnContractError, match="房屋层数"):
        validate_headers(header)


def test_row_to_dict_and_cell_value_read_raw_cells():
    row = make_row(
        id="R1",
        detection_date="2024-06-24 00:00:00",
        structure_type_code="103",
        structure_type_name="钢筋混凝土结构",
        building_area="1500.00",
        appraisal_area="1400.00",
        comprehensive_name="Beu级",
        comprehensive_code="10910073",
    )
    assert cell_value(row, "building_area") == "1500.00"
    assert cell_value(row, "appraisal_area") == "1400.00"
    payload = row_to_dict(row)
    assert payload["id"] == "R1"
    assert payload["structure_type_code"] == "103"
    assert payload["structure_type_name"] == "钢筋混凝土结构"
    assert payload["comprehensive_name"] == "Beu级"
    assert payload["comprehensive_code"] == "10910073"


# ---------------------------------------------------------------------------
# Gates
# ---------------------------------------------------------------------------


def test_inactive_wins_over_shell():
    decision = classify_ingest_status(
        usage_status="0",
        detection_date=None,
        damage_desc=None,
        conclusion_name=None,
        return_date="2024-01-01",
    )
    assert decision.ingest_status == IngestStatus.EXCLUDED_INACTIVE.value


def test_shell_is_field_based_not_name_based():
    # A non-pingfang slug with K/AD/AF empty is a shell.
    shell = classify_ingest_status(
        usage_status="3",
        detection_date="",
        damage_desc="  ",
        conclusion_name=None,
    )
    assert shell.ingest_status == IngestStatus.EXCLUDED_SHELL.value

    # A pingfang-looking row with a damage description is NOT a shell.
    kept = classify_ingest_status(
        usage_status="3",
        detection_date=None,
        damage_desc="外墙存在裂缝",
        conclusion_name=None,
    )
    assert kept.ingest_status == IngestStatus.ACTIVE.value


def test_returned_switch_is_off_by_default():
    args = dict(
        usage_status="3",
        detection_date="2024-01-01",
        damage_desc="外墙存在裂缝",
        conclusion_name="Bsu级",
        return_date="2024-02-01",
    )
    assert classify_ingest_status(**args).ingest_status == "active"
    assert (
        classify_ingest_status(**args, exclude_returned_status3=True).ingest_status
        == "excluded_returned"
    )


def test_usage_status_float_zero_is_inactive():
    decision = classify_ingest_status(
        usage_status="0.0",
        detection_date="2024-01-01",
        damage_desc="外墙存在裂缝",
        conclusion_name="Bsu级",
    )
    assert decision.ingest_status == IngestStatus.EXCLUDED_INACTIVE.value


def test_classify_row_uses_frozen_columns():
    row = make_row(
        usage_status="3",
        detection_date="2024-06-24",
        damage_desc="外墙存在裂缝",
        conclusion_name="Bsu级",
    )
    assert classify_row(row).ingest_status == "active"

    shell_row = make_row(usage_status="3")
    assert classify_row(shell_row).ingest_status == "excluded_shell"


def test_summary_partition_invariant():
    decisions = [
        GateDecision("active", "ok"),
        GateDecision("active", "ok"),
        GateDecision("excluded_inactive", "al=0"),
        GateDecision("excluded_shell", "empty"),
        GateDecision("excluded_returned", "returned"),
    ]
    summary = summarize(decisions)
    assert summary.as_dict() == {
        "total": 5,
        "active": 2,
        "excluded_inactive": 1,
        "excluded_shell": 1,
        "excluded_returned": 1,
    }
    summary.assert_partition()


def test_summary_rejects_unknown_status():
    with pytest.raises(ValueError):
        summarize([GateDecision("not_a_status", "bad")])

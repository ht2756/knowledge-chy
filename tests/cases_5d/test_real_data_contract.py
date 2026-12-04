"""Golden contract on the local 4,000-row sample (skipped when data is absent).

These counts are the M1a baseline the plan measures: 304 inactive / 552 shell /
3,144 active, the eight axis denominators, and a 0-leakage / 0-overlong chunk
scan.  They intentionally pin behavior so a later refactor cannot silently move
the denominator or reintroduce a rating leak.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path

import openpyxl
import pytest

from core.cases_5d.chunker import (
    MAX_BLOCK_CHARS,
    build_observations,
    has_label_leakage,
)
from core.cases_5d.columns import cell_value, validate_headers
from core.cases_5d.conclusions import ConclusionInput, extract_conclusions
from core.cases_5d.gates import classify_row

DATA = Path(__file__).resolve().parents[2] / "data" / "data_small.xlsx"

pytestmark = pytest.mark.skipif(
    not DATA.exists(), reason="requires local data/data_small.xlsx"
)

AXIS_DENOMINATORS = {
    "safety": 1026,
    "seismic": 743,
    "comprehensive": 906,
    "dangerous": 223,
    "repair_fund": 1114,
    "repair_scope": 671,
    "safety_assessment": 1839,
    "condition_grade": 30,
}

AXIS_MAPPED = {
    "safety": 921,
    "seismic": 716,
    "comprehensive": 573,
    "dangerous": 214,
    "repair_fund": 1112,
    "repair_scope": 663,
    "safety_assessment": 58,
    "condition_grade": 30,
}


def _inputs(row) -> ConclusionInput:
    return ConclusionInput(
        appraisal_name=cell_value(row, "appraisal_type_name"),
        appraisal_slug=cell_value(row, "appraisal_slug"),
        basis_name=cell_value(row, "basis_name"),
        basis_code=cell_value(row, "basis_code"),
        seismic_basis=cell_value(row, "seismic_basis"),
        conclusion_code=cell_value(row, "conclusion_code"),
        conclusion_name=cell_value(row, "conclusion_name"),
        conclusion_explain=cell_value(row, "conclusion_explain"),
        check_rating=cell_value(row, "check_rating_raw"),
        safety_conclusion_name=cell_value(row, "safety_conclusion_name"),
        safety_conclusion_code=cell_value(row, "safety_conclusion_code"),
        comprehensive_name=cell_value(row, "comprehensive_name"),
        comprehensive_code=cell_value(row, "comprehensive_code"),
        dangerous_name=cell_value(row, "dangerous_name"),
        dangerous_code=cell_value(row, "dangerous_code"),
    )


def test_data_small_gates_axes_and_chunk_scan():
    workbook = openpyxl.load_workbook(DATA, read_only=True, data_only=True)
    try:
        sheet = workbook[workbook.sheetnames[0]]
        rows = sheet.iter_rows(values_only=True)
        validate_headers(next(rows))

        partitions = Counter()
        axis_status = defaultdict(Counter)
        mapped_rows = 0
        chunks = 0
        leakage = 0
        overlong = 0

        for row in rows:
            if not row or not any(
                cell is not None and str(cell).strip() for cell in row
            ):
                continue
            decision = classify_row(row)
            partitions[decision.ingest_status] += 1
            if not decision.is_active:
                continue

            conclusions = extract_conclusions(_inputs(row))
            if any(item.status == "mapped" for item in conclusions.values()):
                mapped_rows += 1
            for axis, conclusion in conclusions.items():
                axis_status[axis][conclusion.status] += 1

            damage = cell_value(row, "damage_desc")
            if damage:
                for chunk in build_observations(
                    damage, structure_type=cell_value(row, "structure_type_name")
                ):
                    chunks += 1
                    if has_label_leakage(chunk.content):
                        leakage += 1
                    body = (
                        chunk.content.split("\n", 1)[1]
                        if "\n" in chunk.content
                        else chunk.content
                    )
                    if len(body) > MAX_BLOCK_CHARS:
                        overlong += 1
    finally:
        workbook.close()

    assert dict(partitions) == {
        "excluded_inactive": 304,
        "excluded_shell": 552,
        "active": 3144,
    }
    for axis, expected in AXIS_DENOMINATORS.items():
        assert sum(axis_status[axis].values()) == expected, axis
    for axis, expected in AXIS_MAPPED.items():
        assert axis_status[axis]["mapped"] == expected, axis
    assert mapped_rows == 2915
    # P1-6 restored five fully-dropped observation blocks plus one partial
    # block: 3463 -> 3469 (case chunks 6607 -> 6613 with 3,144 profiles).
    assert chunks == 3469
    assert leakage == 0
    assert overlong == 0

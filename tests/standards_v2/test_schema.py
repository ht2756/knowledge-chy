from __future__ import annotations

import json

import pytest

from pipeline.standards.v2 import schema


def test_edition_slug_fixed_examples():
    assert schema.edition_slug("DB11/T 637-2024") == "DB11_T_637-2024"
    assert schema.edition_slug("京建发〔2010〕272号") == "京建发_2010_272号"
    assert schema.edition_slug("建村函〔2019〕200号") == "建村函_2019_200号"
    assert schema.edition_slug("JGJ 125-2016") == "JGJ_125-2016"
    assert schema.edition_slug("GB 55021-2021") == "GB_55021-2021"


def test_edition_slug_collapses_and_drops_illegal_chars():
    assert schema.edition_slug("  DB11 /  T  637-2024  ") == "DB11_T_637-2024"
    assert schema.edition_slug("DB11/637-2015（局部修订）") == "DB11_637-2015局部修订"
    assert schema.edition_slug("") == "unknown_edition"


def test_output_file_constants():
    assert schema.OUTPUT_FILES == (
        "elements.json", "page_coverage.json",
        "anomaly_queue.json", "review_ledger.json")
    assert schema.EXTRACTOR_VERSION == "v2.0.0"


def test_guard_out_dir_refuses_v1(repo_root):
    with pytest.raises(ValueError):
        schema.guard_out_dir(repo_root / "data" / "standards_work" / "elements")
    with pytest.raises(ValueError):
        schema.guard_out_dir(repo_root / "data" / "standards_work" / "elements" / "x")
    target = repo_root / "data" / "standards_work" / "elements_v2" / "x"
    assert schema.guard_out_dir(target) == target.resolve()


def test_anomaly_item_fields():
    item = schema.anomaly(schema.ANOM_SWALLOWED_CLAUSE, schema.SEVERITY_ERROR,
                          "detail", part="正文", clause_no="1.0.1", page=3,
                          suggested_action="split")
    assert set(item) == {"type", "severity", "part", "clause_no", "page",
                         "detail", "suggested_action", "source"}
    assert item["source"] == schema.SOURCE_EXTRACT
    json.dumps(item, ensure_ascii=False)


def test_cn2int_and_clause_no():
    assert schema.cn2int("十") == 10
    assert schema.cn2int("二十三") == 23
    assert schema.cn2int("一百零二") == 102
    assert schema.is_numeric_clause_no("1.0.1")
    assert not schema.is_numeric_clause_no("第1条")

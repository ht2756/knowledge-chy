from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from pipeline.standards.v2 import schema
from pipeline.standards.v2.check import (check_and_write, check_edition,
                                         check_toc, main)


def _clause(no: str, page: int, text: str | None = None) -> dict:
    text = text or f"{no} 测试条文内容。"
    return {
        "clause_no": no,
        "part": schema.PART_BODY,
        "synthetic_id": False,
        "parent_id": no.rsplit(".", 1)[0],
        "heading": "测试条文内容。",
        "raw_text": text,
        "clean_text": text,
        "text_sha256": schema.text_sha256(text),
        "page_from": page,
        "page_to": page,
        "book_page_from": page,
        "book_page_to": page,
        "page_spans": [{"page": page, "bbox": [72, 80, 500, 100]}],
        "tables": [],
        "cross_refs": [],
        "is_mandatory": None,
        "extraction_source": schema.EXTRACTION_TEXT_LAYER,
        "needs_review": False,
    }


def base_elements() -> dict:
    return {
        "metadata": {
            "edition_id": "GB 55021-2021",
            "standard_code": "GB 55021-2021",
            "name_zh": "既有建筑鉴定与加固通用规范",
            "page_count": 3,
            "doc_type": schema.DOC_ENGINEERING,
            "source_pdf_sha256": "a" * 64,
            "part_boundaries": {"body_start_page": 2,
                                "explanation_start_page": None},
        },
        "chapters": [
            {"level": "chapter", "id": "1", "title": "总则",
             "part": schema.PART_BODY, "toc_page": 1, "body_page": 2},
            {"level": "chapter", "id": "2", "title": "基本规定",
             "part": schema.PART_BODY, "toc_page": 1, "body_page": 3},
        ],
        "appendices": [],
        "clauses": [_clause("1.0.1", 2), _clause("1.0.2", 2), _clause("2.0.1", 3)],
        "tables": [{
            "table_no": "2.0.1", "title": "安全性鉴定评级标准",
            "parent_clause_no": "2.0.1", "part": schema.PART_BODY,
            "page_from": 3, "page_to": 3,
            "headers": [["等级", "含义"]],
            "rows_json": [["A", "安全"], ["B", "基本安全"]],
            "markdown": "| 等级 | 含义 |\n| --- | --- |\n| A | 安全 |",
            "units": [], "footnotes": ["注：1 表中等级按最不利原则确定。"],
            "bbox": [72, 120, 500, 200], "caption_found": True,
            "continued_from": [], "column_count": 2, "has_note_marker": True,
        }],
        "toc": {"pages": [1], "entries": [
            {"level": "chapter", "id": "1", "title": "总则", "physical_page": 1},
            {"level": "chapter", "id": "2", "title": "基本规定", "physical_page": 1},
        ]},
    }


def base_coverage() -> dict:
    pages = []
    for page in (1, 2, 3):
        pages.append({
            "page": page,
            "role": schema.ROLE_COVER if page == 1 else schema.ROLE_BODY,
            "part": "" if page == 1 else schema.PART_BODY,
            "extraction": schema.EXTRACTION_TEXT_LAYER,
            "readable": schema.READABLE,
            "char_count": 100,
            "double_spread": False,
            "book_page": page,
            "clause_nos": [],
        })
    return {"edition_id": "GB 55021-2021", "page_count": 3, "pages": pages}


def seal_ledger(ledger: dict) -> dict:
    payload = {key: value for key, value in ledger.items() if key != "ledger_sha256"}
    ledger["ledger_sha256"] = hashlib.sha256(
        schema.canonical_json(payload).encode("utf-8")).hexdigest()
    return ledger


def base_ledger(elements: dict) -> dict:
    return seal_ledger({
        "edition_id": "GB 55021-2021",
        "standard_code": "GB 55021-2021",
        "doc_type": schema.DOC_ENGINEERING,
        "source_pdf_sha256": "a" * 64,
        "page_count": 3,
        "pages": [{"page": page, "state": schema.READABLE,
                   "verified": False, "reviewed_by": "", "reviewed_on": None,
                   "ai_diff_note": None} for page in (1, 2, 3)],
        "clauses": [{"clause_no": c["clause_no"], "part": c["part"],
                     "text_sha256": c["text_sha256"],
                     "page_from": c["page_from"], "page_to": c["page_to"],
                     "verified": False, "reviewed_by": "", "reviewed_on": None,
                     "ai_diff_note": None} for c in elements["clauses"]],
        "verified_count": 0,
    })


def write_edition(directory: Path, elements: dict, coverage: dict,
                  ledger: dict) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    schema.write_json(directory / schema.ELEMENTS_FILE, elements)
    schema.write_json(directory / schema.PAGE_COVERAGE_FILE, coverage)
    schema.write_json(directory / schema.ANOMALY_QUEUE_FILE,
                      {"edition_id": "x", "items": []})
    schema.write_json(directory / schema.REVIEW_LEDGER_FILE, ledger)
    return directory


@pytest.fixture
def edition(workdir):
    elements = base_elements()
    coverage = base_coverage()
    ledger = base_ledger(elements)
    directory = write_edition(workdir / "GB_55021-2021", elements, coverage, ledger)
    return {"dir": directory, "elements": elements, "coverage": coverage,
            "ledger": ledger}


def test_all_checks_pass(edition):
    result = check_edition(edition["dir"])
    assert {n: c["status"] for n, c in result["checks"].items()} == {
        1: "pass", 2: "pass", 3: "pass", 4: "pass", 5: "pass", 6: "pass",
        7: "pass"}
    assert result["items"] == []


def test_check1_page_missing(edition):
    coverage = copy.deepcopy(edition["coverage"])
    coverage["pages"] = [p for p in coverage["pages"] if p["page"] != 2]
    ledger = base_ledger(edition["elements"])
    directory = write_edition(edition["dir"].parent / "bad1", edition["elements"],
                              coverage, ledger)
    result = check_edition(directory)
    assert result["checks"][1]["status"] == "fail"
    assert any(item["type"] == schema.ANOM_PAGE_COVERAGE
               for item in result["checks"][1]["items"])


def test_check2_toc_entry_missing_in_body(edition):
    elements = copy.deepcopy(edition["elements"])
    elements["toc"]["entries"].append(
        {"level": "chapter", "id": "3", "title": "调查与检测", "physical_page": 1})
    directory = write_edition(edition["dir"].parent / "bad2", elements,
                              edition["coverage"], base_ledger(elements))
    result = check_edition(directory)
    assert result["checks"][2]["status"] == "fail"
    assert any(item["type"] == schema.ANOM_TOC_MISMATCH
               for item in result["checks"][2]["items"])


def test_check3_clause_gap(edition):
    elements = copy.deepcopy(edition["elements"])
    elements["clauses"][1]["clause_no"] = "1.0.4"
    elements["clauses"][1]["clean_text"] = "1.0.4 测试条文内容。"
    elements["clauses"][1]["raw_text"] = "1.0.4 测试条文内容。"
    elements["clauses"][1]["text_sha256"] = schema.text_sha256("1.0.4 测试条文内容。")
    directory = write_edition(edition["dir"].parent / "bad3", elements,
                              edition["coverage"], base_ledger(elements))
    result = check_edition(directory)
    assert result["checks"][3]["status"] == "warn"
    assert any(item["type"] == schema.ANOM_CLAUSE_GAP
               for item in result["checks"][3]["items"])


def test_check4_swallowed_clause(edition):
    elements = copy.deepcopy(edition["elements"])
    elements["clauses"][0]["clean_text"] += "\n1. o. 2 既有建筑必须执行本规范。"
    directory = write_edition(edition["dir"].parent / "bad4", elements,
                              edition["coverage"], base_ledger(elements))
    result = check_edition(directory)
    assert result["checks"][4]["status"] == "fail"
    assert any(item["type"] == schema.ANOM_SWALLOWED_CLAUSE
               for item in result["checks"][4]["items"])


def test_check5_table_column_misalignment(edition):
    elements = copy.deepcopy(edition["elements"])
    elements["tables"][0]["rows_json"].append(["C"])
    directory = write_edition(edition["dir"].parent / "bad5", elements,
                              edition["coverage"], base_ledger(elements))
    result = check_edition(directory)
    assert result["checks"][5]["status"] == "warn"
    assert any(item["type"] == schema.ANOM_TABLE_INCOMPLETE
               for item in result["checks"][5]["items"])


def test_check5_duplicate_table_no(edition):
    elements = copy.deepcopy(edition["elements"])
    duplicate = copy.deepcopy(elements["tables"][0])
    elements["tables"].append(duplicate)
    directory = write_edition(edition["dir"].parent / "bad5b", elements,
                              edition["coverage"], base_ledger(elements))
    result = check_edition(directory)
    assert result["checks"][5]["status"] == "fail"


def test_check6_body_clause_after_explanation_boundary(edition):
    elements = copy.deepcopy(edition["elements"])
    elements["metadata"]["part_boundaries"]["explanation_start_page"] = 2
    explanation = _clause("1.0.1", 2, "1.0.1 本条说明制定目的。")
    explanation["part"] = schema.PART_EXPLANATION
    elements["clauses"].append(explanation)
    directory = write_edition(edition["dir"].parent / "bad6", elements,
                              edition["coverage"], base_ledger(elements))
    result = check_edition(directory)
    assert result["checks"][6]["status"] == "fail"
    assert any(item["type"] in (schema.ANOM_PART_BOUNDARY, schema.ANOM_PART_MIXIN)
               for item in result["checks"][6]["items"])


def test_check6_rejects_auto_verified_ledger(edition):
    ledger = copy.deepcopy(edition["ledger"])
    ledger["clauses"][0]["verified"] = True
    ledger["clauses"][0]["reviewed_by"] = ""
    seal_ledger(ledger)
    directory = write_edition(edition["dir"].parent / "bad6b", edition["elements"],
                              edition["coverage"], ledger)
    result = check_edition(directory)
    assert result["checks"][6]["status"] == "fail"
    assert any(item["type"] == schema.ANOM_LEDGER_UNVERIFIED
               for item in result["checks"][6]["items"])


def test_check_and_write_merges_queue_and_report(edition):
    result = check_and_write(edition["dir"])
    assert result["report_path"].exists()
    queue = json.loads((edition["dir"] / schema.ANOMALY_QUEUE_FILE)
                       .read_text(encoding="utf-8"))
    assert all(item["source"] in (schema.SOURCE_CHECK, schema.SOURCE_EXTRACT)
               for item in queue["items"])
    assert result["errors"] == 0


def test_cli_exit_codes(edition, capsys):
    assert main(["--dir", str(edition["dir"])]) == 0
    coverage = copy.deepcopy(edition["coverage"])
    coverage["pages"] = coverage["pages"][:2]
    directory = write_edition(edition["dir"].parent / "bad_exit",
                              edition["elements"], coverage,
                              base_ledger(edition["elements"]))
    assert main(["--dir", str(directory)]) == 1


def test_toc_incomplete_warns_for_engineering():
    elements = base_elements()
    elements["toc"]["entries"] = [
        {"level": "section", "id": "2.1", "title": "术语", "physical_page": 1},
    ]
    items = check_toc(elements)
    warns = [item for item in items if item["severity"] == schema.SEVERITY_WARN]
    assert any(item["type"] == schema.ANOM_TOC_MISSING for item in warns)
    assert any(item["type"] == schema.ANOM_TOC_MISMATCH for item in warns)

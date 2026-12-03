from __future__ import annotations

import json

from pipeline.standards.v2 import schema
from pipeline.standards.v2.check import check_swallowed, check_tables
from pipeline.standards.v2.extract import (_dedupe_table_numbers,
                                           _join_number_fragments,
                                           detect_doc_type, extract_document)
from pipeline.standards.v2.page_profile import TextLine, profile_pdf


def _line(text: str, y: float = 100.0, page: int = 1) -> TextLine:
    return TextLine(text=text, bbox=(72.0, y, 520.0, y + 14), page=page)


# 1. 路由 ---------------------------------------------------------------
def test_partial_revision_only_for_ledger_or_short_file():
    assert detect_doc_type("GB 50011-2001", "a.pdf", ["局部修订说明"],
                           page_count=171)[0] == schema.DOC_ENGINEERING
    assert detect_doc_type("GB 50010-2010", "2024年局部修订条文.pdf", [],
                           page_count=40)[0] == schema.DOC_PARTIAL
    assert detect_doc_type("DB11/T 637-2015", "a.pdf", [],
                           page_count=500,
                           inventory_role="partial_revision")[0] == schema.DOC_PARTIAL


def test_old_style_national_standard_routes_engineering():
    doc_type, _, _ = detect_doc_type(
        "GB 50165-1992", "古建筑木结构.pdf",
        ["第一章 总则", "第 1.0.1 条 为保护古建筑，制定本规范。"])
    assert doc_type == schema.DOC_ENGINEERING


# 2. 二级条号兜底 --------------------------------------------------------
def test_two_level_clause_fallback(workdir, make_pdf):
    pdf = make_pdf("two_level.pdf", [
        ["GB/T 21431-2023 测试规范", "1 范围", "本文件规定了测试方法。"],
        ["3 术语和定义", "3.1 术语甲", "术语甲的定义。", "3.2 术语乙", "术语乙的定义。"],
        ["4 检测要求", "4.1 一般要求", "检测应按本节执行。", "4.2 抽样要求", "抽样应随机。"],
    ])
    result, _ = extract_document(pdf, "GB/T 21431-2023",
                                 out_root=workdir / "out")
    numbers = {c["clause_no"] for c in result["elements"]["clauses"]}
    assert {"3.1", "3.2", "4.1", "4.2"} <= numbers


# 3. body_start 与附录误判 -------------------------------------------------
def test_body_start_skips_toc_and_english_contents(workdir, make_pdf):
    pdf = make_pdf("body_start.pdf", [
        ["测试标准", "2024"],
        ["目  次", "1 总则................1", "附录A 记录表................2"],
        ["C o n t e n t s", "1 G e n e r a l P r o v i s i o n s........1"],
        ["1 总 则", "1.0.1 为规范测试，制定本标准。"],
    ])
    profiles = profile_pdf(pdf, enable_ocr=False)
    assert profiles["boundaries"]["body_start_page"] == 4
    roles = {r.physical_page: r.role for r in profiles["regions"]}
    assert roles[2] == schema.ROLE_TOC
    assert roles[3] == schema.ROLE_TOC
    assert roles[4] != schema.ROLE_APPENDIX


# 4. 目录英文/乱码过滤 ----------------------------------------------------
def test_toc_filters_english_and_noise(workdir, make_pdf):
    pdf = make_pdf("toc.pdf", [
        ["目  次", "1 总则................1", "2 结构................2"],
        ["Contents", "1 General Provisions................1",
         "S$ 砌体结构pp................2"],
        ["1 总 则", "1.0.1 为规范测试，制定本标准。"],
    ])
    result, _ = extract_document(pdf, "GB 50000-2020",
                                 out_root=workdir / "out")
    entries = result["elements"]["toc"]["entries"]
    titles = [e["title"] for e in entries]
    assert "总则" in titles
    assert not any("General" in t for t in titles)
    assert all(e["id"] != "S$" for e in entries)


# 5. swallowed_clause 误报 ------------------------------------------------
def _elements(clause_no: str, text: str) -> dict:
    return {"clauses": [{"clause_no": clause_no, "part": "正文",
                         "clean_text": text, "page_from": 1}]}


def test_swallowed_ignores_own_number_and_references():
    elements = _elements(
        "10.1.2",
        "10. 1. 2 本章规定如下。\n应符合表10. l. 2 的规定。\n"
        "还应符合第3. o. 5 条的要求。\n(10. l. 2-1)")
    items = check_swallowed(elements)
    assert not [i for i in items if i["type"] == schema.ANOM_SWALLOWED_CLAUSE]


def test_swallowed_keeps_true_swallowed_clause():
    elements = _elements("4.0.1",
                         "4.0.1 永久荷载应包括下列内容。\n4. O. 2 可变荷载应包括下列内容。")
    items = check_swallowed(elements)
    assert any(i["type"] == schema.ANOM_SWALLOWED_CLAUSE
               and i["severity"] == schema.SEVERITY_ERROR for i in items)


# 6. 表格重号 -------------------------------------------------------------
def test_table_duplicates_get_suffix_and_warn():
    from pipeline.standards.v2.extract import ParsedDoc
    parsed = ParsedDoc()
    tables = [
        {"table_no": "3.1", "part": "正文", "page_from": 10, "page_to": 10},
        {"table_no": "3.1", "part": "正文", "page_from": 40, "page_to": 40},
    ]
    _dedupe_table_numbers(tables, parsed)
    assert tables[1]["table_no"] == "3.1〔2〕"
    assert any(i["type"] == schema.ANOM_TABLE_DUPLICATE
               and i["severity"] == schema.SEVERITY_WARN
               for i in parsed.anomalies)
    items = check_tables({"tables": tables})
    assert not [i for i in items if i["type"] == schema.ANOM_TABLE_DUPLICATE
                and i["severity"] == schema.SEVERITY_ERROR]


# 7. 数字碎片拼接 + synthetic 兜底 ---------------------------------------
def test_join_number_fragments():
    lines = [_line("3."), _line("3"), _line("接闪器 air-termination")]
    joined = _join_number_fragments(lines)
    assert joined[0].text == "3.3 接闪器 air-termination"
    lines = [_line("1 ．O"), _line("．1"), _line("为了规范测试")]
    assert _join_number_fragments(lines)[0].text == "1．O．1 为了规范测试"


def test_synthetic_blocks_when_text_layer_has_no_numbers(workdir, make_pdf):
    pdf = make_pdf("synthetic.pdf", [
        ["测试标准", "2020"],
        ["第一章 总 则", "为规范测试工作，保证测试质量，制定本标准。",
         "本标准适用于房屋建筑工程的现场检测与质量验收。",
         "检测工作应遵循科学、公正、准确的原则。",
         "检测机构应具备相应的资质和能力。"],
    ])
    result, _ = extract_document(pdf, "GB 50165-1992",
                                 out_root=workdir / "out")
    clauses = result["elements"]["clauses"]
    assert clauses
    assert all(c["synthetic_id"] for c in clauses)
    assert all(c["clause_no"].startswith("S") for c in clauses)
    types = {i["type"] for i in result["anomaly_queue"]["items"]}
    assert schema.ANOM_TEXT_LAYER_UNREADABLE in types

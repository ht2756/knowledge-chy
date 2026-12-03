from __future__ import annotations

import json

import fitz

from pipeline.standards.v2 import schema
from pipeline.standards.v2.check import (DIRTY_TEXT_LAYER, _dirty_hits,
                                         check_dirty_text_layer)
from pipeline.standards.v2.extract import (_clause_head, _compress_empty_columns,
                                           _line_after_table, _line_in_table,
                                           _table_box_index, analyze_document,
                                           load_inventory_entry)
from pipeline.standards.v2.page_profile import TextLine


def _line(text: str, y: float, page: int = 1) -> TextLine:
    return TextLine(text=text, bbox=(72.0, y, 500.0, y + 14), page=page)


def test_line_after_table_stops_at_next_table_caption():
    lines = [
        _line("注：1 表中数值为设计值。", 310),
        _line("2 表中未列情况应另行分析。", 330),
        _line("表B. 0. 2-2 下一张表", 350),
        _line("检验项目", 370),
    ]
    notes, marker = _line_after_table(lines, [0, 100, 520, 300])
    assert marker is True
    assert notes == ["注：1 表中数值为设计值。", "2 表中未列情况应另行分析。"]


def test_line_after_table_stops_at_following_clause_and_section():
    for follow in ("3.5.7  经抗震鉴定为Cse 级和Dse 级的房屋建筑", "3.6  综合安全性鉴定评级"):
        notes, _ = _line_after_table(
            [_line("注：1 表中数值为设计值。", 310), _line(follow, 330)],
            [0, 100, 520, 300])
        assert notes == ["注：1 表中数值为设计值。"], follow


def test_line_after_table_stops_after_single_unnumbered_note():
    notes, _ = _line_after_table(
        [_line("注:上部砖房部分的层高,不宜超过3.6m。", 310),
         _line("1  后续正文款:应按现行标准执行。", 330)],
        [0, 100, 520, 300])
    assert notes == ["注:上部砖房部分的层高,不宜超过3.6m。"]
    # 项号 1) 同样截断
    notes, _ = _line_after_table(
        [_line("注:上部砖房部分的层高,不宜超过3.6m。", 310),
         _line("1)后续正文项", 330)],
        [0, 100, 520, 300])
    assert notes == ["注:上部砖房部分的层高,不宜超过3.6m。"]


def test_line_after_table_keeps_numbered_note_items():
    notes, _ = _line_after_table(
        [_line("注1  表中数值为设计值。", 310),
         _line("1  本行属于注内编号项。", 330)],
        [0, 100, 520, 300])
    assert notes == ["注1  表中数值为设计值。", "1  本行属于注内编号项。"]


def test_dirty_text_layer_ignores_legal_numeric_ranges():
    assert DIRTY_TEXT_LAYER.search("3~8") is None
    assert DIRTY_TEXT_LAYER.search("1989~2001") is None
    assert DIRTY_TEXT_LAYER.search("~2200") is not None
    assert DIRTY_TEXT_LAYER.search("~15") is not None
    assert DIRTY_TEXT_LAYER.search("士2") is not None


def test_dirty_hits_ignores_legal_unit_ranges():
    for text in ("2002 年~2010 年", "3.9m~7.2m", "300mm~400mm",
                 "0.10%~0.15%", "1 个 ~2 个", "7 度~9 度"):
        assert _dirty_hits(text) == [], text
    assert _dirty_hits("~2200")
    assert _dirty_hits("(23 士2)°C")


def test_clause_head_rejects_zero_chapter_numbers():
    assert _clause_head("0.25.8 竖向400", schema.DOC_ENGINEERING) is None
    assert _clause_head("0.20.6  竖向400", schema.DOC_ENGINEERING) is None
    head = _clause_head("3.5.7  经抗震鉴定为Cse 级", schema.DOC_ENGINEERING)
    assert head is not None and head[0] == "3.5.7"


def test_compress_empty_columns_drops_ghost_columns():
    headers = [["检查项目", "结构类别", "", "", "", "", "", "顶点位移", ""]]
    rows = [["结构侧移", "混凝土", "单层", "", "", "", "", ">H/180", ""],
            ["", "", "多层", "", "", "", "", ">H/150", ""]]
    new_headers, new_rows = _compress_empty_columns(headers, rows)
    assert new_headers == [["检查项目", "结构类别", "", "顶点位移"]]
    assert new_rows == [["结构侧移", "混凝土", "单层", ">H/180"],
                        ["", "", "多层", ">H/150"]]
    assert new_rows[0][-1].startswith(">H/180")


def test_table_boxes_are_indexed_per_page():
    tables = [{"page_from": 1, "page_to": 2, "bbox": [0, 100, 520, 200],
               "page_bboxes": {1: [0, 100, 520, 200], 2: [0, 50, 520, 150]}}]
    index = _table_box_index(tables)
    assert set(index) == {1, 2}
    assert _line_in_table(_line("表内文字", 120, page=2), index)
    assert not _line_in_table(_line("表外文字", 400, page=2), index)


def test_inventory_backfills_name_and_status(workdir, make_pdf):
    inventory = workdir / "inventory.json"
    inventory.write_text(json.dumps({"editions": [{
        "edition_id": "GB 55021-2021",
        "name_zh": "既有建筑鉴定与加固通用规范（台账）",
        "status": "current",
        "files": [{"file_sha256": "f" * 64}],
    }]}, ensure_ascii=False), encoding="utf-8")

    entry = load_inventory_entry(inventory, "GB 55021-2021")
    assert entry and entry["name_zh"].endswith("（台账）")
    assert load_inventory_entry(inventory, "unknown", "f" * 64) == entry

    pdf = make_pdf("inventory.pdf", [
        ["GB 55021-2021", "既有建筑鉴定与加固通用规范"],
        ["1 总则", "1.0.1 为保障既有建筑质量、安全，制定本规范。"],
    ])
    result = analyze_document(pdf, "GB 55021-2021", inventory=inventory)
    metadata = result["elements"]["metadata"]
    assert metadata["name_zh"] == "既有建筑鉴定与加固通用规范（台账）"
    assert metadata["status"] == "current"


def test_table_cell_text_is_removed_from_clause_clean_text(workdir):
    path = workdir / "table_text.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 90), "GB 55021-2021", fontname="china-s", fontsize=12)
    page.insert_text((72, 130), "1 总则", fontname="china-s", fontsize=12)
    page.insert_text((72, 160), "1.0.1 结构构件安全性应按表 1.0.1 确定。",
                     fontname="china-s", fontsize=12)
    page.insert_text((72, 190), "表 1.0.1 安全性等级", fontname="china-s", fontsize=10)
    xs = (72, 190, 310, 430, 520)
    top, row_h = 210, 28
    rows = [["等级", "含义", "处理", "备注"], ["A", "安全", "无", "单元格甲"]]
    for i in range(len(rows) + 1):
        page.draw_line((xs[0], top + i * row_h), (xs[-1], top + i * row_h),
                       color=(0, 0, 0), width=1)
    for x in xs:
        page.draw_line((x, top), (x, top + len(rows) * row_h), color=(0, 0, 0), width=1)
    for r, row in enumerate(rows):
        for c, cell in enumerate(row):
            page.insert_text((xs[c] + 8, top + row_h * r + 20), cell,
                             fontname="china-s", fontsize=10)
    doc.save(str(path))
    doc.close()

    result = analyze_document(path, "GB 55021-2021")
    clause = next(c for c in result["elements"]["clauses"] if c["clause_no"] == "1.0.1")
    assert "单元格甲" in clause["raw_text"]
    assert "单元格甲" not in clause["clean_text"]


def test_check_dirty_text_layer_marks_needs_review():
    elements = {"clauses": [{
        "clause_no": "B.0.2", "part": schema.PART_APPENDIX,
        "clean_text": "(23 士2)°C ;;,,14 多17 诊2.5", "page_from": 40,
    }], "tables": []}
    items = check_dirty_text_layer(elements)
    assert len(items) == 1
    assert items[0]["type"] == schema.ANOM_DIRTY_TEXT_LAYER
    assert items[0]["needs_review"] is True
    assert items[0]["severity"] == schema.SEVERITY_WARN

    clean = {"clauses": [{"clause_no": "1.0.1", "part": schema.PART_BODY,
                          "clean_text": "结构安全等级为 Bsu 级。", "page_from": 1}],
             "tables": []}
    assert check_dirty_text_layer(clean) == []


def test_repeated_clause_number_merges_page_break_continuation(workdir, make_pdf):
    pdf = make_pdf("dup_numeric.pdf", [
        ["1 总则", "1.0.1 应按表"],
        ["1.0.1 中规定的内容执行。", "1.0.2 第二条条文。"],
    ])
    from pipeline.standards.v2.extract import extract_document
    result, _ = extract_document(pdf, "GB 55021-2021",
                                 out_root=workdir / "out")
    clauses = result["elements"]["clauses"]
    assert [c["clause_no"] for c in clauses].count("1.0.1") == 1
    clause = next(c for c in clauses if c["clause_no"] == "1.0.1")
    assert "中规定的内容执行" in clause["clean_text"]
    assert (clause["page_from"], clause["page_to"]) == (1, 2)
    assert any(item["type"] == schema.ANOM_CLAUSE_REPEAT_MERGED
               for item in result["anomaly_queue"]["items"])


def test_repeated_clause_number_merges_article_reference(workdir, make_pdf):
    pdf = make_pdf("dup_ref.pdf", [
        ["GB 55021-2021 测试规范", "1 总则", "1.0.1 第一条。", "1.0.2 第二条应"],
        ["第 1.0.2 条规定的项目评级外，尚应符合下列规定。",
         "2 基本规定", "2.0.1 基本条文。"],
    ])
    from pipeline.standards.v2.extract import extract_document
    result, _ = extract_document(pdf, "GB 55021-2021",
                                 out_root=workdir / "out")
    clauses = result["elements"]["clauses"]
    assert [c["clause_no"] for c in clauses].count("1.0.2") == 1
    clause = next(c for c in clauses if c["clause_no"] == "1.0.2")
    assert "第 1.0.2 条规定的项目评级外" in clause["clean_text"]
    assert clause["page_to"] == 2


def test_repeated_policy_article_merged(workdir, make_pdf):
    pdf = make_pdf("dup_policy.pdf", [
        ["第一条 总则内容。", "第二条 应遵守第一条的规定。"],
        ["第一条规定的行为，应当制止。"],
    ])
    from pipeline.standards.v2.extract import extract_document
    result, _ = extract_document(pdf, "京建发〔2010〕272号",
                                 out_root=workdir / "out")
    assert result["doc_type"] == schema.DOC_POLICY
    clauses = result["elements"]["clauses"]
    assert [c["clause_no"] for c in clauses] == ["第一条", "第二条"]
    assert "第一条规定的行为" in clauses[0]["clean_text"]

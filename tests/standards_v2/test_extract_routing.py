from __future__ import annotations

import json

import fitz

from pipeline.standards.v2 import schema
from pipeline.standards.v2.check import check_edition
from pipeline.standards.v2.extract import (analyze_document, detect_doc_type,
                                           _normalize_table_caption)


def test_detect_doc_type_routes():
    assert detect_doc_type("GB 55021-2021", "a.pdf",
                           ["1 总则", "1.0.1 为保障安全，制定本规范。"])[0] == schema.DOC_ENGINEERING
    assert detect_doc_type("京建发〔2010〕272号", "a.pdf",
                           ["第一章 总则", "第一条 为加强管理，制定本办法。"])[0] == schema.DOC_POLICY
    assert detect_doc_type("建村函〔2019〕200号", "农村住房技术导则.pdf",
                           ["一、总则", "（一）目的", "为规范鉴定，制定本导则。"])[0] == schema.DOC_UNNUMBERED
    assert detect_doc_type("DB11/T 637-2015（局部修订）", "a.pdf", [],
                           page_count=40)[0] == schema.DOC_PARTIAL


def test_engineering_standard_parts_mandatory_and_toc(make_pdf):
    pdf = make_pdf("gb55021.pdf", [
        ["GB 55021-2021", "既有建筑鉴定与加固通用规范"],
        ["目 次", "1 总则 ................ 1", "2 基本规定 ................ 2"],
        ["1 总则", "1.0.1 为保障既有建筑质量、安全，制定本规范。",
         "1. o. 2 既有建筑的检测、鉴定和加固必须执行本规范。",
         "1.0.3 既有建筑的鉴定与加固，应遵循先检测、鉴定，后加固设计、施工与验收的原则。",
         "1.0.4 工程建设所采用的技术方法和措施是否符合本规范要求，由相关责任主体判定。"],
        ["2 基本规定", "2.0.1 既有建筑应定期进行安全性检查，并应依据检查结果，及时采取相应措施。"],
        ["条 文 说 明", "1 总则", "1.0.1 本条说明制定本规范的目的。",
         "1.0.2 本条强调检测、鉴定和加固的强制性。"],
        ["2 基本规定", "2.0.1 定期检查是保证安全的重要措施。"],
    ])
    result = analyze_document(pdf, "GB 55021-2021")
    elements = result["elements"]
    assert result["doc_type"] == schema.DOC_ENGINEERING
    assert elements["metadata"]["page_count"] == 6
    assert elements["metadata"]["standard_code"] == "GB 55021-2021"

    by_key = {(c["part"], c["clause_no"]): c for c in elements["clauses"]}
    assert set(by_key) >= {
        ("正文", "1.0.1"), ("正文", "1.0.2"), ("正文", "1.0.3"),
        ("正文", "1.0.4"), ("正文", "2.0.1"),
        ("条文说明", "1.0.1"), ("条文说明", "1.0.2"), ("条文说明", "2.0.1"),
    }
    # 1. o. 2 必须被拆成独立条文，原文保留
    assert "1. o. 2" in by_key[("正文", "1.0.2")]["raw_text"]
    assert by_key[("正文", "1.0.2")]["clean_text"].startswith("1. o. 2")
    # GB 55xxx 正文全条强制；条文说明不标强制
    assert by_key[("正文", "1.0.1")]["is_mandatory"] is True
    assert by_key[("正文", "2.0.1")]["is_mandatory"] is True
    assert by_key[("条文说明", "1.0.1")]["is_mandatory"] is None

    toc_entries = {(e["level"], e["id"]) for e in elements["toc"]["entries"]}
    assert ("chapter", "1") in toc_entries and ("chapter", "2") in toc_entries
    assert elements["metadata"]["part_boundaries"]["explanation_start_page"] == 5
    assert [p["page"] for p in result["page_coverage"]["pages"]] == [1, 2, 3, 4, 5, 6]
    assert result["page_coverage"]["pages"][2]["clause_nos"] == [
        "1.0.1", "1.0.2", "1.0.3", "1.0.4"]
    assert result["review_ledger"]["verified_count"] == 0
    assert all(not c["verified"] for c in result["review_ledger"]["clauses"])
    assert any(item["type"] == schema.ANOM_CLAUSE_NORMALIZED
               for item in result["anomaly_queue"]["items"])


def test_engineering_swallow_pattern_is_split_not_silent(make_pdf):
    pdf = make_pdf("swallow.pdf", [
        ["1 总则", "1.0.1 为保障既有建筑质量、安全，制定本规范。",
         "1. o. 2 既有建筑的检测、鉴定和加固必须执行本规范。",
         "1. o. 3 既有建筑的鉴定与加固，应遵循先检测、鉴定，后加固设计、施工与验收的原则。",
         "1.0.4 工程建设所采用的技术方法和措施是否符合本规范要求，由相关责任主体判定。"],
    ])
    result = analyze_document(pdf, "GB 55021-2021")
    nos = [c["clause_no"] for c in result["elements"]["clauses"]]
    assert nos == ["1.0.1", "1.0.2", "1.0.3", "1.0.4"]
    assert all("1. o. 2" not in c["clean_text"] or c["clause_no"] == "1.0.2"
               for c in result["elements"]["clauses"])


def test_policy_notice_clause_and_web_footer_cleanup(make_pdf):
    pdf = make_pdf("policy.pdf", [
        ["京建发〔2010〕272号", "北京市房屋建筑使用安全管理办法"],
        ["第一章 总则",
         "第一条 为加强本市房屋建筑使用安全管理，制定本办法。",
         "第二条 本办法适用于本市行政区域内房屋建筑的使用安全管理。"],
        ["第二章 管理职责",
         "第三条 市住房城乡建设主管部门负责全市房屋建筑使用安全的监督管理。",
         "来源：北京市住房和城乡建设委员会网站", "打印本页"],
    ])
    result = analyze_document(pdf, "京建发〔2010〕272号")
    elements = result["elements"]
    assert result["doc_type"] == schema.DOC_POLICY
    nos = [c["clause_no"] for c in elements["clauses"]]
    assert nos == ["第一条", "第二条", "第三条"]
    assert [c["part"] for c in elements["clauses"]] == [schema.PART_BODY] * 3
    assert {c["id"] for c in elements["chapters"]} == {"第1章", "第2章"} or \
           {c["id"] for c in elements["chapters"]} == {"第一章", "第二章"}
    joined = "\n".join(c["clean_text"] for c in elements["clauses"])
    assert "来源" not in joined and "打印本页" not in joined
    assert elements["metadata"]["name_zh"] == "北京市房屋建筑使用安全管理办法"


def test_unnumbered_guideline_uses_synthetic_ids(make_pdf):
    pdf = make_pdf("guideline.pdf", [
        ["建村函〔2019〕200号", "农村住房安全性鉴定技术导则"],
        ["一、总则", "（一）目的", "为规范农村住房安全性鉴定，制定本导则。",
         "（二）适用范围", "本导则适用于农村住房的安全性鉴定。"],
        ["二、基本要求", "（一）选址", "农村住房选址应避开地质灾害易发区。"],
    ])
    result = analyze_document(pdf, "建村函〔2019〕200号")
    elements = result["elements"]
    assert result["doc_type"] == schema.DOC_UNNUMBERED
    clauses = elements["clauses"]
    assert clauses, "导则必须至少切出段落块"
    assert all(c["synthetic_id"] is True for c in clauses)
    assert all(c["clause_no"].startswith("S") for c in clauses)
    assert "S1.1" in {c["clause_no"] for c in clauses}
    # 绝不伪造法定条号
    assert not any(c["clause_no"].count(".") == 2 and c["clause_no"][0].isdigit()
                   for c in clauses)
    assert all(c["is_mandatory"] is None for c in clauses)


def test_partial_revision_binds_target_clause_and_action(make_pdf):
    pdf = make_pdf("revision.pdf", [
        ["DB11/T 637-2015", "房屋结构综合安全性鉴定标准 局部修订"],
        ["3.2.4 修改为：房屋建筑状况应按表 3.2.4 确定。",
         "3.3.1 新增：结构计算分析应符合下列规定。"],
    ])
    result = analyze_document(pdf, "DB11/T 637-2015（局部修订）")
    elements = result["elements"]
    assert result["doc_type"] == schema.DOC_PARTIAL
    clauses = elements["clauses"]
    assert {(c["clause_no"], c["action"]) for c in clauses} == {
        ("3.2.4", "修改为"), ("3.3.1", "新增")}
    assert all(c["part"] == schema.PART_REVISION for c in clauses)
    assert all(c["target_standard"] == "DB11/T 637-2015" for c in clauses)
    assert elements["partial_revision"]["target_standard"] == "DB11/T 637-2015"
    assert len(elements["partial_revision"]["items"]) == 2


def test_table_cross_page_merge_units_and_footnotes(workdir):
    path = workdir / "table.pdf"
    doc = fitz.open()

    def draw_table(page, top, rows, xs=(72, 190, 310, 430, 520), row_h=28):
        for i in range(len(rows) + 1):
            y = top + i * row_h
            page.draw_line((xs[0], y), (xs[-1], y), color=(0, 0, 0), width=1)
        for x in xs:
            page.draw_line((x, top), (x, top + len(rows) * row_h),
                           color=(0, 0, 0), width=1)
        for r, row in enumerate(rows):
            for c, cell in enumerate(row):
                page.insert_text((xs[c] + 8, top + row_h * r + 20), cell,
                                 fontname="china-s", fontsize=10)

    page1 = doc.new_page(width=595, height=842)
    page1.insert_text((72, 90), "3.3.4 结构构件安全性鉴定应按表 3.3.4-1 确定。",
                      fontname="china-s", fontsize=12)
    page1.insert_text((72, 130), "表 3.3.4-1 地震作用分项系数",
                      fontname="china-s", fontsize=12)
    page1.insert_text((72, 155), "单位：kN", fontname="china-s", fontsize=9)
    draw_table(page1, 170, [["类别", "水平", "竖向", "备注"],
                            ["A", "1.3", "0.5", "安全"],
                            ["B", "1.0", "0.4", "基本安全"]])
    page1.insert_text((72, 270), "注：1 表中数值为设计值。", fontname="china-s", fontsize=9)
    page1.insert_text((72, 290), "2 表中未列情况应另行分析。", fontname="china-s", fontsize=9)

    page2 = doc.new_page(width=595, height=842)
    page2.insert_text((72, 90), "续表 3.3.4-1", fontname="china-s", fontsize=12)
    draw_table(page2, 110, [["类别", "水平", "竖向", "备注"],
                            ["C", "0.9", "0.3", "不安全"],
                            ["D", "0.7", "0.2", "危险"]])
    doc.save(str(path))
    doc.close()

    result = analyze_document(path, "JGJ 125-2016")
    tables = result["elements"]["tables"]
    assert len(tables) == 1
    table = tables[0]
    assert table["table_no"] == "3.3.4-1"
    assert table["page_from"] == 1 and table["page_to"] == 2
    assert table["continued_from"] == [2]
    assert len(table["headers"][0]) == 4
    assert len(table["rows_json"]) == 4
    assert table["units"] == ["kN"]
    assert len(table["footnotes"]) >= 2
    assert "| 类别 | 水平 | 竖向 | 备注 |" in table["markdown"]
    assert table["caption_found"] is True
    assert result["elements"]["clauses"][0]["tables"] == ["3.3.4-1"]


def test_appendix_part_and_toc_reconciliation(make_pdf):
    pdf = make_pdf("appendix.pdf", [
        ["GB 50023-2009", "建筑抗震鉴定标准"],
        ["目 次", "1 总则 ................ 1", "附录 A 安全性鉴定评级 ................ 20"],
        ["1 总则", "1.0.1 为规范建筑抗震鉴定，制定本标准。",
         "1.0.2 本标准适用于抗震设防区现有建筑的抗震鉴定。"],
        ["附 录 A 安全性鉴定评级", "A.1 一般规定", "A.1.1 安全性鉴定应按表 A.1.1 执行。"],
    ])
    from pipeline.standards.v2.extract import write_outputs
    result = analyze_document(pdf, "GB 50023-2009")
    elements = result["elements"]
    assert [(a["id"], a["part"]) for a in elements["appendices"]] == [
        ("A", schema.PART_APPENDIX)]
    appendix_clauses = [c for c in elements["clauses"]
                        if c["part"] == schema.PART_APPENDIX]
    assert [c["clause_no"] for c in appendix_clauses] == ["A.1.1"]
    out = write_outputs(result, pdf.parent / "appendix_out")
    checked = check_edition(out)
    assert checked["checks"][2]["status"] == "pass"
    assert checked["checks"][3]["status"] == "pass"
    assert checked["checks"][6]["status"] == "pass"


def test_cross_page_clause_merges_with_page_spans(make_pdf):
    pdf = make_pdf("crosspage.pdf", [
        ["GB 50023-2009", "建筑抗震鉴定标准"],
        ["1 总则", "1.0.1 为规范建筑抗震鉴定，制定本标准。",
         "本标准适用于抗震设防区现有建筑的抗震鉴定，"],
        ["不适用于新建工程的抗震设计。", "1.0.2 抗震鉴定应按下列规定进行。"],
    ])
    result = analyze_document(pdf, "GB 50023-2009")
    clause = next(c for c in result["elements"]["clauses"] if c["clause_no"] == "1.0.1")
    assert clause["page_from"] == 2 and clause["page_to"] == 3
    assert [span["page"] for span in clause["page_spans"]] == [2, 3]
    assert "不适用于新建工程" in clause["clean_text"]


def test_check_edition_on_extracted_sample(make_pdf):
    pdf = make_pdf("check_sample.pdf", [
        ["GB 55021-2021", "既有建筑鉴定与加固通用规范"],
        ["目 次", "1 总则 ................ 1", "2 基本规定 ................ 2"],
        ["1 总则", "1.0.1 为保障既有建筑质量、安全，制定本规范。",
         "1.0.2 既有建筑的检测、鉴定和加固必须执行本规范。"],
        ["2 基本规定", "2.0.1 既有建筑应定期进行安全性检查。"],
    ])
    from pipeline.standards.v2.extract import write_outputs
    result = analyze_document(pdf, "GB 55021-2021")
    out = write_outputs(result, pdf.parent / "out")
    checked = check_edition(out)
    assert checked["checks"][1]["status"] == "pass"
    assert checked["checks"][2]["status"] == "pass"
    assert checked["checks"][3]["status"] == "pass"
    assert checked["checks"][4]["status"] == "pass"
    assert checked["checks"][6]["status"] == "pass"
    assert not [i for i in checked["items"] if i["severity"] == schema.SEVERITY_ERROR]


def test_ocr_leading_s_clause_number_normalized(make_pdf):
    pdf = make_pdf("gb_s_543.pdf", [
        ["GB 55021-2021", "既有建筑鉴定与加固通用规范"],
        ["5 既有建筑抗震鉴定",
         "5.4 主体结构抗震措施鉴定",
         "5.4.1 主体结构的抗震措施鉴定应符合下列规定。",
         "5.4.2 抗震措施鉴定应检查下列构造子项。",
         "s. 4. 3 当主体结构抗震鉴定发现建筑的平立面明显不对称时，应进行地震扭转效应分析。",
         "5.4.4 核查结构体系时，应查明破坏时可能导致整个体系丧失抗震能力的部件。",
         "5.4.5 主体结构的抗震措施鉴定，应根据后续工作年限进行检查与评定。"],
    ])
    result = analyze_document(pdf, "GB 55021-2021")
    by_no = {c["clause_no"]: c for c in result["elements"]["clauses"]
             if c["part"] == schema.PART_BODY}
    assert "5.4.3" in by_no
    assert by_no["5.4.3"]["raw_text"].startswith("s. 4. 3")
    assert "地震扭转效应" in by_no["5.4.3"]["clean_text"]
    assert any(item["type"] == schema.ANOM_CLAUSE_NORMALIZED
               and item["clause_no"] == "5.4.3"
               for item in result["anomaly_queue"]["items"])


def test_ocr_chapter_heading_and_title_noise_normalized(make_pdf):
    pdf = make_pdf("jgj_ocr_chapters.pdf", [
        ["JGJ 125-2016", "危险房屋鉴定标准"],
        ["1 总则", "1.0.1 为有效利用既有房屋，制定本标准。"],
        ["2 基本规定", "2.1 一般规定", "2.1.1 危险房屋鉴定应按下列程序进行。"],
        ["3 基本规定", "3.0.1 房屋危险性鉴定应分阶段进行。"],
        ["4 地基", "4.1 一般规定", "4.1.1 地基危险性鉴定应符合下列规定。"],
        ["s$ 构件危险性鉴定", "5.1 一般规定", "s$.1.1 单个构件的划分应符合下列规定。",
         "6 ”房屋危险性鉴定", "6.1 一般规定", "6.0.1 房屋危险性鉴定应按整体结构评定。",
         "7 鉴定报告", "7.0.1 危险房屋鉴定报告宜包括下列内容。"],
    ])
    result = analyze_document(pdf, "JGJ 125-2016")
    chapters = {c["id"]: c["title"] for c in result["elements"]["chapters"]
                if c["part"] == schema.PART_BODY and c["level"] == "chapter"}
    assert chapters.get("5") == "构件危险性鉴定"
    assert chapters.get("6") == "房屋危险性鉴定"
    assert chapters.get("7") == "鉴定报告"
    nos = {c["clause_no"] for c in result["elements"]["clauses"]
           if c["part"] == schema.PART_BODY}
    assert "5.1.1" in nos


def test_policy_metadata_uses_document_number_not_cross_reference(make_pdf):
    pdf = make_pdf("policy_meta.pdf", [
        ["京建发〔2010〕272号", "北京市住宅专项维修资金使用审核标准"],
        ["发文字号：京建发〔2010〕272号    发文机构：北京市住房和城乡建设委员会",
         "成文日期：2010年5月19日    实施日期：2010年5月19日",
         "1.总则",
         "1.1【目的】为明确住宅专项维修资金使用范围，编制本标准。",
         "2.基本规定",
         "2.1【质量保修执行标准】质量保修期限执行《商品住宅工程质量保修规程》"
         "（DB11/641－2009）的相关规定。"],
    ])
    result = analyze_document(pdf, "京建发〔2010〕272号")
    metadata = result["elements"]["metadata"]
    assert metadata["standard_code"] == "京建发〔2010〕272号"
    assert metadata["version"] == "2010"
    assert "DB11/641" not in (metadata["standard_code"] or "")
    assert metadata["publish_date"] == "2010-05-19"
    assert metadata["implement_date"] == "2010-05-19"


def test_table_caption_number_with_spaced_dots():
    assert _normalize_table_caption("表4. 1. 1")[:2] == ("4.1.1", "")
    assert _normalize_table_caption("表8. 0. 3-2")[:2] == ("8.0.3-2", "")
    assert _normalize_table_caption("表B. 0. 6")[:2] == ("B.0.6", "")
    continuation = _normalize_table_caption("续表4. 1. 1")
    assert continuation is not None
    assert continuation[0] == "4.1.1" and continuation[2] is True
    titled = _normalize_table_caption("表4. 1. 1  安全性鉴定评级标准")
    assert titled[:2] == ("4.1.1", "安全性鉴定评级标准")
    # DB11 既有表格号回归
    assert _normalize_table_caption("表3.2.4")[:2] == ("3.2.4", "")
    assert _normalize_table_caption("表3.3.4-1  地震作用分项系数")[:2] == (
        "3.3.4-1", "地震作用分项系数")

from __future__ import annotations

from pathlib import Path

import fitz

from pipeline.standards.v2 import page_profile, schema


def test_clean_text_strips_header_footer_but_raw_keeps_them(make_pdf):
    pdf = make_pdf("headers.pdf", [
        ["GB 55021-2021", "1 总则", "1.0.1 为保障既有建筑质量、安全，制定本规范。", "1"],
        ["GB 55021-2021", "1.0.2 既有建筑的检测、鉴定和加固必须执行本规范。", "2"],
    ])
    result = page_profile.profile_pdf(pdf, enable_ocr=False)
    first = result["pages"][0]
    assert "GB 55021-2021" in first["raw_text"]
    assert "GB 55021-2021" not in first["clean_text"]
    assert "1.0.1" in first["clean_text"]
    assert first["book_page"] == 1
    assert first["extraction"] == schema.EXTRACTION_TEXT_LAYER
    assert first["role"] in (schema.ROLE_BODY, schema.ROLE_COVER)


def test_polluted_clause_number_is_noted_and_preserved(make_pdf):
    pdf = make_pdf("polluted.pdf", [
        ["1 总则", "1. o. 2 既有建筑的检测、鉴定和加固必须执行本规范。"],
    ])
    result = page_profile.profile_pdf(pdf, enable_ocr=False)
    page = result["pages"][0]
    assert any(note.startswith("suspected_clause_number_pollution")
               for note in page["normalization_notes"])
    # clean_text 不得改写为 1.0.2，原文必须保留
    assert "1. o. 2" in page["clean_text"]
    assert "1.0.2" not in page["clean_text"]


def test_double_spread_splits_left_right_and_keeps_physical_page(workdir):
    path = workdir / "spread.pdf"
    doc = fitz.open()
    page = doc.new_page(width=1191, height=842)
    page.insert_text((72, 120), "左侧第一页正文", fontname="china-s", fontsize=12)
    page.insert_text((760, 120), "右侧第二页正文", fontname="china-s", fontsize=12)
    doc.save(str(path))
    doc.close()
    result = page_profile.profile_pdf(path, enable_ocr=False)
    entries = [p for p in result["pages"] if p["physical_page"] == 1]
    assert len(entries) == 2
    assert {p["book_page_side"] for p in entries} == {"left", "right"}
    assert all(p["double_spread"] for p in entries)
    # 拆分后的单半边是竖版，页面级宽高比在拆分前判定
    assert all(0.5 < p["aspect_ratio"] < 1.25 for p in entries)
    # 两个半边文本不得互相串页
    left = next(p for p in entries if p["book_page_side"] == "left")
    right = next(p for p in entries if p["book_page_side"] == "right")
    assert "左侧" in left["clean_text"] and "右侧" not in left["clean_text"]
    assert "右侧" in right["clean_text"] and "左侧" not in right["clean_text"]


def test_blank_page_role(workdir):
    path = workdir / "blank.pdf"
    doc = fitz.open()
    doc.new_page(width=595, height=842)
    doc.save(str(path))
    doc.close()
    result = page_profile.profile_pdf(path, enable_ocr=False)
    page = result["pages"][0]
    assert page["role"] == schema.ROLE_BLANK
    assert page["char_count"] == 0
    assert page["readable"] == schema.READABLE


def test_toc_and_explanation_roles(make_pdf):
    pdf = make_pdf("roles.pdf", [
        ["GB 55021-2021", "既有建筑鉴定与加固通用规范"],
        ["目 次", "1 总则 ................ 1", "2 基本规定 ................ 2"],
        ["1 总则", "1.0.1 为保障既有建筑质量，制定本规范。"],
        ["条 文 说 明", "1 总则", "1.0.1 本条说明制定目的。"],
    ])
    result = page_profile.profile_pdf(pdf, enable_ocr=False)
    roles = [p["role"] for p in result["pages"]]
    assert roles[0] == schema.ROLE_COVER
    assert roles[1] == schema.ROLE_TOC
    assert roles[2] == schema.ROLE_BODY
    assert roles[3] == schema.ROLE_EXPLANATION
    assert result["boundaries"]["body_start_page"] == 3
    assert result["boundaries"]["explanation_start_page"] == 4


def test_part_boundary_restart_without_heading(make_pdf):
    pdf = make_pdf("restart.pdf", [
        ["1 总则", "1.0.1 为保障安全，制定本规范。", "2 基本规定", "2.0.1 应定期检查。"],
        ["1 总则", "1.0.1 本条说明制定目的。", "2 基本规定", "2.0.1 本条说明检查要求。"],
    ])
    result = page_profile.profile_pdf(pdf, enable_ocr=False)
    assert result["boundaries"]["explanation_start_page"] == 2
    assert result["boundaries"]["explanation_source"] == "restart"

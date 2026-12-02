"""Build the Wave-02 S3 and Wave-04 S7 docxtpl Word templates (`s3_repair_fund_v1.docx`, `s7_multitrack_v1.docx`)."""

from __future__ import annotations

import argparse
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Mm, Pt, RGBColor

CJK_FONT = "Noto Sans CJK SC"
OUTPUT_PATH = Path(__file__).resolve().parent / "s3_repair_fund_v1.docx"
S7_OUTPUT_PATH = Path(__file__).resolve().parent / "s7_multitrack_v1.docx"


def _set_rfonts_and_lang(r_pr: OxmlElement, font_name: str = CJK_FONT) -> None:
    """Force East Asia CJK font and zh-CN language on a w:rPr element."""
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.insert(0, r_fonts)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        r_fonts.set(qn(attr), font_name)
    r_fonts.set(qn("w:hint"), "eastAsia")

    lang = r_pr.find(qn("w:lang"))
    if lang is None:
        lang = OxmlElement("w:lang")
        r_pr.append(lang)
    lang.set(qn("w:val"), "en-US")
    lang.set(qn("w:eastAsia"), "zh-CN")


def apply_style_font(style, font_name: str = CJK_FONT, size_pt: float | None = None,
                     bold: bool | None = None, color: RGBColor | None = None) -> None:
    """Apply CJK font settings to a python-docx style."""
    style.font.name = font_name
    if size_pt is not None:
        style.font.size = Pt(size_pt)
    if bold is not None:
        style.font.bold = bold
    if color is not None:
        style.font.color.rgb = color
    r_pr = style._element.get_or_add_rPr()
    _set_rfonts_and_lang(r_pr, font_name)


def add_run(paragraph, text: str, *, size_pt: float = 10.5, bold: bool = False,
            color: RGBColor = RGBColor(0x1E, 0x29, 0x3B), font_name: str = CJK_FONT):
    """Append a run with explicit East Asia font metadata."""
    run = paragraph.add_run(text)
    run.font.name = font_name
    run.font.size = Pt(size_pt)
    run.font.bold = bold
    run.font.color.rgb = color
    r_pr = run._element.get_or_add_rPr()
    _set_rfonts_and_lang(r_pr, font_name)
    return run


def set_paragraph_box(paragraph, *, fill_hex: str, border_hex: str,
                      border_sz: str = "8", space_pt: int = 80) -> None:
    """Style a paragraph with background shading and solid borders."""
    p_pr = paragraph._element.get_or_add_pPr()
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:val="clear" w:color="auto" w:fill="{fill_hex}"/>')
    p_pr.append(shd)
    p_bdr = parse_xml(
        f'<w:pBdr {nsdecls("w")}>'
        f'  <w:top w:val="single" w:sz="{border_sz}" w:space="6" w:color="{border_hex}"/>'
        f'  <w:left w:val="single" w:sz="{border_sz}" w:space="8" w:color="{border_hex}"/>'
        f'  <w:bottom w:val="single" w:sz="{border_sz}" w:space="6" w:color="{border_hex}"/>'
        f'  <w:right w:val="single" w:sz="{border_sz}" w:space="8" w:color="{border_hex}"/>'
        f'</w:pBdr>'
    )
    p_pr.append(p_bdr)
    ind = parse_xml(f'<w:ind {nsdecls("w")} w:left="{space_pt}" w:right="{space_pt}"/>')
    p_pr.append(ind)


def set_paragraph_bottom_border(paragraph, color_hex: str = "CBD5E1", sz: str = "6") -> None:
    """Add a crisp bottom divider rule to a paragraph."""
    p_pr = paragraph._element.get_or_add_pPr()
    p_bdr = parse_xml(
        f'<w:pBdr {nsdecls("w")}>'
        f'  <w:bottom w:val="single" w:sz="{sz}" w:space="4" w:color="{color_hex}"/>'
        f'</w:pBdr>'
    )
    p_pr.append(p_bdr)


def set_cell_shading(cell, fill_hex: str) -> None:
    """Set solid shading on a Word table cell."""
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:val="clear" w:color="auto" w:fill="{fill_hex}"/>')
    tc_pr.append(shd)


def set_table_borders(table, color_hex: str = "CBD5E1") -> None:
    """Apply subtle inner/outer borders to a table."""
    tbl_pr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'  <w:top w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'  <w:left w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'  <w:bottom w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'  <w:right w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'  <w:insideH w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'  <w:insideV w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'</w:tblBorders>'
    )
    tbl_pr.append(borders)


def add_tag_paragraph(doc: Document, tag: str) -> None:
    """Add a paragraph holding a docxtpl block control tag ({%p ... %})."""
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    add_run(p, tag, size_pt=9, color=RGBColor(0x64, 0x74, 0x8B))


def add_section_heading(doc: Document, title: str) -> None:
    """Add a top-level numbered section heading with bottom rule."""
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(8)
    p.paragraph_format.space_after = Pt(4)
    p.paragraph_format.keep_with_next = True
    add_run(p, title, size_pt=12.5, bold=True, color=RGBColor(0x0F, 0x17, 0x2A))
    set_paragraph_bottom_border(p, color_hex="94A3B8", sz="6")


def build_template(output_path: Path = OUTPUT_PATH) -> Path:
    """Generate the s3_repair_fund_v1.docx template and return its path."""
    doc = Document()

    # Configure base styles with explicit East Asia fonts so LibreOffice never falls back.
    for style_name, size_pt, bold, color in (
        ("Normal", 10.5, False, RGBColor(0x1E, 0x29, 0x3B)),
        ("Heading 1", 13.5, True, RGBColor(0x0F, 0x17, 0x2A)),
        ("Heading 2", 11.5, True, RGBColor(0x1E, 0x3A, 0x8A)),
        ("Header", 8.5, False, RGBColor(0x47, 0x55, 0x69)),
        ("Footer", 8.5, False, RGBColor(0x64, 0x74, 0x8B)),
    ):
        if style_name in doc.styles:
            apply_style_font(doc.styles[style_name], size_pt=size_pt, bold=bold, color=color)

    normal_fmt = doc.styles["Normal"].paragraph_format
    normal_fmt.line_spacing = 1.25
    normal_fmt.space_before = Pt(0)
    normal_fmt.space_after = Pt(2.5)

    # Page setup: A4
    section = doc.sections[0]
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.top_margin = Mm(18)
    section.bottom_margin = Mm(17)
    section.left_margin = Mm(18)
    section.right_margin = Mm(18)
    section.different_first_page_header_footer = False

    # Header on every page: disclaimer + review_status
    header = section.header
    hp = header.paragraphs[0]
    hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    add_run(
        hp,
        "辅助分析，未经专业鉴定，需现场复核 ｜ 复核状态：{{ review_status | default('unreviewed') }}",
        size_pt=8.5,
        bold=True,
        color=RGBColor(0x47, 0x55, 0x69),
    )
    set_paragraph_bottom_border(hp, color_hex="CBD5E1", sz="4")

    # Footer on every page
    footer = section.footer
    fp = footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    add_run(
        fp,
        "房屋安全知识库（S3 维修资金试点）｜ 模板：s3_repair_fund_v1 ｜ 复核状态：{{ review_status | default('unreviewed') }}",
        size_pt=8.5,
        color=RGBColor(0x64, 0x74, 0x8B),
    )

    # Top emergency warning block (rendered ONLY when emergency_active is true)
    add_tag_paragraph(doc, "{%p if emergency_active %}")
    ep = doc.add_paragraph()
    ep.paragraph_format.space_before = Pt(2)
    ep.paragraph_format.space_after = Pt(10)
    add_run(ep, "【紧急避险提示】", size_pt=11.5, bold=True, color=RGBColor(0xB9, 0x1C, 0x1C))
    add_run(ep, "{{ emergency_warning }}", size_pt=11, bold=True, color=RGBColor(0x99, 0x1B, 0x1B))
    set_paragraph_box(ep, fill_hex="FEF2F2", border_hex="DC2626", border_sz="12")
    add_tag_paragraph(doc, "{%p endif %}")

    # Title
    tp = doc.add_paragraph()
    tp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    tp.paragraph_format.space_before = Pt(4)
    tp.paragraph_format.space_after = Pt(2)
    add_run(tp, "住宅专项维修资金辅助分析报告（试点）", size_pt=17, bold=True, color=RGBColor(0x0F, 0x17, 0x2A))

    subp = doc.add_paragraph()
    subp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    subp.paragraph_format.space_after = Pt(10)
    add_run(
        subp,
        "{{ disclaimer | default('辅助分析，未经专业鉴定，需现场复核') }}",
        size_pt=9.5,
        bold=True,
        color=RGBColor(0xB4, 0x53, 0x09),
    )

    # Metadata summary table
    meta_rows = [
        ("分析对象", "{{ building_alias }}"),
        ("评估轨道", "{{ track_label | default('住宅专项维修资金（repair_fund）') }}"),
        ("默认现行标准", "{{ selected_editions | join('、') if selected_editions else '京建发〔2010〕272号' }}"),
        ("事项与修订", "事项 #{{ case_id }} ｜ 第 {{ revision_no }} 次冻结修订"),
        ("复核状态", "{{ review_status | default('unreviewed') }}（未复核，严禁由系统或模型代签）"),
        ("生成时间", "{{ generated_at }}"),
    ]
    table = doc.add_table(rows=len(meta_rows), cols=2)
    table.autofit = False
    table.columns[0].width = Mm(38)
    table.columns[1].width = Mm(132)
    set_table_borders(table)
    for idx, (label, val_expr) in enumerate(meta_rows):
        row = table.rows[idx]
        c0, c1 = row.cells[0], row.cells[1]
        c0.width = Mm(38)
        c1.width = Mm(132)
        set_cell_shading(c0, "F1F5F9")
        p0 = c0.paragraphs[0]
        p0.paragraph_format.space_before = Pt(2)
        p0.paragraph_format.space_after = Pt(2)
        add_run(p0, label, size_pt=9.5, bold=True, color=RGBColor(0x33, 0x41, 0x55))

        p1 = c1.paragraphs[0]
        p1.paragraph_format.space_before = Pt(2)
        p1.paragraph_format.space_after = Pt(2)
        add_run(p1, val_expr, size_pt=9.5, color=RGBColor(0x0F, 0x17, 0x2A))

    # Optional confirmed/unknown facts summary
    add_tag_paragraph(doc, "{%p if facts_summary %}")
    fhp = doc.add_paragraph()
    fhp.paragraph_format.space_before = Pt(10)
    fhp.paragraph_format.space_after = Pt(4)
    fhp.paragraph_format.keep_with_next = True
    add_run(fhp, "本次问答已确认与待核实事实摘要", size_pt=11, bold=True, color=RGBColor(0x1E, 0x3A, 0x8A))
    add_tag_paragraph(doc, "{%p for fact in facts_summary %}")
    fp_item = doc.add_paragraph()
    fp_item.paragraph_format.left_indent = Mm(4)
    fp_item.paragraph_format.space_after = Pt(2)
    add_run(
        fp_item,
        "• {{ fact.get('label', '') }}：{{ fact.get('value_label', '') }}（{{ fact.get('verify_status_label') or fact.get('verify_status', '') }}）",
        size_pt=9.5,
    )
    add_tag_paragraph(doc, "{%p endfor %}")
    add_tag_paragraph(doc, "{%p endif %}")

    # Section 1: 一、历史事实回放
    add_section_heading(doc, "一、历史事实回放")
    add_tag_paragraph(doc, "{%p if sections['history_playback'].get('summary') %}")
    sp1 = doc.add_paragraph()
    add_run(sp1, "{{ sections['history_playback']['summary'] }}", size_pt=10.5)
    add_tag_paragraph(doc, "{%p endif %}")

    add_tag_paragraph(doc, "{%p for item in sections['history_playback'].get('items', []) %}")
    hp_item = doc.add_paragraph()
    hp_item.paragraph_format.left_indent = Mm(3)
    hp_item.paragraph_format.space_after = Pt(2)
    add_run(
        hp_item,
        "• [{{ item.date or '日期未知' }}｜原格 {{ item.cell_ref }}] ",
        size_pt=10,
        bold=True,
        color=RGBColor(0x1E, 0x3A, 0x8A),
    )
    add_run(hp_item, "{{ item.field_label }}：", size_pt=10, bold=True)
    add_run(hp_item, "{{ item.content }}", size_pt=10)
    add_tag_paragraph(doc, "{%p if item.get('note') %}")
    hp_note = doc.add_paragraph()
    hp_note.paragraph_format.left_indent = Mm(7)
    hp_note.paragraph_format.space_after = Pt(4)
    add_run(hp_note, "边界说明：{{ item.note }}", size_pt=9, color=RGBColor(0x47, 0x55, 0x69))
    add_tag_paragraph(doc, "{%p endif %}")
    add_tag_paragraph(doc, "{%p endfor %}")

    add_tag_paragraph(doc, "{%p if not sections['history_playback'].get('items') %}")
    hp_empty = doc.add_paragraph()
    add_run(hp_empty, "暂无可回放的历史检测记录。", size_pt=10, color=RGBColor(0x64, 0x74, 0x8B))
    add_tag_paragraph(doc, "{%p endif %}")

    # Section 2: 二、风险与缺证判断
    add_section_heading(doc, "二、风险与缺证判断")
    add_tag_paragraph(doc, "{%p for c in sections['risk_and_gaps'].get('conclusions', []) %}")
    rp_c = doc.add_paragraph()
    rp_c.paragraph_format.left_indent = Mm(3)
    add_run(rp_c, "• {{ c }}", size_pt=10.5)
    add_tag_paragraph(doc, "{%p endfor %}")

    add_tag_paragraph(doc, "{%p if sections['risk_and_gaps'].get('missing_materials') %}")
    rp_m_hdr = doc.add_paragraph()
    rp_m_hdr.paragraph_format.space_before = Pt(4)
    rp_m_hdr.paragraph_format.keep_with_next = True
    add_run(rp_m_hdr, "缺失材料清单（需补齐后方可继续判断）：", size_pt=10.5, bold=True, color=RGBColor(0xB4, 0x53, 0x09))
    add_tag_paragraph(doc, "{%p for m in sections['risk_and_gaps']['missing_materials'] %}")
    rp_m = doc.add_paragraph()
    rp_m.paragraph_format.left_indent = Mm(6)
    add_run(rp_m, "{{ loop.index }}. {{ m }}", size_pt=10)
    add_tag_paragraph(doc, "{%p endfor %}")
    add_tag_paragraph(doc, "{%p endif %}")

    add_tag_paragraph(doc, "{%p for b in sections['risk_and_gaps'].get('boundary_notes', []) %}")
    rp_b = doc.add_paragraph()
    rp_b.paragraph_format.left_indent = Mm(3)
    add_run(rp_b, "• {{ b }}", size_pt=9.5, color=RGBColor(0x47, 0x55, 0x69))
    add_tag_paragraph(doc, "{%p endfor %}")

    # Section 3: 三、依据条文定位
    add_section_heading(doc, "三、依据条文定位")
    add_tag_paragraph(doc, "{%p if sections['clause_references'].get('intro') %}")
    cp_intro = doc.add_paragraph()
    add_run(cp_intro, "{{ sections['clause_references']['intro'] }}", size_pt=10, color=RGBColor(0x47, 0x55, 0x69))
    add_tag_paragraph(doc, "{%p endif %}")

    add_tag_paragraph(doc, "{%p for cl in sections['clause_references'].get('items', []) %}")
    cp_item = doc.add_paragraph()
    cp_item.paragraph_format.left_indent = Mm(3)
    add_run(
        cp_item,
        "• {{ cl.edition_code }} 第 {{ cl.clause_no }} 条",
        size_pt=10,
        bold=True,
        color=RGBColor(0x1E, 0x3A, 0x8A),
    )
    add_run(
        cp_item,
        "（{% if cl.page_no %}第 {{ cl.page_no }} 页，{% endif %}{{ cl.text_part }}{% if cl.get('heading') %}，{{ cl.heading }}{% endif %}）：{{ cl.summary }}{% if cl.get('citation_note') %}【{{ cl.citation_note }}】{% endif %}",
        size_pt=10,
    )
    add_tag_paragraph(doc, "{%p endfor %}")

    add_tag_paragraph(doc, "{%p if not sections['clause_references'].get('items') %}")
    cp_empty = doc.add_paragraph()
    add_run(cp_empty, "暂无已核对的可引用条文。", size_pt=10, color=RGBColor(0x64, 0x74, 0x8B))
    add_tag_paragraph(doc, "{%p endif %}")

    # Section 4: 四、建议与免责边界
    add_section_heading(doc, "四、建议与免责边界")
    add_tag_paragraph(doc, "{%p for r in sections['recommendations_and_disclaimer'].get('recommendations', []) %}")
    rec_p = doc.add_paragraph()
    rec_p.paragraph_format.left_indent = Mm(3)
    add_run(rec_p, "• {{ r }}", size_pt=10.5)
    add_tag_paragraph(doc, "{%p endfor %}")

    disc_p = doc.add_paragraph()
    disc_p.paragraph_format.space_before = Pt(4)
    disc_p.paragraph_format.space_after = Pt(4)
    disc_p.paragraph_format.keep_with_next = True
    add_run(disc_p, "免责边界：", size_pt=10, bold=True, color=RGBColor(0x0F, 0x17, 0x2A))
    add_run(
        disc_p,
        "{{ sections['recommendations_and_disclaimer'].get('disclaimer') or disclaimer or '辅助分析，未经专业鉴定，需现场复核' }}",
        size_pt=10,
        color=RGBColor(0x33, 0x41, 0x55),
    )
    set_paragraph_box(disc_p, fill_hex="F8FAFC", border_hex="94A3B8", border_sz="6")

    rev_p = doc.add_paragraph()
    add_run(rev_p, "复核状态：", size_pt=10, bold=True)
    add_run(
        rev_p,
        "{{ review_status | default('unreviewed') }}（{{ sections['recommendations_and_disclaimer'].get('review_status_note') or '无现场复核人确认时保持未复核状态，严禁系统或模型代签' }}）",
        size_pt=10,
        color=RGBColor(0x47, 0x55, 0x69),
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_path))
    return output_path


def build_s7_template(output_path: Path = S7_OUTPUT_PATH) -> Path:
    """Generate the Wave-04 S7 multi-track ``s7_multitrack_v1.docx`` template."""
    doc = Document()

    for style_name, size_pt, bold, color in (
        ("Normal", 10.5, False, RGBColor(0x1E, 0x29, 0x3B)),
        ("Heading 1", 13.5, True, RGBColor(0x0F, 0x17, 0x2A)),
        ("Heading 2", 11.5, True, RGBColor(0x1E, 0x3A, 0x8A)),
        ("Header", 8.5, False, RGBColor(0x47, 0x55, 0x69)),
        ("Footer", 8.5, False, RGBColor(0x64, 0x74, 0x8B)),
    ):
        if style_name in doc.styles:
            apply_style_font(doc.styles[style_name], size_pt=size_pt, bold=bold, color=color)

    normal_fmt = doc.styles["Normal"].paragraph_format
    normal_fmt.line_spacing = 1.25
    normal_fmt.space_before = Pt(0)
    normal_fmt.space_after = Pt(2.5)

    section = doc.sections[0]
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.top_margin = Mm(18)
    section.bottom_margin = Mm(17)
    section.left_margin = Mm(18)
    section.right_margin = Mm(18)
    section.different_first_page_header_footer = False

    header = section.header
    hp = header.paragraphs[0]
    hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    add_run(
        hp,
        "辅助分析，未经专业鉴定，需现场复核 ｜ 复核状态：{{ review_status | default('unreviewed') }}",
        size_pt=8.5,
        bold=True,
        color=RGBColor(0x47, 0x55, 0x69),
    )
    set_paragraph_bottom_border(hp, color_hex="CBD5E1", sz="4")

    footer = section.footer
    fp = footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    add_run(
        fp,
        "房屋安全知识库（S7 多轨辅助分析）｜ 模板：{{ template_version | default('s7_multitrack_v1') }} ｜ 复核状态：{{ review_status | default('unreviewed') }}",
        size_pt=8.5,
        color=RGBColor(0x64, 0x74, 0x8B),
    )

    # Top emergency warning block (rendered ONLY when emergency_active is true)
    add_tag_paragraph(doc, "{%p if emergency_active %}")
    ep = doc.add_paragraph()
    ep.paragraph_format.space_before = Pt(2)
    ep.paragraph_format.space_after = Pt(8)
    add_run(ep, "【紧急避险提示】", size_pt=11.5, bold=True, color=RGBColor(0xB9, 0x1C, 0x1C))
    add_run(ep, "{{ emergency_warning }}", size_pt=11, bold=True, color=RGBColor(0x99, 0x1B, 0x1B))
    set_paragraph_box(ep, fill_hex="FEF2F2", border_hex="DC2626", border_sz="12")
    add_tag_paragraph(doc, "{%p endif %}")

    # Title & disclaimer
    tp = doc.add_paragraph()
    tp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    tp.paragraph_format.space_before = Pt(4)
    tp.paragraph_format.space_after = Pt(2)
    add_run(tp, "房屋安全与维修资金多轨辅助分析报告", size_pt=16.5, bold=True, color=RGBColor(0x0F, 0x17, 0x2A))

    subp = doc.add_paragraph()
    subp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    subp.paragraph_format.space_after = Pt(8)
    add_run(
        subp,
        "{{ disclaimer | default('辅助分析，未经专业鉴定，需现场复核') }}",
        size_pt=9.5,
        bold=True,
        color=RGBColor(0xB4, 0x53, 0x09),
    )

    # Abolished historical standard warnings (rendered when historical/selected editions contain abolished standards)
    add_tag_paragraph(doc, "{%p if abolished_edition_warnings %}")
    add_tag_paragraph(doc, "{%p for w in abolished_edition_warnings %}")
    wp = doc.add_paragraph()
    wp.paragraph_format.space_before = Pt(2)
    wp.paragraph_format.space_after = Pt(4)
    add_run(wp, "【历史标准废止警示】", size_pt=9.5, bold=True, color=RGBColor(0xB4, 0x53, 0x09))
    add_run(
        wp,
        "{{ w.edition_id }}（{{ w.status }}）：{{ w.warning }}；对应现行有效标准：{{ w.current_edition_id }}",
        size_pt=9.5,
        color=RGBColor(0x78, 0x35, 0x0F),
    )
    set_paragraph_box(wp, fill_hex="FFFBEB", border_hex="D97706", border_sz="8")
    add_tag_paragraph(doc, "{%p endfor %}")
    add_tag_paragraph(doc, "{%p endif %}")

    # Metadata summary table
    meta_rows = [
        ("分析对象", "{{ building_alias }}"),
        ("评估轨道", "{{ track_label | default('多轨联合评估') }}"),
        ("适用现行标准", "{{ selected_editions | join('、') if selected_editions else '待核' }}"),
        ("事项与修订", "事项 #{{ case_id }} ｜ 第 {{ revision_no }} 次冻结修订（事实版本 v{{ fact_version | default(1) }}）"),
        ("结构与模板", "{{ schema_version | default('s7-multitrack-v1') }} ｜ {{ template_version | default('s7_multitrack_v1') }}"),
        ("复核状态", "{{ review_status | default('unreviewed') }}（未复核，严禁由系统或模型代签）"),
        ("生成时间", "{{ generated_at }}"),
    ]
    table = doc.add_table(rows=len(meta_rows), cols=2)
    table.autofit = False
    table.columns[0].width = Mm(38)
    table.columns[1].width = Mm(132)
    set_table_borders(table)
    for idx, (label, val_expr) in enumerate(meta_rows):
        row = table.rows[idx]
        c0, c1 = row.cells[0], row.cells[1]
        c0.width = Mm(38)
        c1.width = Mm(132)
        set_cell_shading(c0, "F1F5F9")
        p0 = c0.paragraphs[0]
        p0.paragraph_format.space_before = Pt(2)
        p0.paragraph_format.space_after = Pt(2)
        add_run(p0, label, size_pt=9.5, bold=True, color=RGBColor(0x33, 0x41, 0x55))

        p1 = c1.paragraphs[0]
        p1.paragraph_format.space_before = Pt(2)
        p1.paragraph_format.space_after = Pt(2)
        add_run(p1, val_expr, size_pt=9.5, color=RGBColor(0x0F, 0x17, 0x2A))

    # Track-level sections
    add_tag_paragraph(doc, "{%p if track_sections %}")
    t_hdr = doc.add_paragraph()
    t_hdr.paragraph_format.space_before = Pt(8)
    t_hdr.paragraph_format.space_after = Pt(3)
    t_hdr.paragraph_format.keep_with_next = True
    add_run(t_hdr, "分轨诊断与历史分布参考（非本楼法定评级）", size_pt=11, bold=True, color=RGBColor(0x1E, 0x3A, 0x8A))
    add_tag_paragraph(doc, "{%p for ts in track_sections %}")
    tp_item = doc.add_paragraph()
    tp_item.paragraph_format.left_indent = Mm(3)
    tp_item.paragraph_format.space_after = Pt(1.5)
    add_run(
        tp_item,
        "• {{ ts.track_label }}｜适用标准：{{ ts.selected_editions | join('、') if ts.selected_editions else '待核' }}｜模式：{{ ts.diagnostic_mode }}（回测：{{ ts.backtest_status }}）",
        size_pt=9.5,
        bold=True,
        color=RGBColor(0x0F, 0x17, 0x2A),
    )
    tp_sum = doc.add_paragraph()
    tp_sum.paragraph_format.left_indent = Mm(7)
    tp_sum.paragraph_format.space_after = Pt(2)
    add_run(tp_sum, "结论摘要：{{ ts.conclusion_summary }}", size_pt=9.5)
    add_tag_paragraph(doc, "{%p if ts.get('distribution_text') %}")
    tp_dist = doc.add_paragraph()
    tp_dist.paragraph_format.left_indent = Mm(7)
    tp_dist.paragraph_format.space_after = Pt(2.5)
    add_run(
        tp_dist,
        "同机构历史目录样本分布（样本数={{ ts.get('sample_count') if ts.get('sample_count') is not none else '未记录' }}，仅作参考）：{{ ts.distribution_text }}",
        size_pt=9,
        color=RGBColor(0x47, 0x55, 0x69),
    )
    add_tag_paragraph(doc, "{%p endif %}")
    add_tag_paragraph(doc, "{%p endfor %}")
    add_tag_paragraph(doc, "{%p endif %}")

    # Section 1: Current confirmed facts & gaps
    add_section_heading(doc, "一、本次确认事实与缺口")
    add_tag_paragraph(doc, "{%p for item in sections['current_facts'].get('items', []) %}")
    cf_p = doc.add_paragraph()
    cf_p.paragraph_format.left_indent = Mm(3)
    cf_p.paragraph_format.space_after = Pt(2)
    add_run(cf_p, "• {{ item.text }}", size_pt=10)
    add_tag_paragraph(doc, "{%p endfor %}")
    add_tag_paragraph(doc, "{%p if not sections['current_facts'].get('items') and facts_summary %}")
    add_tag_paragraph(doc, "{%p for fact in facts_summary %}")
    fs_p = doc.add_paragraph()
    fs_p.paragraph_format.left_indent = Mm(3)
    fs_p.paragraph_format.space_after = Pt(2)
    add_run(
        fs_p,
        "• {{ fact.get('label', '') }}：{{ fact.get('value_label', '') }}（{{ fact.get('verify_status_label') or fact.get('verify_status', '') }}）",
        size_pt=10,
    )
    add_tag_paragraph(doc, "{%p endfor %}")
    add_tag_paragraph(doc, "{%p endif %}")
    add_tag_paragraph(doc, "{%p if not sections['current_facts'].get('items') and not facts_summary %}")
    cf_empty = doc.add_paragraph()
    add_run(cf_empty, "暂无已确认事实陈述。", size_pt=10, color=RGBColor(0x64, 0x74, 0x8B))
    add_tag_paragraph(doc, "{%p endif %}")

    # Section 2: Self history playback
    add_section_heading(doc, "二、本幢历史事实回放（仅历史记录）")
    add_tag_paragraph(doc, "{%p if sections['history_playback'].get('summary') %}")
    sp2 = doc.add_paragraph()
    add_run(sp2, "{{ sections['history_playback']['summary'] }}", size_pt=10)
    add_tag_paragraph(doc, "{%p endif %}")
    add_tag_paragraph(doc, "{%p for item in sections['history_playback'].get('items', []) %}")
    hp_item = doc.add_paragraph()
    hp_item.paragraph_format.left_indent = Mm(3)
    hp_item.paragraph_format.space_after = Pt(2)
    add_run(
        hp_item,
        "• [{{ item.date or '日期未知' }}{% if item.get('cell_ref') %}｜原格 {{ item.cell_ref }}{% endif %}] ",
        size_pt=10,
        bold=True,
        color=RGBColor(0x1E, 0x3A, 0x8A),
    )
    add_run(hp_item, "{{ item.field_label }}：", size_pt=10, bold=True)
    add_run(hp_item, "{{ item.content }}", size_pt=10)
    add_tag_paragraph(doc, "{%p if item.get('note') %}")
    hp_note = doc.add_paragraph()
    hp_note.paragraph_format.left_indent = Mm(7)
    hp_note.paragraph_format.space_after = Pt(3)
    add_run(hp_note, "边界说明：{{ item.note }}", size_pt=9, color=RGBColor(0x47, 0x55, 0x69))
    add_tag_paragraph(doc, "{%p endif %}")
    add_tag_paragraph(doc, "{%p endfor %}")
    add_tag_paragraph(doc, "{%p if not sections['history_playback'].get('items') %}")
    hp_empty = doc.add_paragraph()
    add_run(hp_empty, "暂无可回放的本幢历史检测记录。", size_pt=10, color=RGBColor(0x64, 0x74, 0x8B))
    add_tag_paragraph(doc, "{%p endif %}")

    # Section 3: Neighbor references (sanitized alias & date only)
    add_section_heading(doc, "三、邻楼历史参考（仅作参考）")
    add_tag_paragraph(doc, "{%p if sections['neighbor_references'].get('summary') %}")
    np_sum = doc.add_paragraph()
    add_run(np_sum, "{{ sections['neighbor_references']['summary'] }}", size_pt=10)
    add_tag_paragraph(doc, "{%p endif %}")
    add_tag_paragraph(doc, "{%p for nb in sections['neighbor_references'].get('items', []) %}")
    np_item = doc.add_paragraph()
    np_item.paragraph_format.left_indent = Mm(3)
    np_item.paragraph_format.space_after = Pt(2)
    add_run(
        np_item,
        "• [{{ nb.alias }}｜{{ nb.date or '日期未知' }}] ",
        size_pt=10,
        bold=True,
        color=RGBColor(0x47, 0x55, 0x69),
    )
    add_run(np_item, "{{ nb.text }}", size_pt=10)
    add_tag_paragraph(doc, "{%p endfor %}")
    add_tag_paragraph(doc, "{%p if not sections['neighbor_references'].get('items') %}")
    np_empty = doc.add_paragraph()
    add_run(np_empty, "本次报告未引用邻楼参考案例。", size_pt=10, color=RGBColor(0x64, 0x74, 0x8B))
    add_tag_paragraph(doc, "{%p endif %}")

    # Section 4: Risk and gaps
    add_section_heading(doc, "四、风险与缺证判断")
    add_tag_paragraph(doc, "{%p for c in sections['risk_and_gaps'].get('conclusions', []) %}")
    rp_c = doc.add_paragraph()
    rp_c.paragraph_format.left_indent = Mm(3)
    add_run(rp_c, "• {{ c }}", size_pt=10.5)
    add_tag_paragraph(doc, "{%p endfor %}")

    add_tag_paragraph(doc, "{%p if sections['risk_and_gaps'].get('missing_materials') %}")
    rp_m_hdr = doc.add_paragraph()
    rp_m_hdr.paragraph_format.space_before = Pt(4)
    rp_m_hdr.paragraph_format.keep_with_next = True
    add_run(rp_m_hdr, "缺失材料清单（需补齐后方可继续判断）：", size_pt=10.5, bold=True, color=RGBColor(0xB4, 0x53, 0x09))
    add_tag_paragraph(doc, "{%p for m in sections['risk_and_gaps']['missing_materials'] %}")
    rp_m = doc.add_paragraph()
    rp_m.paragraph_format.left_indent = Mm(6)
    add_run(rp_m, "{{ loop.index }}. {{ m }}", size_pt=10)
    add_tag_paragraph(doc, "{%p endfor %}")
    add_tag_paragraph(doc, "{%p endif %}")

    add_tag_paragraph(doc, "{%p for b in sections['risk_and_gaps'].get('boundary_notes', []) %}")
    rp_b = doc.add_paragraph()
    rp_b.paragraph_format.left_indent = Mm(3)
    add_run(rp_b, "• {{ b }}", size_pt=9.5, color=RGBColor(0x47, 0x55, 0x69))
    add_tag_paragraph(doc, "{%p endfor %}")

    # Section 5: Clause references
    add_section_heading(doc, "五、依据条文定位")
    add_tag_paragraph(doc, "{%p if sections['clause_references'].get('intro') %}")
    cp_intro = doc.add_paragraph()
    add_run(cp_intro, "{{ sections['clause_references']['intro'] }}", size_pt=10, color=RGBColor(0x47, 0x55, 0x69))
    add_tag_paragraph(doc, "{%p endif %}")
    add_tag_paragraph(doc, "{%p for cl in sections['clause_references'].get('items', []) %}")
    cp_item = doc.add_paragraph()
    cp_item.paragraph_format.left_indent = Mm(3)
    add_run(
        cp_item,
        "• {{ cl.edition_code }} 第 {{ cl.clause_no }} 条",
        size_pt=10,
        bold=True,
        color=RGBColor(0x1E, 0x3A, 0x8A),
    )
    add_run(
        cp_item,
        "（{% if cl.page_no %}第 {{ cl.page_no }} 页，{% endif %}{{ cl.text_part }}{% if cl.get('heading') %}，{{ cl.heading }}{% endif %}）：{{ cl.summary }}{% if cl.get('citation_note') %}【{{ cl.citation_note }}】{% endif %}",
        size_pt=10,
    )
    add_tag_paragraph(doc, "{%p endfor %}")
    add_tag_paragraph(doc, "{%p if not sections['clause_references'].get('items') %}")
    cp_empty = doc.add_paragraph()
    add_run(cp_empty, "暂无已核对的可引用条文。", size_pt=10, color=RGBColor(0x64, 0x74, 0x8B))
    add_tag_paragraph(doc, "{%p endif %}")

    # Section 6: Recommendations and disclaimer
    add_section_heading(doc, "六、建议与免责边界")
    add_tag_paragraph(doc, "{%p for r in sections['recommendations_and_disclaimer'].get('recommendations', []) %}")
    rec_p = doc.add_paragraph()
    rec_p.paragraph_format.left_indent = Mm(3)
    add_run(rec_p, "• {{ r }}", size_pt=10.5)
    add_tag_paragraph(doc, "{%p endfor %}")

    disc_p = doc.add_paragraph()
    disc_p.paragraph_format.space_before = Pt(4)
    disc_p.paragraph_format.space_after = Pt(4)
    disc_p.paragraph_format.keep_with_next = True
    add_run(disc_p, "免责边界：", size_pt=10, bold=True, color=RGBColor(0x0F, 0x17, 0x2A))
    add_run(
        disc_p,
        "{{ sections['recommendations_and_disclaimer'].get('disclaimer') or disclaimer or '辅助分析，未经专业鉴定，需现场复核' }}",
        size_pt=10,
        color=RGBColor(0x33, 0x41, 0x55),
    )
    set_paragraph_box(disc_p, fill_hex="F8FAFC", border_hex="94A3B8", border_sz="6")

    rev_p = doc.add_paragraph()
    add_run(rev_p, "复核状态：", size_pt=10, bold=True)
    add_run(
        rev_p,
        "{{ review_status | default('unreviewed') }}（{{ sections['recommendations_and_disclaimer'].get('review_status_note') or '无现场复核人确认时保持未复核状态，严禁系统或模型代签' }}）",
        size_pt=10,
        color=RGBColor(0x47, 0x55, 0x69),
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_path))
    return output_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build docxtpl report templates.")
    parser.add_argument(
        "--template",
        choices=("s3", "s7", "all"),
        default="s7",
        help="Which template to build (default: s7, preserving s3_repair_fund_v1.docx).",
    )
    args = parser.parse_args()
    if args.template in ("s3", "all"):
        written_s3 = build_template()
        print(f"Generated template: {written_s3}")
    if args.template in ("s7", "all"):
        written_s7 = build_s7_template()
        print(f"Generated template: {written_s7}")

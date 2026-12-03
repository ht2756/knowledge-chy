#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""阶段 C/D：四类文档结构拆分与四件套输出。

用法::

    python3 -m pipeline.standards.v2.extract \
        --pdf <path> --edition-id "<id>" \
        --out-root data/standards_work/elements_v2 \
        [--doc-type engineering_standard|policy_notice|unnumbered_guideline|partial_revision] \
        [--force] [--no-ocr]

底线：
- 只写 ``elements_v2/``，拒绝写 v1 的 ``elements/``；
- 原文双轨保留，不摘要、不改写；
- 无编号导则只生成 ``S1.1`` 式内部块号，绝不伪造法定条号；
- review_ledger 的 ``verified`` 一律 false，等待人工签认。
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import fitz

from pipeline.standards.v2 import schema
from pipeline.standards.v2.page_profile import PageRegion, TextLine, profile_pdf

PROJECT = Path(__file__).resolve().parents[3]

# ---------------------------------------------------------------------------
# 正则
# ---------------------------------------------------------------------------
CODE_RE = re.compile(
    r"((?:GB|JGJ|JG|DB\d{2}|CECS|CJJ|CJ)\s*/?\s*T?\s*\d{1,6}(?:\.\d+)?\s*[-—–]\s*\d{2,4})",
    re.I)
CHAPTER_HEAD = re.compile(
    r"^\s*((?:\d{1,2}|[sS$]{1,2}))\s+(\S.{0,30})$")
SECTION_HEAD = re.compile(
    r"^\s*((?:\d{1,2}|[sS$]{1,2})\s*[.．]\s*[0-9oOlIsS$]{1,3})\s+(\S.{0,40})$")
NUM_HEAD = re.compile(
    r"^\s*((?:\d{1,2}|[sS$]{1,2})"
    r"(?:\s*[.．]\s*[0-9oO0lIsS$]{1,3}){2,3})(?=[\s　]|$|[^\d.．])")
NUM2_HEAD = re.compile(r"^\s*(\d{1,2}\s*[.．]\s*\d{1,2})\s+(\S.*)$")
APPX_CLAUSE_HEAD = re.compile(
    r"^\s*([A-Z])\s*[.．]\s*(\d{1,2}(?:\s*[.．]\s*\d{1,2}){1,2})(?=[\s　]|$|[^\d.．])")
APPX_HEAD = re.compile(
    r"^\s*附\s*录\s*([A-Z])\s*(?:[（(]([^）)]{1,12})[）)])?\s*(.*)$")
APPX_HEAD_NO_LETTER = re.compile(r"^\s*附\s*录\s*$")
APPX_SECTION_HEAD = re.compile(r"^\s*([A-Z]\.\d{1,2})\s+(\S.{0,40})$")
BRACKET_HEAD = re.compile(
    r"^\s*(\d{1,2}(?:\s*[.．]\s*\d{1,2}){1,3})\s*【([^】]{1,24})】\s*(.*)$")
POLICY_CHAPTER_HEAD = re.compile(
    r"^\s*第\s*([一二三四五六七八九十百零〇]+|\d{1,3})\s*章\s*(.*)$")
OLD_CHAPTER_HEAD = re.compile(
    r"^\s*第\s*([一二三四五六七八九十百零〇]+|\d{1,3})\s*章\s*(.*)$")
OLD_SECTION_HEAD = re.compile(
    r"^\s*第\s*([一二三四五六七八九十百零〇]+|\d{1,3})\s*节\s*(.*)$")
POLICY_CLAUSE_HEAD = re.compile(
    r"^\s*第\s*([一二三四五六七八九十百零〇]+|\d{1,3})\s*条\s*(.*)$")
OLD_CLAUSE_HEAD = re.compile(
    r"^\s*第\s*(\d{1,2}(?:\s*\.\s*\d{1,2}){1,2})\s*条\s*(.*)$")
POLICY_ITEM_HEAD = re.compile(r"^\s*([一二三四五六七八九十]+)\s*[、.]\s*(\S.{0,30})$")
# 政策件也有阿拉伯数字章标题：1.总则 / 2.基本规定 / 4.工程维修条件
POLICY_ARABIC_CHAPTER_HEAD = re.compile(
    r"^\s*(\d{1,2})\s*[.．、]\s*(?![\d【（(])([^，。；,;：:]{1,24})\s*$")
GUIDE_L1_HEAD = re.compile(r"^\s*([一二三四五六七八九十]+)\s*[、.]\s*(\S.{0,40})$")
GUIDE_L2_HEAD = re.compile(r"^\s*[（(]([一二三四五六七八九十]+)[）)]\s*(\S.{0,40})$")
TABLE_CAPTION = re.compile(
    r"^\s*(续\s*)?表\s*([A-Z]?(?:\s*[.．]?\s*\d{1,3})+"
    r"(?:\s*[-–—]\s*\d+)?)\s*(.*)$")
EXPLANATION_TITLE = re.compile(r"^\s*(?:附\s*[:：]?\s*)?条\s*文\s*说\s*明\s*$")
END_MATTER = re.compile(
    r"^\s*(?:本(?:标准|规范|规程)用词说明|引用标准名录|附加说明|本(?:标准|规范|规程)用词)\s*$")
PUNCT_END = re.compile(r"[。；;，,：:、！!？?]$")
REVISION_ACTION = re.compile(r"(修改为|修订为|改为|新增|删去|删除|替换为)")

CLAUSE_FIELDS = (
    "clause_no", "part", "synthetic_id", "parent_id", "heading",
    "raw_text", "clean_text", "text_sha256", "page_from", "page_to",
    "book_page_from", "book_page_to", "page_spans", "tables", "cross_refs",
    "is_mandatory", "extraction_source", "needs_review",
)

CLAUSE_REF = re.compile(r"第\s*([0-9A-Z]{1,3}(?:\.\d{1,3}){1,3})\s*条")
TABLE_REF = re.compile(r"表\s*([A-Z]?\d+(?:\.\d+)*(?:[-–—]\d+)?)")
APPENDIX_REF = re.compile(r"附\s*录\s*([A-Z])")
NAME_CODE_REF = re.compile(r"《([^》]{2,60})》\s*(" + CODE_RE.pattern + r")", re.I)
DOC_NO_RE = re.compile(r"[一-龥]{1,12}〔\d{4}〕\s*第?\s*\d+\s*号")
SENTENCE_PUNCT = re.compile(r"[。；;！!？?]")


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _normalize_number_token(token: str) -> tuple[str | None, bool]:
    """把 ``1. o. 2`` / ``1 . 0 . 2`` 归一为 ``1.0.2``；返回 (条号, 是否改写)。"""
    parts = [part.strip() for part in re.split(r"[.．]", token) if part.strip()]
    if not parts:
        return None, False
    changed = False
    out: list[str] = []
    for part in parts:
        value = part
        if len(value) == 1 and value in "oO":
            value, changed = "0", True
        elif len(value) == 1 and value in "lI":
            value, changed = "1", True
        elif len(value) == 1 and value in "sS":
            # OCR 常把 5 识别成 S（如 2.0.S 实为 2.0.5）
            value, changed = "5", True
        if not value.isdigit():
            # OCR 还可能把 5 写成 s$/S$/sS/$（如 s. 4. 3 / s$.4.3）
            cleaned = value.replace("$", "")
            if cleaned and set(cleaned) <= {"s", "S"}:
                value, changed = "5", True
            elif value and not cleaned:
                value, changed = "5", True
        if not value.isdigit():
            return None, False
        out.append(str(int(value)))
    return ".".join(out), changed


def _normalize_chapter_token(token: str) -> str | None:
    """OCR 章号：``s$``/``sS``/``S$``/``$`` → 5，其余数字章号原样。"""
    value = (token or "").strip()
    if value.isdigit():
        return str(int(value))
    cleaned = value.replace("$", "")
    if cleaned and set(cleaned) <= {"s", "S"}:
        return "5"
    if value and not cleaned:
        return "5"
    return None


def _clean_heading_title(text: str) -> str:
    """清掉标题前的 OCR 引号/多余符号，如 ``6 ”房屋危险性鉴定``。"""
    return re.sub(r"^[\s\"'“”‘’·•、,，.。:：;；\-—]+", "", _collapse(text))


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _norm_title(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _title_matches(expected: str, actual: str) -> bool:
    """目录标题与正文标题是否可视为同一条（容忍空格/OCR 个别错字）。"""
    a, b = _norm_title(expected), _norm_title(actual)
    if not a or not b:
        return True
    if a == b or a in b or b in a:
        return True
    union = set(a) | set(b)
    if not union:
        return True
    return len(set(a) & set(b)) / len(union) >= 0.5


def _normalize_table_no(value: str) -> str:
    value = re.sub(r"\s+", "", value or "")
    value = value.replace("．", ".").replace("—", "-").replace("–", "-")
    return value


def _normalize_code(raw: str) -> str:
    code = re.sub(r"\s+", "", (raw or "").upper())
    code = code.replace("—", "-").replace("–", "-")
    m = re.match(
        r"^(GB|JGJ|JG|DB\d{2}|CECS|CJJ|CJ)(/T|/|T)?(\d+(?:\.\d+)?)-(\d{2,4})$",
        code)
    if m:
        prefix, tflag, number, year = m.groups()
        if tflag == "/":
            return f"{prefix}/{number}-{year}"
        return f"{prefix}{'/T' if tflag else ''} {number}-{year}"
    return (raw or "").strip().upper()


def _code_key(code: str) -> str:
    return re.sub(r"[^A-Z0-9/]", "", (code or "").upper())


def _is_url_or_web_footer(text: str) -> bool:
    return bool(re.search(
        r"^(?:https?://|www\.|来源[:：]|发布(?:时间|日期)[:：]|打印|关闭|字号|扫一扫|"
        r"上一篇|下一篇|主办单位|承办单位|ICP)", text.strip(), re.I))


# ---------------------------------------------------------------------------
# 中间结构
# ---------------------------------------------------------------------------
@dataclass
class StreamItem:
    line: TextLine
    page: int
    page_part: str
    side: str = "none"


@dataclass
class Draft:
    clause_no: str
    part: str
    heading: str = ""
    lines: list[TextLine] = field(default_factory=list)
    chapter: str = ""
    section: str = ""
    appendix: str | None = None
    synthetic_id: bool = False
    parent_id: str = ""
    mandatory_bold: bool = False
    normalized: bool = False
    action: str = ""
    target_standard: str = ""
    flushed: bool = False


@dataclass
class ParsedDoc:
    clauses: list[Draft] = field(default_factory=list)
    chapters: list[dict[str, Any]] = field(default_factory=list)
    appendices: list[dict[str, Any]] = field(default_factory=list)
    caption_drafts: list[dict[str, Any]] = field(default_factory=list)
    preamble: list[dict[str, Any]] = field(default_factory=list)
    partial_revision: dict[str, Any] | None = None
    anomalies: list[dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# TOC
# ---------------------------------------------------------------------------
def _toc_page_numbers(profiles: dict[str, Any]) -> list[int]:
    pages = {r.physical_page for r in profiles["regions"] if r.role == schema.ROLE_TOC}
    if pages:
        return sorted(pages)
    out = []
    for region in profiles["regions"]:
        text = region.clean_text or ""
        leaders = len(re.findall(r"[·.…•]{3,}", text))
        if (re.search(r"目\s*[次录]", text) and region.page_index < 12
                and leaders >= 1) or (leaders >= 3 and region.page_index < 12):
            out.append(region.physical_page)
    return sorted(set(out))


def parse_toc(profiles: dict[str, Any],
              boundaries: dict[str, Any] | None = None) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    pages = _toc_page_numbers(profiles)
    body_start = (boundaries or {}).get("body_start_page") or 0
    if body_start > 1:
        # 只认正文之前的目次；条文说明自带的目次不参与主目录对账
        pages = [page for page in pages if page < body_start]
    region_by_page: dict[int, list[PageRegion]] = {}
    for region in profiles["regions"]:
        region_by_page.setdefault(region.physical_page, []).append(region)
    for page in pages:
        for region in sorted(region_by_page.get(page, []),
                             key=lambda r: 0 if r.side == "left" else 1):
            for raw in _toc_logical_lines(region.clean_lines):
                if not raw:
                    continue
                has_leader = bool(TOC_LEADER_RUN.search(raw))
                text = re.sub(TOC_LEADER_RUN, " ", raw)
                text = re.sub(r"\s+", " ", text).strip()
                if not text:
                    continue
                if _is_english_toc_line(text):
                    continue
                book_page = None
                m_page = re.search(r"\s+(\d{1,4})\s*$", text)
                if m_page and (has_leader or m_page.start() > 1):
                    book_page = int(m_page.group(1))
                    text = text[:m_page.start()].strip()
                elif m_page and re.match(r"^(?:\d{1,2}\s+|附\s*录\s*[A-Z]|第)", text):
                    book_page = int(m_page.group(1))
                    text = text[:m_page.start()].strip()
                entry = _parse_toc_entry(text, page, book_page, has_leader)
                if not entry:
                    continue
                if (not entry["title"] and entry["level"] != "appendix"):
                    continue
                if (entry["level"] != "appendix"
                        and not re.search(r"[一-鿿]", entry["title"])):
                    continue
                key = (entry["level"], entry["id"])
                if key in seen:
                    continue
                seen.add(key)
                entries.append(entry)
    return {"pages": pages, "entries": entries}


def _toc_logical_lines(lines: Iterable[TextLine]) -> list[str]:
    """把目次页被拆开的“编号 + 标题 + 点线页码”重新拼成逻辑行。

    文本层常按列输出：左侧编号列、中间标题列、右侧页码列。页码可能
    落在后面几行，因此要在最近几条未配页码的标题行里回填。
    """
    def has_leader(text: str) -> bool:
        return bool(re.search(r"[·.…•]{3,}", text))

    entry_like = re.compile(
        r"^\s*(?:\d{1,2}(?:\s*[.．]\s*\d{1,2}){0,2}|附\s*录\s*[A-Z]|"
        r"[A-Z](?:[.．]\d{1,2})+)\s+\S")

    out: list[str] = []
    for line in lines:
        raw = line.text.strip()
        if not raw:
            continue
        if re.fullmatch(r"\d{1,4}", raw):
            for i in range(len(out) - 1, max(-1, len(out) - 8), -1):
                if has_leader(out[i]) and not re.search(r"\s+\d{1,4}\s*$", out[i]):
                    out[i] = out[i] + " " + raw
                    break
            else:
                out.append(raw)
            continue
        if has_leader(raw):
            for i in range(len(out) - 1, max(-1, len(out) - 8), -1):
                if entry_like.match(out[i]) and not has_leader(out[i]):
                    out[i] = out[i] + " " + raw
                    break
            else:
                out.append(raw)
            continue
        out.append(raw)
    return out


TOC_LEADER_RUN = re.compile(r"(?:[·.…•⋯]\s*){3,}|[-—–_]{4,}")
TOC_ENGLISH = re.compile(r"[A-Za-z]")


def _latin_ratio(text: str) -> float:
    latin = len(TOC_ENGLISH.findall(text))
    cjk = len(re.findall(r"[一-鿿]", text))
    return latin / (latin + cjk) if latin + cjk else 0.0


def _is_english_toc_line(text: str) -> bool:
    return _latin_ratio(text) > 0.6 and len(TOC_ENGLISH.findall(text)) >= 4


def _clean_toc_title(text: str) -> str:
    title = _collapse(text)
    title = title.strip("“”\"'‘’ ,，;；:：")
    title = re.sub(r"[\s.·…•⋯\-—–_]*(?:[pP]{1,3}|[eE]{1,3})\s*$", "", title)
    title = re.sub(r"\s*(?:[.·…•⋯]|[-—–_]{3,}).*$", "", title)
    return title.strip()


def _parse_toc_entry(text: str, physical_page: int, book_page: int | None,
                     has_leader: bool) -> dict[str, Any] | None:
    m = APPX_HEAD.match(text)
    if m:
        title = _clean_toc_title(m.group(3))
        if title or has_leader or book_page is not None:
            return {"level": "appendix", "id": m.group(1),
                    "title": title, "book_page": book_page,
                    "physical_page": physical_page}
    m = SECTION_HEAD.match(text)
    if m:
        title = _clean_toc_title(m.group(2))
        if title and len(title) <= 40 and not PUNCT_END.search(title):
            sid, _ = _normalize_number_token(m.group(1))
            return {"level": "section", "id": sid or m.group(1),
                    "title": title, "book_page": book_page,
                    "physical_page": physical_page}
    m = OLD_SECTION_HEAD.match(text)
    if m:
        title = _clean_toc_title(m.group(2))
        if title and len(title) <= 40 and not PUNCT_END.search(title):
            return {"level": "section", "id": f"第{m.group(1)}节",
                    "title": title, "book_page": book_page,
                    "physical_page": physical_page}
    m = APPX_SECTION_HEAD.match(text)
    if m:
        title = _clean_toc_title(m.group(2))
        if title and len(title) <= 40:
            return {"level": "section", "id": re.sub(r"\s+", "", m.group(1)),
                    "title": title, "book_page": book_page,
                    "physical_page": physical_page}
    m = POLICY_CHAPTER_HEAD.match(text)
    if m:
        title = _clean_toc_title(m.group(2))
        if title and len(title) <= 40 and not PUNCT_END.search(title):
            return {"level": "chapter", "id": f"第{m.group(1)}章",
                    "title": title, "book_page": book_page,
                    "physical_page": physical_page}
    m = CHAPTER_HEAD.match(text)
    if m:
        title = _clean_toc_title(m.group(2))
        if title and len(title) <= 40 and not PUNCT_END.search(title):
            number = _normalize_chapter_token(m.group(1)) or m.group(1)
            return {"level": "chapter", "id": number,
                    "title": title, "book_page": book_page,
                    "physical_page": physical_page}
    m = POLICY_ITEM_HEAD.match(text)
    if m:
        title = _clean_toc_title(m.group(2))
        if title and len(title) <= 40 and not PUNCT_END.search(title):
            return {"level": "chapter", "id": f"{m.group(1)}、",
                    "title": title, "book_page": book_page,
                    "physical_page": physical_page}
    m = POLICY_CLAUSE_HEAD.match(text)
    if m and (has_leader or book_page is not None):
        return {"level": "clause", "id": f"第{m.group(1)}条",
                "title": _clean_toc_title(m.group(2)), "book_page": book_page,
                "physical_page": physical_page}
    return None


def _toc_lookup(toc: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(entry["level"], entry["id"]): entry for entry in toc.get("entries", [])}


# ---------------------------------------------------------------------------
# 正文流
# ---------------------------------------------------------------------------
def _page_part(page: int, boundaries: dict[str, Any], doc_type: str) -> str:
    if doc_type == schema.DOC_PARTIAL:
        return schema.PART_REVISION
    start = boundaries.get("explanation_start_page")
    if start and page >= start:
        return schema.PART_EXPLANATION
    return schema.PART_BODY


NUM_FRAGMENT = re.compile(r"^[\d\s.．oOlIsS$]+$")


def _union_bbox(lines: list[TextLine]) -> tuple[float, float, float, float] | None:
    boxes = [line.bbox for line in lines if line.bbox]
    if not boxes:
        return None
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def _join_number_fragments(lines: list[TextLine]) -> list[TextLine]:
    """拼接被排版打散的条号碎片：``3.`` + ``3`` → ``3.3``，再接标题。

    GB/T 50621 这类 PDF 会把 ``1.0.1`` 拆成 ``1 ．O`` + ``．1`` 两行；
    GB/T 21431 会把 ``3.3`` 拆成 ``3.`` + ``3``。只在碎片本身含小数点时拼接，
    避免把页脚页码等纯数字行误连。
    """
    out: list[TextLine] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        text = line.text.strip()
        if text and NUM_FRAGMENT.match(text) and any(c in text for c in ".．"):
            parts = [text]
            end = index + 1
            while end < len(lines):
                nxt = lines[end].text.strip()
                if nxt and NUM_FRAGMENT.match(nxt):
                    parts.append(nxt)
                    end += 1
                else:
                    break
            merged = re.sub(r"\s+", "", "".join(parts))
            probe = re.sub(r"[oO]", "0", merged)
            probe = re.sub(r"[lI]", "1", probe)
            if (end < len(lines)
                    and re.match(r"^\d{1,2}(?:[.．]\d{1,2}){1,2}$", probe)):
                nxt = lines[end].text.strip()
                if (nxt and not re.match(r"^[\d.．]", nxt)
                        and len(nxt) <= 80 and not re.search(r"[。；;]$", nxt)):
                    merged = f"{merged} {nxt}"
                    end += 1
            out.append(TextLine(text=merged, raw="\n".join(
                part.text for part in lines[index:end]),
                bbox=_union_bbox(lines[index:end]), bold=line.bold,
                page=line.page))
            index = end
            continue
        out.append(line)
        index += 1
    return out


def _build_stream(profiles: dict[str, Any], boundaries: dict[str, Any],
                  doc_type: str) -> list[StreamItem]:
    regions = sorted(profiles["regions"],
                     key=lambda r: (r.physical_page, 0 if r.side == "left" else 1))
    skip_roles = {schema.ROLE_COVER, schema.ROLE_PREFACE, schema.ROLE_TOC, schema.ROLE_BLANK}
    body_start = boundaries.get("body_start_page") or 1
    drafting = boundaries.get("drafting_note_start_page")
    explanation = boundaries.get("explanation_start_page")
    explanation_body = boundaries.get("explanation_body_start_page")
    stream: list[StreamItem] = []
    for region in regions:
        if region.role in skip_roles:
            continue
        page = region.physical_page
        # 封面/版权/公告/前言/目次等一律不进正文流
        if page < body_start:
            continue
        # “起草说明/修订说明”封面到条文说明之间是编制说明，不是条文
        if drafting and explanation and drafting <= page < explanation:
            continue
        # 条文说明封面/修订说明/自带目次不是条文正文
        if explanation and explanation_body and explanation <= page < explanation_body:
            continue
        part = _page_part(page, boundaries, doc_type)
        for line in _join_number_fragments(region.clean_lines):
            line.page = page
            stream.append(StreamItem(line=line, page=page,
                                     page_part=part, side=region.side))
    return stream


def _next_nonempty(stream: list[StreamItem], index: int, count: int = 6) -> list[str]:
    out: list[str] = []
    for item in stream[index + 1:]:
        text = item.line.text.strip()
        if text:
            out.append(text)
        if len(out) >= count:
            break
    return out


REFERENCE_REST = re.compile(r"^(?:的|条|款|、|，|,|-|—|至)")
# “应按表 / 应符合表”之后的条号是表格引用，不是新条文
TABLE_REF_REST = re.compile(r"^(?:采用|所列|取值|确定|执行|规定|进行)")


def _is_reference_rest(rest: str) -> bool:
    """条号后紧跟“的/条/、/-”等多半是正文交叉引用，不是新条文。"""
    return bool(rest and REFERENCE_REST.match(rest.strip()))


def _is_fake_clause_no(clause_no: str | None) -> bool:
    """章号从 0 开头（如 0.25.8 / 0.20.6）是表格钢筋标注等被误认成条文。"""
    return bool(clause_no) and str(clause_no).split(".", 1)[0] == "0"


def _clause_head(text: str, doc_type: str, *,
                 in_appendix: bool = False,
                 two_level: bool = False) -> tuple[str, str, bool, str] | None:
    """返回 (clause_no, rest, normalized, kind)。"""
    if doc_type in (schema.DOC_ENGINEERING, schema.DOC_PARTIAL):
        m = APPX_CLAUSE_HEAD.match(text)
        if m:
            number, _ = _normalize_number_token(m.group(2))
            rest = text[m.end():].strip()
            if number and not _is_reference_rest(rest):
                letter = m.group(1)
                if not in_appendix and letter in ("S", "s"):
                    # OCR 把 5 识别成 S（如 S.1.4 实为 5.1.4），附录内仍按附录解析
                    return f"5.{number}", rest, True, "numeric"
                return f"{letter}.{number}", rest, False, "appendix"
        m = BRACKET_HEAD.match(text)
        if m:
            no, changed = _normalize_number_token(m.group(1))
            if no and not _is_fake_clause_no(no):
                return no, f"【{m.group(2)}】{m.group(3).strip()}", changed, "bracket"
        m = NUM_HEAD.match(text)
        if m:
            no, changed = _normalize_number_token(m.group(1))
            if no and not _is_fake_clause_no(no):
                rest = text[m.end():].strip()
                if not _is_reference_rest(rest):
                    rest = re.sub(r"^[条節节]\s*", "", rest)
                    return no, rest, changed, "numeric"
        m = OLD_CLAUSE_HEAD.match(text)
        if m:
            no, changed = _normalize_number_token(m.group(1).replace(" ", ""))
            rest = m.group(2).strip()
            if no and not _is_fake_clause_no(no) and not _is_reference_rest(rest):
                return no, rest, changed, "old"
        if two_level:
            # GB/T 1.1 编写规范的老件只有两级条号（4.1、5.2），按条文单元处理
            m = NUM2_HEAD.match(text)
            if m:
                no, changed = _normalize_number_token(m.group(1))
                if no and not _is_fake_clause_no(no) and not _is_reference_rest(m.group(2)):
                    return no, m.group(2).strip(), changed, "numeric"
    if doc_type == schema.DOC_POLICY:
        m = BRACKET_HEAD.match(text)
        if m:
            no, changed = _normalize_number_token(m.group(1))
            if no and not _is_fake_clause_no(no):
                return no, f"【{m.group(2)}】{m.group(3).strip()}", changed, "bracket"
        m = POLICY_CLAUSE_HEAD.match(text)
        if m:
            return f"第{m.group(1)}条", m.group(2).strip(), False, "policy"
        m = NUM2_HEAD.match(text)
        if m:
            no, changed = _normalize_number_token(m.group(1))
            if no and not _is_fake_clause_no(no):
                return no, m.group(2).strip(), changed, "numeric"
    return None


def _lookahead_has_clause(lines: Iterable[str]) -> bool:
    for text in lines:
        if _clause_head(text, schema.DOC_ENGINEERING):
            return True
        if SECTION_HEAD.match(text):
            return True
    return False


def _accept_chapter(num: str, title: str, stream: list[StreamItem], index: int,
                    current: str | None, seen: set[tuple[str, str]], part: str,
                    toc_lookup: dict[tuple[str, str], dict[str, Any]]) -> bool:
    title = _collapse(title)
    if not title or len(title) > 22 or PUNCT_END.search(title):
        return False
    if (part, num) in seen:
        return False
    toc_entry = toc_lookup.get(("chapter", num))
    if toc_entry:
        if _title_matches(toc_entry.get("title", ""), title):
            return True
        # 目录标题被 OCR 污染时，允许按顺序 + 后接条文兜底；
        # 但正文长句（含《》，。等）不能当章标题，避免 DB11/T 637 式误抓。
        if re.search(r"[《》，。；：、,;]", title) or len(title) > 20:
            return False
        sequential = (current is None or
                      (num.isdigit() and current.isdigit()
                       and int(num) == int(current) + 1))
        return sequential and _lookahead_has_clause(_next_nonempty(stream, index, 6))
    if current is None:
        return _lookahead_has_clause(_next_nonempty(stream, index, 6))
    return num.isdigit() and current.isdigit() and int(num) == int(current) + 1


def _accept_section(sid: str, title: str, stream: list[StreamItem], index: int,
                    current_chapter: str | None, seen: set[tuple[str, str]],
                    part: str, toc_lookup: dict[tuple[str, str], dict[str, Any]]) -> bool:
    title = _collapse(title)
    if not title or len(title) > 30 or PUNCT_END.search(title):
        return False
    if (part, sid) in seen:
        return False
    if ("section", sid) in toc_lookup:
        return True
    if not current_chapter or not sid.startswith(f"{current_chapter}."):
        return False
    toc_entry = toc_lookup.get(("section", sid))
    if toc_entry and _title_matches(toc_entry.get("title", ""), title):
        return True
    for text in _next_nonempty(stream, index, 6):
        head = _clause_head(text, schema.DOC_ENGINEERING)
        if head and head[0].startswith(f"{sid}."):
            return True
    return False


def _accept_appendix_section(sid: str, title: str, stream: list[StreamItem],
                             index: int, appendix: str | None,
                             seen: set[tuple[str, str]], part: str) -> bool:
    title = _collapse(title)
    if not title or len(title) > 30 or PUNCT_END.search(title):
        return False
    if (part, sid) in seen:
        return False
    if not appendix or not sid.startswith(f"{appendix}."):
        return False
    for text in _next_nonempty(stream, index, 6):
        head = _clause_head(text, schema.DOC_ENGINEERING)
        if head and head[0].startswith(f"{sid}."):
            return True
    return False


def _add_chapter(parsed: ParsedDoc, level: str, id_: str, title: str, part: str,
                 page: int, toc_lookup: dict[tuple[str, str], dict[str, Any]],
                 *, synthetic: bool = False, normative: bool | None = None) -> None:
    entry = {
        "level": level,
        "id": id_,
        "title": _collapse(title),
        "part": part,
        "toc_page": (toc_lookup.get((level, id_), {}) or {}).get("book_page"),
        "toc_physical_page": (toc_lookup.get((level, id_), {}) or {}).get("physical_page"),
        "body_page": page,
        "synthetic_id": synthetic,
    }
    if level == "appendix":
        entry["normative"] = normative
        parsed.appendices.append(entry)
    else:
        parsed.chapters.append(entry)


def _clause_part(page_part: str, appendix: str | None) -> str:
    if page_part in (schema.PART_REVISION, schema.PART_EXPLANATION):
        return page_part
    if appendix:
        return schema.PART_APPENDIX
    return schema.PART_BODY


def _flush(parsed: ParsedDoc, draft: Draft | None) -> None:
    if (draft is not None and not draft.flushed
            and any(line.text.strip() for line in draft.lines)):
        parsed.clauses.append(draft)
        draft.flushed = True


def _merge_repeat(parsed: ParsedDoc, index: dict[tuple[str, str], Draft],
                  part: str, clause_no: str, item: StreamItem) -> Draft | None:
    """同 part 同条号再次出现：视为跨页续排/表引用，并入原条，不新建条文。

    标准正文里同 part 重号不具备合法语义；这些“重号”实际是续页开头重复的
    条号、``第 X.X.X 条……`` 引用或 ``表 X.X.X 中……`` 的断行。并回原条可保留
    原文，同时避免伪重复条与台账哈希级联错误。
    """
    existing = index.get((part, clause_no))
    if existing is None:
        return None
    item.line.page = item.page
    existing.lines.append(item.line)
    parsed.anomalies.append(schema.anomaly(
        schema.ANOM_CLAUSE_REPEAT_MERGED, schema.SEVERITY_INFO,
        f"{part}重复条号 {clause_no}：按续行并入原条（第 {existing.lines[0].page} 页起），未新建条文",
        part=part, clause_no=clause_no, page=item.page,
        suggested_action="对照原页确认是否为跨页续排/表引用；原文已保留，无需伪造条号"))
    return existing


def _start_draft(clause_no: str, rest: str, item: StreamItem, part: str,
                 chapter: str, section: str, appendix: str | None,
                 *, synthetic: bool = False, parent_id: str = "",
                 action: str = "", target_standard: str = "",
                 normalized: bool = False) -> Draft:
    draft = Draft(clause_no=clause_no, part=part, heading=rest,
                  chapter=chapter, section=section, appendix=appendix,
                  synthetic_id=synthetic,
                  parent_id=parent_id or section or chapter or (f"附录{appendix}" if appendix else ""),
                  mandatory_bold=item.line.bold, normalized=normalized,
                  action=action, target_standard=target_standard)
    item.line.page = item.page
    draft.lines.append(item.line)
    return draft


def _appendix_heading(text: str):
    """只接受真正的附录标题，拒绝正文里“应符合附录B的相关要求”式引用。"""
    m = APPX_HEAD.match(text)
    if not m:
        return None
    title = _collapse(m.group(3))
    if not title:
        return m
    if "附录" in title:
        return None
    if len(title) > 30 or PUNCT_END.search(title):
        return None
    if re.match(r"^(?:的|中|所|规定|要求|进行|和|及|或|、|，|,|；|;)", title):
        return None
    return m


def _normalize_table_caption(text: str) -> tuple[str, str, bool] | None:
    m = TABLE_CAPTION.match(text)
    if not m:
        return None
    title = _collapse(m.group(3))
    # “表 3.3.4 的规定/中……”多为条文内交叉引用，不是表题
    if re.match(r"^(?:的|中|所|规定|要求|数值|取值|进行|确定|所列|给出|"
                r"为|应|宜|可|不|和|及|或|与|、|，|,|；|;|表)", title):
        return None
    if title and not re.search(r"[\w一-鿿]", title):
        return None
    # 表题是短名词短语；带句读或过长多为正文里的“按表X…”引用
    if len(title) > 40 or re.search(r"[。；;！？!?]", title):
        return None
    table_no = _normalize_table_no(m.group(2))
    suffix = re.fullmatch(r"[一—–-]\s*(\d+)", title)
    if suffix:
        # OCR 把 “表B.0.3-1” 的连字符识别成“一”，后缀应归入表号
        table_no = f"{table_no}-{suffix.group(1)}"
        title = ""
    return table_no, title, bool(m.group(1))


def _neighbor_table_title(stream: list[StreamItem], index: int) -> str:
    """表号独占一行时，从紧邻下一行/上一行取短表题；取不到返回空。"""
    table_header_words = ("层次", "等级", "项目", "类别", "名称", "指标",
                          "构件", "检查", "评定", "单位", "部位", "类型",
                          "检验", "序号", "编号")
    for delta in (1, -1):
        j = index + delta
        if not (0 <= j < len(stream)):
            continue
        text = stream[j].line.text.strip()
        if not text:
            continue
        if TABLE_CAPTION.match(text) or _clause_head(text, schema.DOC_ENGINEERING):
            break
        title = _collapse(text)
        if (4 <= len(title) <= 30 and not PUNCT_END.search(title)
                and not re.match(r"^(?:的|中|所|规定|要求|进行|和|及|或|与|注|单位|"
                                 r"\d|、|，|,|；|;)", title)
                and title not in table_header_words):
            return title
        break
    return ""


# ---------------------------------------------------------------------------
# 四类解析器
# ---------------------------------------------------------------------------
def _join_split_title(lines: Iterable[str]) -> str:
    """章标题被拆成“总/则”等多行时，拼回短标题。"""
    parts: list[str] = []
    for text in lines:
        stripped = text.strip()
        if not stripped:
            continue
        if len(stripped) > 6 or PUNCT_END.search(stripped):
            break
        if re.match(r"^(?:第|[一二三四五六七八九十]+[、.．]|\d)", stripped):
            break
        parts.append(stripped)
        if len("".join(parts)) >= 8:
            break
    return "".join(parts)


def _clause_like_three_level(text: str) -> bool:
    m = NUM_HEAD.match(text)
    if not m:
        return False
    number, _ = _normalize_number_token(m.group(1))
    if not number:
        return False
    parts = number.split(".")
    if len(parts) < 3 or len(parts[0]) > 2 or int(parts[0]) > 30:
        return False
    if any(len(part) > 2 or int(part) > 40 for part in parts[1:]):
        return False
    rest = text[m.end():].strip()
    if not rest or _is_reference_rest(rest):
        return False
    return bool(re.search(r"[一-鿿]", rest))


def _clause_like_two_level(text: str) -> bool:
    m = NUM2_HEAD.match(text)
    if not m:
        return False
    rest = m.group(2).strip()
    return bool(re.search(r"[一-鿿]", rest)) and not _is_reference_rest(rest)


def parse_engineering(profiles: dict[str, Any], boundaries: dict[str, Any],
                      toc: dict[str, Any]) -> ParsedDoc:
    parsed = ParsedDoc()
    stream = _build_stream(profiles, boundaries, schema.DOC_ENGINEERING)
    toc_lookup = _toc_lookup(toc)
    seen_chapters: set[tuple[str, str]] = set()
    seen_appendices: set[tuple[str, str]] = set()
    draft_index: dict[tuple[str, str], Draft] = {}
    cur_chapter = cur_section = None
    cur_appendix: str | None = None
    cur: Draft | None = None
    page_part: str | None = None
    in_end_matter = False
    previous = ""

    numeric3 = sum(1 for item in stream
                   if _clause_like_three_level(item.line.text.strip()))
    numeric2 = sum(1 for item in stream
                   if not _clause_like_three_level(item.line.text.strip())
                   and _clause_like_two_level(item.line.text.strip()))
    use_two_level = numeric3 < 5 and numeric2 >= 3

    for index, item in enumerate(stream):
        text = item.line.text.strip()
        if not text:
            continue
        prev = previous
        previous = text
        if page_part is not None and item.page_part != page_part:
            _flush(parsed, cur)
            cur = None
            cur_chapter = cur_section = None
            cur_appendix = None
            in_end_matter = False
        page_part = item.page_part

        if EXPLANATION_TITLE.match(text):
            _flush(parsed, cur)
            cur = None
            continue
        if END_MATTER.match(text):
            _flush(parsed, cur)
            cur = None
            in_end_matter = True
            continue
        if in_end_matter:
            continue

        if APPX_HEAD_NO_LETTER.match(text):
            # 附录字母被排版吞掉时按出现顺序补 A/B/C…；字母只是定位符，
            # 不伪造法定条号。标题取紧邻的短行。
            letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
            used = {letter for _, letter in seen_appendices}
            letter = next((item for item in letters if item not in used), None)
            title = ""
            for candidate in _next_nonempty(stream, index, 2):
                if 2 <= len(candidate) <= 30 and not PUNCT_END.search(candidate):
                    title = _collapse(candidate)
                    break
            if letter:
                appx_part = _clause_part(item.page_part, letter)
                if (appx_part, letter) not in seen_appendices:
                    _flush(parsed, cur)
                    cur = None
                    cur_appendix = letter
                    cur_chapter = cur_section = None
                    seen_appendices.add((appx_part, letter))
                    _add_chapter(parsed, "appendix", letter, title, appx_part,
                                 item.page, toc_lookup)
                    continue

        m_appx = _appendix_heading(text)
        if m_appx and item.line.bbox and item.line.bbox[1] > 260:
            # 正文中部的“附录X …”多半是交叉引用/表格行，不是附录起始页
            m_appx = None
        if m_appx:
            appx_id = m_appx.group(1)
            appx_part = _clause_part(item.page_part, appx_id)
            if (appx_part, appx_id) in seen_appendices:
                continue
            _flush(parsed, cur)
            cur = None
            cur_appendix = appx_id
            cur_chapter = cur_section = None
            seen_appendices.add((appx_part, appx_id))
            marker = m_appx.group(2) or ""
            normative = True if "规范" in marker else (False if "资料" in marker else None)
            _add_chapter(parsed, "appendix", cur_appendix,
                         _collapse(m_appx.group(3)), appx_part,
                         item.page, toc_lookup, normative=normative)
            continue

        m_oldch = OLD_CHAPTER_HEAD.match(text)
        if m_oldch and cur_appendix is None:
            num = f"第{m_oldch.group(1)}章"
            title = _clean_heading_title(m_oldch.group(2))
            if not title:
                title = _join_split_title(_next_nonempty(stream, index, 3))
            if title and len(title) <= 22 and not PUNCT_END.search(title):
                _flush(parsed, cur)
                cur = None
                cur_chapter = num
                cur_section = None
                seen_chapters.add((item.page_part, num))
                _add_chapter(parsed, "chapter", num, title, item.page_part,
                             item.page, toc_lookup)
                continue

        m_olds = OLD_SECTION_HEAD.match(text)
        if m_olds and cur_appendix is None:
            sid = f"第{m_olds.group(1)}节"
            title = _clean_heading_title(m_olds.group(2))
            if title and len(title) <= 24 and not PUNCT_END.search(title):
                _flush(parsed, cur)
                cur = None
                cur_section = sid
                _add_chapter(parsed, "section", sid, title, item.page_part,
                             item.page, toc_lookup)
                continue

        # PDF 文本层常把章号单独成行，标题在下一行或被 OCR 打散。
        # 只在对得上目录、顺序正确、且后面紧跟条文、位置靠页首时认作章标题。
        m_bare = re.fullmatch(r"(\d{1,2})", text)
        if m_bare:
            num = m_bare.group(1)
            toc_entry = toc_lookup.get(("chapter", num))
            near_top = not item.line.bbox or item.line.bbox[1] <= 260
            sequential = (cur_chapter is None or
                          (cur_chapter.isdigit() and int(num) == int(cur_chapter) + 1))
            if (toc_entry and cur_appendix is None and near_top and sequential
                    and _lookahead_has_clause(_next_nonempty(stream, index, 6))):
                _flush(parsed, cur)
                cur = None
                cur_chapter = num
                cur_section = None
                seen_chapters.add((item.page_part, cur_chapter))
                _add_chapter(parsed, "chapter", cur_chapter,
                             toc_entry.get("title", ""), item.page_part,
                             item.page, toc_lookup)
                continue

        m_ch = CHAPTER_HEAD.match(text)
        if m_ch and cur_appendix is None:
            ch_no = _normalize_chapter_token(m_ch.group(1))
            ch_title = _clean_heading_title(m_ch.group(2))
            if ch_no and ch_title and _accept_chapter(
                    ch_no, ch_title, stream, index,
                    cur_chapter, seen_chapters, item.page_part,
                    toc_lookup):
                _flush(parsed, cur)
                cur = None
                cur_chapter = ch_no
                cur_section = None
                cur_appendix = None
                seen_chapters.add((item.page_part, cur_chapter))
                _add_chapter(parsed, "chapter", cur_chapter, ch_title,
                             item.page_part, item.page, toc_lookup)
                continue

        m_sec = APPX_SECTION_HEAD.match(text)
        if m_sec and _accept_appendix_section(m_sec.group(1), m_sec.group(2),
                                              stream, index, cur_appendix,
                                              seen_chapters, item.page_part):
            appx_part = _clause_part(item.page_part, cur_appendix)
            _flush(parsed, cur)
            cur = None
            cur_section = m_sec.group(1)
            seen_chapters.add((appx_part, cur_section))
            _add_chapter(parsed, "section", cur_section, m_sec.group(2), appx_part,
                         item.page, toc_lookup)
            continue

        m_sec = SECTION_HEAD.match(text)
        if (m_sec and cur_appendix is None
                and not (use_two_level and NUM2_HEAD.match(text))):
            sid, _ = _normalize_number_token(m_sec.group(1))
            sid = sid or m_sec.group(1)
            sec_title = _clean_heading_title(m_sec.group(2))
            if sec_title and _accept_section(sid, sec_title, stream, index,
                                             cur_chapter, seen_chapters,
                                             item.page_part, toc_lookup):
                _flush(parsed, cur)
                cur = None
                cur_section = sid
                seen_chapters.add((item.page_part, cur_section))
                _add_chapter(parsed, "section", cur_section, sec_title,
                             item.page_part, item.page, toc_lookup)
                continue

        caption = _normalize_table_caption(text)
        if caption:
            table_no, title, continuation = caption
            if not title and not continuation:
                title = _neighbor_table_title(stream, index)
            parsed.caption_drafts.append({
                "table_no": table_no, "title": title, "page": item.page,
                "bbox": list(item.line.bbox) if item.line.bbox else None,
                "part": _clause_part(item.page_part, cur_appendix),
                "parent_clause_no": cur.clause_no if cur else "",
                "continuation": continuation,
                "caption_text": text,
                "line_index": index,
            })
            if cur:
                cur.lines.append(item.line)
            continue

        head = _clause_head(text, schema.DOC_ENGINEERING,
                            in_appendix=cur_appendix is not None,
                            two_level=use_two_level)
        if head:
            clause_no, rest, changed, kind = head
            table_ref = bool(TABLE_REF_REST.match(rest)) and prev.rstrip().endswith("表")
            if table_ref:
                if cur:
                    cur.lines.append(item.line)
                else:
                    parsed.preamble.append({"part": item.page_part,
                                            "page": item.page, "text": text})
                continue
            if not rest:
                nxt = _next_nonempty(stream, index, 1)
                if nxt and _is_reference_rest(nxt[0]):
                    # 条号在上一行末、引用文字在下一行首，不是新条文
                    if cur:
                        cur.lines.append(item.line)
                    else:
                        parsed.preamble.append({"part": item.page_part,
                                                "page": item.page, "text": text})
                    continue
            part = _clause_part(item.page_part, cur_appendix)
            merged = _merge_repeat(parsed, draft_index, part, clause_no, item)
            if merged is not None:
                if merged is not cur:
                    _flush(parsed, cur)
                cur = merged
                continue
            _flush(parsed, cur)
            cur = _start_draft(clause_no, rest, item, part, cur_chapter or "",
                               cur_section or "", cur_appendix,
                               normalized=changed)
            draft_index[(part, clause_no)] = cur
            continue

        if cur:
            cur.lines.append(item.line)
        else:
            parsed.preamble.append({"part": item.page_part, "page": item.page,
                                    "text": text})

    _flush(parsed, cur)
    _synthesize_missing_parts(parsed, stream)
    return parsed


def parse_policy(profiles: dict[str, Any], boundaries: dict[str, Any],
                 toc: dict[str, Any]) -> ParsedDoc:
    parsed = ParsedDoc()
    stream = _build_stream(profiles, boundaries, schema.DOC_POLICY)
    toc_lookup = _toc_lookup(toc)
    seen: set[tuple[str, str]] = set()
    draft_index: dict[tuple[str, str], Draft] = {}
    cur_chapter: str | None = None
    cur: Draft | None = None
    page_part: str | None = None

    for index, item in enumerate(stream):
        text = item.line.text.strip()
        if not text or _is_url_or_web_footer(text):
            continue
        if page_part is not None and item.page_part != page_part:
            _flush(parsed, cur)
            cur = None
            cur_chapter = None
        page_part = item.page_part

        if EXPLANATION_TITLE.match(text):
            _flush(parsed, cur)
            cur = None
            continue

        m = POLICY_CHAPTER_HEAD.match(text)
        if m and len(_collapse(m.group(2))) <= 24 and not PUNCT_END.search(_collapse(m.group(2))):
            _flush(parsed, cur)
            cur = None
            cur_chapter = f"第{m.group(1)}章"
            seen.add((item.page_part, cur_chapter))
            _add_chapter(parsed, "chapter", cur_chapter, m.group(2), item.page_part,
                         item.page, toc_lookup)
            continue

        m = POLICY_ARABIC_CHAPTER_HEAD.match(text)
        if m:
            _flush(parsed, cur)
            cur = None
            cur_chapter = m.group(1)
            seen.add((item.page_part, cur_chapter))
            _add_chapter(parsed, "chapter", cur_chapter, m.group(2), item.page_part,
                         item.page, toc_lookup)
            continue

        m = POLICY_ITEM_HEAD.match(text)
        title = _collapse(m.group(2)) if m else ""
        if m and _accept_policy_item(title, stream, index, cur, toc_lookup):
            _flush(parsed, cur)
            cur = None
            cur_chapter = f"{m.group(1)}、"
            seen.add((item.page_part, cur_chapter))
            _add_chapter(parsed, "chapter", cur_chapter, title, item.page_part,
                         item.page, toc_lookup)
            continue

        caption = _normalize_table_caption(text)
        if caption:
            table_no, title2, continuation = caption
            if not title2 and not continuation:
                title2 = _neighbor_table_title(stream, index)
            parsed.caption_drafts.append({
                "table_no": table_no, "title": title2, "page": item.page,
                "bbox": list(item.line.bbox) if item.line.bbox else None,
                "part": schema.PART_BODY, "parent_clause_no": cur.clause_no if cur else "",
                "continuation": continuation, "caption_text": text,
                "line_index": index,
            })
            if cur:
                cur.lines.append(item.line)
            continue

        head = _clause_head(text, schema.DOC_POLICY)
        if head:
            clause_no, rest, changed, kind = head
            merged = _merge_repeat(parsed, draft_index, item.page_part,
                                   clause_no, item)
            if merged is not None:
                if merged is not cur:
                    _flush(parsed, cur)
                cur = merged
                continue
            _flush(parsed, cur)
            cur = _start_draft(clause_no, rest, item, item.page_part,
                               cur_chapter or "", "", None, normalized=changed)
            draft_index[(item.page_part, clause_no)] = cur
            continue

        if cur:
            cur.lines.append(item.line)
        else:
            parsed.preamble.append({"part": item.page_part, "page": item.page,
                                    "text": text})

    _flush(parsed, cur)
    return parsed


def _synthesize_missing_parts(parsed: ParsedDoc,
                              stream: list[StreamItem]) -> None:
    """文本层缺失数字/条号被排版打散时，按章节与语义段落生成 synthetic 块。

    绝不伪造法定条号：块号用 ``S<章序>.<段序>``，``synthetic_id=true``，
    并写入 ``text_layer_unreadable_numbering`` 警告，等待 OCR/人工补录。
    """
    by_part: dict[str, list[StreamItem]] = {}
    for item in stream:
        by_part.setdefault(item.page_part, []).append(item)
    for part in (schema.PART_BODY, schema.PART_EXPLANATION):
        items = by_part.get(part) or []
        if any(d.part == part and any(line.text.strip() for line in d.lines)
               for d in parsed.clauses):
            continue
        text_all = "\n".join(item.line.text for item in items)
        if len(re.findall(r"[一-鿿]", text_all)) < 50:
            continue
        blocks: list[Draft] = []
        chapter = ""
        chapter_seq = 0
        current: list[TextLine] = []
        last: TextLine | None = None

        def flush() -> None:
            nonlocal current
            lines = [line for line in current if line.text.strip()]
            current = []
            if not lines:
                return
            heading = lines[0].text.strip()[:60]
            number = f"S{chapter_seq or 1}.{len(blocks) + 1}"
            blocks.append(Draft(clause_no=number, part=part, heading=heading,
                                lines=list(lines), chapter=chapter,
                                synthetic_id=True,
                                parent_id=chapter or part))

        for item in items:
            text = item.line.text.strip()
            if not text:
                continue
            m_ch = OLD_CHAPTER_HEAD.match(text) or CHAPTER_HEAD.match(text)
            if m_ch and len(text) <= 40 and _looks_like_heading_text(text):
                flush()
                chapter_seq += 1
                chapter = text[:30]
                continue
            m_sec = OLD_SECTION_HEAD.match(text) or SECTION_HEAD.match(text)
            if m_sec and len(text) <= 40:
                flush()
                continue
            if current and last and last.bbox and item.line.bbox:
                if item.line.bbox[1] - last.bbox[3] > 8:
                    flush()
            if not item.line.bbox:
                item.line.bbox = None
            current.append(item.line)
            last = item.line
        flush()
        if not blocks:
            continue
        parsed.clauses.extend(blocks)
        parsed.anomalies.append(schema.anomaly(
            schema.ANOM_TEXT_LAYER_UNREADABLE, schema.SEVERITY_WARN,
            f"{part}文本层未识别到可切分的法定条号（数字缺失或被排版打散），"
            f"已按章节与段落生成 {len(blocks)} 个 synthetic 块",
            part=part,
            suggested_action="需要法定条号时须 OCR 或人工补录；synthetic 块不可作为条号引用"))


def _accept_policy_item(title: str, stream: list[StreamItem], index: int,
                        cur: Draft | None,
                        toc_lookup: dict[tuple[str, str], dict[str, Any]]) -> bool:
    if not title or len(title) > 24 or PUNCT_END.search(title):
        return False
    keywords = ("总则", "范围", "适用", "职责", "组织", "机构", "工作", "程序",
                "管理", "监督", "附则", "其他", "要求", "原则", "目标", "内容")
    if any(key in title for key in keywords):
        return True
    for text in _next_nonempty(stream, index, 3):
        if POLICY_CLAUSE_HEAD.match(text) or _clause_head(text, schema.DOC_POLICY):
            return True
    return cur is None


def parse_guideline(profiles: dict[str, Any], boundaries: dict[str, Any],
                    toc: dict[str, Any]) -> ParsedDoc:
    """无编号导则：一级/二级标题 + 语义段落块，块号 S1.1，synthetic_id=true。"""
    parsed = ParsedDoc()
    stream = _build_stream(profiles, boundaries, schema.DOC_UNNUMBERED)
    chapter_no = 0
    section_no = 0
    block_no = 0
    cur_chapter = ""
    cur_section = ""
    cur_heading = ""
    buffer: list[TextLine] = []
    last_page: int | None = None

    def flush_block() -> None:
        nonlocal block_no, buffer, last_page
        if not buffer:
            return
        block_no += 1
        no = f"S{max(1, chapter_no)}.{block_no}"
        draft = Draft(clause_no=no, part=schema.PART_BODY,
                      heading=cur_heading or _collapse(buffer[0].text)[:40],
                      chapter=f"S{max(1, chapter_no)}",
                      section=cur_section,
                      synthetic_id=True,
                      parent_id=cur_section or f"S{max(1, chapter_no)}")
        draft.lines.extend(buffer)
        parsed.clauses.append(draft)
        buffer = []
        last_page = None

    for item in stream:
        text = item.line.text.strip()
        if not text:
            continue
        if EXPLANATION_TITLE.match(text):
            flush_block()
            continue
        m1 = GUIDE_L1_HEAD.match(text)
        if m1 and len(_collapse(m1.group(2))) <= 30 and not PUNCT_END.search(_collapse(m1.group(2))):
            if (chapter_no == 0 and buffer
                    and all(len(_collapse(line.text)) < 40
                            and not PUNCT_END.search(_collapse(line.text))
                            for line in buffer)):
                # 第一个一级标题前的短行是文档大标题，不单独成块
                buffer = []
            else:
                flush_block()
            chapter_no += 1
            section_no = 0
            block_no = 0
            cur_chapter = f"S{chapter_no}"
            cur_section = cur_chapter
            cur_heading = _collapse(m1.group(2))
            _add_chapter(parsed, "chapter", cur_chapter, cur_heading, schema.PART_BODY,
                         item.page, {}, synthetic=True)
            continue
        m2 = GUIDE_L2_HEAD.match(text)
        if m2 and len(_collapse(m2.group(2))) <= 30 and not PUNCT_END.search(_collapse(m2.group(2))):
            flush_block()
            section_no += 1
            block_no = 0
            cur_section = f"S{max(1, chapter_no)}.{section_no}"
            cur_heading = _collapse(m2.group(2))
            _add_chapter(parsed, "section", cur_section, cur_heading, schema.PART_BODY,
                         item.page, {}, synthetic=True)
            continue
        if last_page is not None and item.page != last_page and buffer:
            flush_block()
        last_page = item.page
        item.line.page = item.page
        buffer.append(item.line)
    flush_block()
    return parsed


def parse_partial(profiles: dict[str, Any], boundaries: dict[str, Any],
                  toc: dict[str, Any], *, target_standard: str = "") -> ParsedDoc:
    parsed = ParsedDoc()
    stream = _build_stream(profiles, boundaries, schema.DOC_PARTIAL)
    cur: Draft | None = None
    for index, item in enumerate(stream):
        text = item.line.text.strip()
        if not text:
            continue
        head = _clause_head(text, schema.DOC_PARTIAL)
        if head:
            clause_no, rest, changed, kind = head
            lookahead = " ".join([rest] + _next_nonempty(stream, index, 4))
            action_match = REVISION_ACTION.search(rest) or REVISION_ACTION.search(lookahead)
            if action_match:
                _flush(parsed, cur)
                cur = _start_draft(clause_no, rest, item, schema.PART_REVISION,
                                   "", "", None, normalized=changed,
                                   action=action_match.group(1),
                                   target_standard=target_standard)
                continue
            if cur is not None:
                cur.lines.append(item.line)
                continue
        if cur:
            cur.lines.append(item.line)

    _flush(parsed, cur)

    if parsed.clauses:
        items = [{"target_clause_no": clause.clause_no, "action": clause.action,
                  "page": clause.lines[0].page if clause.lines else None}
                 for clause in parsed.clauses]
        effective = _find_effective_date(profiles)
        parsed.partial_revision = {
            "target_standard": target_standard or None,
            "effective_date": effective,
            "items": items,
        }
        if not target_standard:
            parsed.anomalies.append(schema.anomaly(
                schema.ANOM_PARTIAL_REVISION, schema.SEVERITY_WARN,
                "局部修订件未识别到目标标准号",
                part=schema.PART_REVISION,
                suggested_action="人工补录 target_standard 后重新绑定"))
    else:
        parsed.anomalies.append(schema.anomaly(
            schema.ANOM_PARTIAL_REVISION, schema.SEVERITY_ERROR,
            "未识别出带修订动作的目标准条号，局部修订件无法自动绑定",
            part=schema.PART_REVISION,
            suggested_action="人工确认目标标准号与修订条号，补充局部修订对照表"))
        # 不伪造目标条号：退化为带 synthetic_id 的段落块
        block_no = 0
        buffer: list[TextLine] = []
        for item in stream:
            text = item.line.text.strip()
            if not text:
                continue
            if GUIDE_L1_HEAD.match(text) or GUIDE_L2_HEAD.match(text):
                if buffer:
                    block_no += 1
                    draft = Draft(clause_no=f"S1.{block_no}", part=schema.PART_REVISION,
                                  heading=_collapse(buffer[0].text)[:40],
                                  synthetic_id=True, parent_id="S1",
                                  target_standard=target_standard, action="")
                    draft.lines.extend(buffer)
                    parsed.clauses.append(draft)
                    buffer = []
                continue
            buffer.append(item.line)
        if buffer:
            block_no += 1
            draft = Draft(clause_no=f"S1.{block_no}", part=schema.PART_REVISION,
                          heading=_collapse(buffer[0].text)[:40],
                          synthetic_id=True, parent_id="S1",
                          target_standard=target_standard, action="")
            draft.lines.extend(buffer)
            parsed.clauses.append(draft)
    return parsed


def _find_effective_date(profiles: dict[str, Any]) -> str | None:
    text = "\n".join(r.clean_text for r in profiles["regions"][:10])
    m = re.search(r"自\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*起", text)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return None


# ---------------------------------------------------------------------------
# 条文收尾
# ---------------------------------------------------------------------------
def _page_regions(profiles: dict[str, Any]) -> dict[int, list[PageRegion]]:
    out: dict[int, list[PageRegion]] = {}
    for region in profiles["regions"]:
        out.setdefault(region.physical_page, []).append(region)
    return out


def _combine_extraction(regions: list[PageRegion]) -> str:
    kinds = {r.extraction for r in regions}
    if kinds <= {schema.EXTRACTION_TEXT_LAYER}:
        return schema.EXTRACTION_TEXT_LAYER
    if kinds == {schema.EXTRACTION_OCR}:
        return schema.EXTRACTION_OCR
    return schema.EXTRACTION_HYBRID


def _combine_readable(regions: list[PageRegion]) -> str:
    order = {schema.UNREADABLE: 0, schema.OCR_SUSPECT: 1, schema.READABLE: 2}
    worst = min(regions, key=lambda r: order.get(r.readable, 2))
    return worst.readable


def _clause_extraction(pages: Iterable[int],
                       page_regions: dict[int, list[PageRegion]]) -> str:
    kinds: set[str] = set()
    for page in pages:
        for region in page_regions.get(page, []):
            kinds.add(region.extraction)
    if kinds <= {schema.EXTRACTION_TEXT_LAYER}:
        return schema.EXTRACTION_TEXT_LAYER
    if kinds == {schema.EXTRACTION_OCR}:
        return schema.EXTRACTION_OCR
    return schema.EXTRACTION_HYBRID


def _clause_bbox_union(lines: list[TextLine]) -> list[float] | None:
    boxes = [line.bbox for line in lines if line.bbox]
    if not boxes:
        return None
    return [round(min(b[0] for b in boxes), 1), round(min(b[1] for b in boxes), 1),
            round(max(b[2] for b in boxes), 1), round(max(b[3] for b in boxes), 1)]


def _mandatory(draft: Draft, code: str | None, doc_type: str) -> bool | None:
    if doc_type != schema.DOC_ENGINEERING:
        return None
    if draft.part == schema.PART_EXPLANATION:
        return None
    if code and re.match(r"^GB\s*55\d{3}", code, re.I):
        return True
    if draft.mandatory_bold:
        return True
    return None


def _table_box_index(tables: list[dict[str, Any]]) -> dict[int, list[list[float]]]:
    """按物理页汇总已归属 tables[] 的表格 bbox，用于从条文中剔除表内散字。"""
    index: dict[int, list[list[float]]] = {}
    for table in tables:
        page_boxes = table.get("page_bboxes") or {}
        if not page_boxes and table.get("bbox"):
            page_boxes = {table.get("page_from"): table["bbox"]}
        for page, box in page_boxes.items():
            try:
                page_no = int(page)
            except (TypeError, ValueError):
                continue
            if box:
                index.setdefault(page_no, []).append(list(box))
    return index


def _line_in_table(line: TextLine,
                   table_boxes: dict[int, list[list[float]]]) -> bool:
    if not line.bbox or not line.page:
        return False
    boxes = table_boxes.get(line.page)
    if not boxes:
        return False
    center_x = (line.bbox[0] + line.bbox[2]) / 2
    center_y = (line.bbox[1] + line.bbox[3]) / 2
    for x0, y0, x1, y1 in boxes:
        if x0 - 2 <= center_x <= x1 + 2 and y0 - 2 <= center_y <= y1 + 2:
            return True
    return False


def finalize_clauses(parsed: ParsedDoc, profiles: dict[str, Any],
                     metadata: dict[str, Any], doc_type: str,
                     *, table_boxes: dict[int, list[list[float]]] | None = None,
                     ) -> list[dict[str, Any]]:
    page_regions = _page_regions(profiles)
    book_pages: dict[int, int | None] = {}
    for page, regions in page_regions.items():
        book_pages[page] = next((r.book_page for r in regions if r.book_page), None)
    out: list[dict[str, Any]] = []
    for draft in parsed.clauses:
        if not draft.lines:
            continue
        pages = sorted({line.page or draft.lines[0].page for line in draft.lines})
        pages = [p for p in pages if isinstance(p, int) and p > 0]
        if not pages:
            continue
        page_spans: list[dict[str, Any]] = []
        for page in pages:
            page_lines = [line for line in draft.lines if line.page == page]
            page_spans.append({"page": page, "bbox": _clause_bbox_union(page_lines)})
        extraction = _clause_extraction(pages, page_regions)
        mandatory = _mandatory(draft, metadata.get("standard_code"), doc_type)
        readable_bad = any(
            _combine_readable(page_regions.get(page, [])) != schema.READABLE
            for page in pages)
        clean_lines = [line for line in draft.lines
                       if not (table_boxes and _line_in_table(line, table_boxes))]
        if not clean_lines:
            clean_lines = draft.lines[:1]
        clean_text = "\n".join(line.text for line in clean_lines)
        raw_text = "\n".join((line.raw or line.text) for line in draft.lines)
        clause = {
            "clause_no": draft.clause_no,
            "part": draft.part,
            "synthetic_id": draft.synthetic_id,
            "parent_id": draft.parent_id,
            "heading": draft.heading,
            "raw_text": raw_text,
            "clean_text": clean_text,
            "text_sha256": schema.text_sha256(clean_text),
            "page_from": pages[0],
            "page_to": pages[-1],
            "book_page_from": book_pages.get(pages[0]),
            "book_page_to": book_pages.get(pages[-1]),
            "page_spans": page_spans,
            "tables": [],
            "cross_refs": [],
            "is_mandatory": mandatory,
            "extraction_source": extraction,
            "needs_review": bool(extraction != schema.EXTRACTION_TEXT_LAYER
                                 or readable_bad or mandatory is True),
        }
        if doc_type == schema.DOC_PARTIAL:
            clause["target_standard"] = draft.target_standard or metadata.get("standard_code")
            clause["target_clause_no"] = draft.clause_no
            clause["action"] = draft.action
        out.append(clause)
    # 记录污染条号归一（供 anomaly 使用）
    parsed.anomalies.extend(
        schema.anomaly(schema.ANOM_CLAUSE_NORMALIZED, schema.SEVERITY_WARN,
                       "条文号含 OCR/排版污染字符，已按数值归一用于切分；原文保留在 raw_text",
                       part=draft.part, clause_no=draft.clause_no,
                       page=draft.lines[0].page if draft.lines else None,
                       suggested_action="对照原页确认条号，必要时在 review_ledger 记录差异")
        for draft in parsed.clauses if draft.normalized)
    return out


# ---------------------------------------------------------------------------
# 表格
# ---------------------------------------------------------------------------
def _table_rows(table) -> list[list[str]]:
    try:
        raw = table.extract()
    except Exception:
        return []
    rows: list[list[str]] = []
    for row in raw or []:
        rows.append([("" if cell is None else
                      re.sub(r"\s+", " ", str(cell)).strip()) for cell in row])
    rows = [row for row in rows if any(cell for cell in row)]
    return rows


def _header_row_count(rows: list[list[str]]) -> int:
    if not rows:
        return 0
    count = 1
    if len(rows) > 1:
        first = rows[0]
        second = rows[1]
        keywords = ("等级", "类别", "项目", "名称", "指标", "构件", "检查",
                    "评定", "单位", "层次", "部位", "类型")
        merged = any(cell == "" for cell in first)
        short = all(len(cell) <= 16 for cell in second if cell)
        punct = any(SENTENCE_PUNCT.search(cell) for cell in second)
        if merged and short and not punct and any(
                any(key in cell for key in keywords) for cell in second if cell):
            count = 2
    return count


def _pad(row: list[str], width: int) -> list[str]:
    return list(row) + [""] * (width - len(row))


def _compress_empty_columns(headers: list[list[str]],
                            rows: list[list[str]]) -> tuple[list[list[str]], list[list[str]]]:
    """删除整列为空的“幽灵列”，并保持表头与数据行同步裁列。

    表头为空且数据极其稀疏（<= 1 格或 5% 行）的列视为合并单元格产生的
    幽灵列；若该列仍有孤立数值，先把它并到同行最近的空单元格，避免丢数据。
    """
    width = max([len(row) for row in headers + rows] or [0])
    if width <= 1:
        return headers, rows
    header_filled = [
        any(column < len(row) and (row[column] or "").strip() for row in headers)
        for column in range(width)
    ]
    filled = [
        sum(1 for row in rows if column < len(row) and (row[column] or "").strip())
        for column in range(width)
    ]
    sparse_limit = max(1, len(rows) // 20)
    candidates = {column for column in range(width)
                  if not header_filled[column] and filled[column] <= sparse_limit}
    keep = [column for column in range(width) if column not in candidates]
    if not keep:
        return headers, rows
    for column in sorted(candidates):
        populated = [(index, row[column]) for index, row in enumerate(rows)
                     if column < len(row) and (row[column] or "").strip()]
        if not populated:
            continue
        if len(populated) > 1:
            keep.append(column)
            continue
        index, value = populated[0]
        targets = [target for target in keep
                   if (rows[index][target] if target < len(rows[index]) else "") == ""]
        if not targets:
            keep.append(column)
            continue
        target = min(targets, key=lambda item: (0 if item > column else 1,
                                                abs(item - column)))
        row = rows[index]
        if target >= len(row):
            row.extend([""] * (target - len(row) + 1))
        row[target] = value
    if len(keep) == width:
        return headers, rows
    keep.sort()

    def cut(row: list[str]) -> list[str]:
        return [row[column] if column < len(row) else "" for column in keep]

    return [cut(row) for row in headers], [cut(row) for row in rows]


def table_markdown(headers: list[list[str]], rows: list[list[str]]) -> str:
    if not headers and not rows:
        return ""
    width = max([len(row) for row in headers + rows] or [0])
    if width == 0:
        return ""

    def cell(value: str) -> str:
        return (value or "").replace("|", "\\|").replace("\n", " ")

    lines: list[str] = []
    for row in headers:
        lines.append("| " + " | ".join(cell(v) for v in _pad(row, width)) + " |")
    lines.append("| " + " | ".join(["---"] * width) + " |")
    for row in rows:
        lines.append("| " + " | ".join(cell(v) for v in _pad(row, width)) + " |")
    return "\n".join(lines)


def _extract_units(texts: Iterable[str]) -> list[str]:
    units: list[str] = []
    for text in texts:
        for match in re.finditer(r"单位\s*[:：]\s*([^\s，。；、]+)", text or ""):
            if match.group(1) not in units:
                units.append(match.group(1))
        for match in re.finditer(r"[（(]\s*([A-Za-zμ㎡%‰·/^0-9.]+)\s*[）)]", text or ""):
            value = match.group(1)
            if value and value not in units and re.search(r"[A-Za-zμ㎡%‰]", value):
                units.append(value)
    return units


_HEADING_STOP_PREFIX = re.compile(
    r"^(?:应|宜|可|不|对|当|在|根据|经|若|如|由|为|其|本|该|按|以|使|所|表中)")


def _looks_like_heading_text(title: str) -> bool:
    title = _collapse(title or "")
    return bool(title) and len(title) <= 30 and not PUNCT_END.search(title) \
        and not _HEADING_STOP_PREFIX.match(title)


def _breaks_table_block(text: str) -> bool:
    """表注之后遇到新表题/条文/章节目录，说明表格块已结束。"""
    if _clause_head(text, schema.DOC_ENGINEERING) or _normalize_table_caption(text):
        return True
    for pattern in (CHAPTER_HEAD, SECTION_HEAD, APPX_SECTION_HEAD):
        match = pattern.match(text)
        if match and _looks_like_heading_text(match.groups()[-1]):
            return True
    if _appendix_heading(text):
        return True
    return False


def _line_after_table(lines: list[TextLine], table_bbox: list[float] | None,
                      caption_text: str = "") -> tuple[list[str], bool]:
    notes: list[str] = []
    marker = False
    started = False
    single_unnumbered = False
    bottom = table_bbox[3] if table_bbox else 0.0
    for line in lines:
        text = line.text.strip()
        if not text:
            continue
        if line.bbox and line.bbox[1] <= bottom:
            continue
        if caption_text and text == caption_text:
            continue
        if line.bbox and line.bbox[1] > bottom + 260:
            break
        if re.match(r"^注\s*\d*\s*[:：]?", text):
            marker = True
            started = True
            if re.match(r"^注\s*[:：]", text):
                # “注:”开头且无 1/2 序号的单条表注
                single_unnumbered = True
            notes.append(text)
            continue
        if _breaks_table_block(text):
            break
        if started:
            if (single_unnumbered and notes
                    and notes[-1].rstrip().endswith("。")
                    and (re.match(r"^\d+\s{2,}", text)
                         or re.match(r"^\d+[)）]", text))):
                # 无序号表注已收尾，后面的正文款号/项号不属于表注
                break
            # 注序号只认 “1.” “2、”，不能把 “3.5.7” 这类条号当表注吞掉
            if re.match(r"^\d{1,2}\s*[.、](?!\d)", text) and len(text) < 200:
                notes.append(text)
                continue
            if len(text) < 120:
                notes.append(text)
                continue
            break
    return notes, marker


def collect_tables(doc: fitz.Document, profiles: dict[str, Any],
                   parsed: ParsedDoc) -> list[dict[str, Any]]:
    try:
        fitz.no_recommend_layout()
    except Exception:
        pass
    page_regions = _page_regions(profiles)
    page_lines: dict[int, list[TextLine]] = {
        page: [line for region in regions for line in region.clean_lines]
        for page, regions in page_regions.items()
    }
    table_cache: dict[int, list[Any]] = {}

    def tables_on(page: int) -> list[Any]:
        if page not in table_cache:
            try:
                table_cache[page] = list(doc[page - 1].find_tables().tables)
            except Exception:
                table_cache[page] = []
        return table_cache[page]

    tables: list[dict[str, Any]] = []
    used: set[tuple[int, int]] = set()
    captions = sorted(parsed.caption_drafts,
                      key=lambda c: (c["page"], (c["bbox"] or [0, 0, 0, 0])[1],
                                     c.get("line_index", 0)))

    def build(caption: dict[str, Any], table) -> dict[str, Any]:
        rows = _table_rows(table)
        header_count = _header_row_count(rows)
        headers = rows[:header_count]
        data = rows[header_count:]
        headers, data = _compress_empty_columns(headers, data)
        bbox = [round(float(v), 1) for v in table.bbox]
        footnotes, marker = _line_after_table(page_lines.get(caption["page"], []),
                                              bbox, caption.get("caption_text", ""))
        width = max([len(row) for row in headers + data] or [0])
        nearby_units = [line.text for line in page_lines.get(caption["page"], [])
                        if "单位" in line.text]
        return {
            "table_no": caption["table_no"],
            "title": caption["title"],
            "parent_clause_no": caption.get("parent_clause_no", ""),
            "part": caption.get("part", schema.PART_BODY),
            "page_from": caption["page"],
            "page_to": caption["page"],
            "headers": headers,
            "rows_json": data,
            "markdown": table_markdown(headers, data),
            "units": _extract_units([caption.get("title", ""), caption.get("caption_text", "")]
                                    + nearby_units
                                    + [cell for row in headers for cell in row]),
            "footnotes": footnotes,
            "bbox": bbox,
            "page_bboxes": {caption["page"]: bbox},
            "caption_found": True,
            "continued_from": [],
            "column_count": width,
            "has_note_marker": marker,
        }

    def merge_into(previous: dict[str, Any], current: dict[str, Any]) -> None:
        headers = current.get("headers", [])
        data = list(current.get("rows_json", []))
        prev_headers = previous.get("headers", [])
        if headers and prev_headers and [_norm_title(" ".join(r)) for r in headers] == \
                [_norm_title(" ".join(r)) for r in prev_headers]:
            data = data
        elif data and prev_headers and \
                _norm_title(" ".join(data[0])) == _norm_title(" ".join(prev_headers[-1])):
            data = data[1:]
        previous["rows_json"].extend(data)
        previous["page_to"] = max(previous["page_to"], current["page_to"])
        if current.get("bbox"):
            previous.setdefault("page_bboxes", {})[current["page_from"]] = current["bbox"]
        previous.setdefault("continued_from", [])
        if current["page_from"] != previous["page_from"]:
            previous["continued_from"].append(current["page_from"])
        if current.get("footnotes"):
            previous["footnotes"].extend(current["footnotes"])
        previous["has_note_marker"] = bool(previous.get("has_note_marker")
                                           or current.get("has_note_marker"))
        for unit in current.get("units", []):
            if unit not in previous["units"]:
                previous["units"].append(unit)
        headers, rows = _compress_empty_columns(previous["headers"],
                                                previous["rows_json"])
        previous["headers"] = headers
        previous["rows_json"] = rows
        previous["column_count"] = max([len(row) for row in headers + rows] or [0])
        previous["markdown"] = table_markdown(headers, rows)

    for caption in captions:
        page = caption["page"]
        candidates = tables_on(page)
        chosen: tuple[int, Any] | None = None
        if caption.get("bbox"):
            cap = caption["bbox"]
            for idx, table in enumerate(candidates):
                if (page, idx) in used:
                    continue
                top = float(table.bbox[1])
                if top < cap[3] - 4 or top > cap[3] + 420:
                    continue
                overlap = min(cap[2], float(table.bbox[2])) - max(cap[0], float(table.bbox[0]))
                if overlap <= 0:
                    continue
                score = top - cap[3]
                if chosen is None or score < chosen[0]:
                    chosen = (score, idx)
        if chosen is None:
            for idx in range(len(candidates)):
                if (page, idx) not in used:
                    chosen = (0, idx)
                    break
        if chosen is None:
            parsed.anomalies.append(schema.anomaly(
                schema.ANOM_TABLE_CAPTION_MISSING, schema.SEVERITY_WARN,
                f"表题「{caption['caption_text']}」未找到对应表格对象",
                part=caption.get("part"), clause_no=caption.get("parent_clause_no"),
                page=page, suggested_action="核对原页表格是否由线条/文本框构成，必要时人工补录"))
            continue
        idx = chosen[1]
        used.add((page, idx))
        current = build(caption, candidates[idx])
        if caption.get("continuation"):
            previous = next((t for t in reversed(tables)
                             if t["table_no"] == caption["table_no"]), None)
            if previous is not None:
                merge_into(previous, current)
                continue
        previous_same = next((t for t in reversed(tables)
                              if t["table_no"] == caption["table_no"]
                              and t["part"] == caption.get("part")
                              and t["page_to"] in (page, page - 1)), None)
        if previous_same is not None:
            merge_into(previous_same, current)
            previous_same["caption_found"] = True
            continue
        tables.append(current)

    # 无表题表格：仅扫描有表题的页及下一页，避免对整本 PDF 调用版面分析
    scan_pages: set[int] = set()
    for caption in captions:
        scan_pages.add(caption["page"])
        if caption["page"] < doc.page_count:
            scan_pages.add(caption["page"] + 1)
    for page in sorted(scan_pages):
        for idx, table in enumerate(tables_on(page)):
            if (page, idx) in used:
                continue
            rows = _table_rows(table)
            if not rows:
                continue
            header_count = _header_row_count(rows)
            headers = rows[:header_count]
            data = rows[header_count:]
            headers, data = _compress_empty_columns(headers, data)
            width = max([len(row) for row in headers + data] or [0])
            previous = next((t for t in reversed(tables)
                             if t["page_to"] in (page, page - 1)
                             and t["column_count"] == width), None)
            if previous is not None:
                merge_into(previous, {
                    "headers": headers, "rows_json": data,
                    "page_from": page, "page_to": page,
                    "footnotes": [], "units": [],
                    "has_note_marker": False,
                })
                continue
            table_dict = {
                "table_no": "", "title": "", "parent_clause_no": "",
                "part": schema.PART_BODY, "page_from": page, "page_to": page,
                "headers": headers, "rows_json": data,
                "markdown": table_markdown(headers, data), "units": [],
                "footnotes": [], "bbox": [round(float(v), 1) for v in table.bbox],
                "page_bboxes": {page: [round(float(v), 1) for v in table.bbox]},
                "caption_found": False, "continued_from": [],
                "column_count": width, "has_note_marker": False,
            }
            tables.append(table_dict)
            parsed.anomalies.append(schema.anomaly(
                schema.ANOM_TABLE_CAPTION_MISSING, schema.SEVERITY_WARN,
                f"第 {page} 页表格缺少表题", page=page,
                suggested_action="补录表号/表题或确认是否属于续表"))
    _dedupe_table_numbers(tables, parsed)
    return tables


def _dedupe_table_numbers(tables: list[dict[str, Any]],
                          parsed: ParsedDoc) -> None:
    """非相邻页确实重号的表：加区分后缀并记 warn，不产生重复主键。

    同时清掉“续表但无数据行”的空壳表，避免它们成为 error。
    """
    empty = [t for t in tables if t.get("continued_from") and not t.get("rows_json")]
    for table in empty:
        parsed.anomalies.append(schema.anomaly(
            schema.ANOM_TABLE_INCOMPLETE, schema.SEVERITY_WARN,
            f"表 {table.get('table_no') or '?'} 的续表未提取到数据行，已跳过空壳",
            part=table.get("part"), page=table.get("page_from"),
            suggested_action="核对原页续表是否由图片/线条构成"))
    if empty:
        tables[:] = [t for t in tables if t not in empty]
    seen: dict[tuple[str, str], int] = {}
    for table in tables:
        table_no = table.get("table_no") or ""
        if not table_no:
            continue
        key = (table.get("part") or "", table_no)
        count = seen.get(key, 0) + 1
        seen[key] = count
        if count == 1:
            continue
        table["table_no"] = f"{table_no}〔{count}〕"
        parsed.anomalies.append(schema.anomaly(
            schema.ANOM_TABLE_DUPLICATE, schema.SEVERITY_WARN,
            f"表号 {table_no} 在第 {table.get('page_from')} 页重复且非相邻续表，"
            f"已加后缀「〔{count}〕」区分",
            part=table.get("part"), page=table.get("page_from"),
            suggested_action="人工确认是否为同一张表的不同片段"))


# ---------------------------------------------------------------------------
# 引用、术语、公式
# ---------------------------------------------------------------------------
def attach_table_refs(clauses: list[dict[str, Any]],
                      tables: list[dict[str, Any]]) -> None:
    # 表题在条文之前或跨页时，按页范围回挂到最近条文
    for table in tables:
        if not table.get("table_no") or table.get("parent_clause_no"):
            continue
        candidates = [clause for clause in clauses
                      if clause.get("part") == table.get("part")
                      and clause.get("page_from", 0) <= table.get("page_from", 0)
                      <= clause.get("page_to", 0)]
        if candidates:
            table["parent_clause_no"] = max(
                candidates, key=lambda c: c.get("page_from", 0))["clause_no"]
    by_clause: dict[tuple[str, str], list[str]] = {}
    for table in tables:
        if table.get("table_no") and table.get("parent_clause_no"):
            by_clause.setdefault((table["parent_clause_no"], table["part"]), []).append(
                table["table_no"])
    for clause in clauses:
        clause["tables"] = by_clause.get((clause["clause_no"], clause["part"]), [])


def fill_cross_refs(clauses: list[dict[str, Any]],
                    referenced: list[dict[str, Any]]) -> None:
    ref_keys = {_code_key(item["code"]) for item in referenced}
    for clause in clauses:
        text = clause["clean_text"]
        found: list[dict[str, str]] = []
        seen: set[tuple[str, str]] = set()

        def add(kind: str, target: str) -> None:
            key = (kind, target)
            if key in seen or not target:
                return
            seen.add(key)
            found.append({"type": kind, "target": target})

        for match in CLAUSE_REF.finditer(text):
            add("clause", re.sub(r"\s+", "", match.group(1)))
        for match in TABLE_REF.finditer(text):
            add("table", _normalize_table_no(match.group(1)))
        for match in APPENDIX_REF.finditer(text):
            add("appendix", match.group(1))
        for match in NAME_CODE_REF.finditer(text):
            add("standard", _normalize_code(match.group(2)))
        for match in CODE_RE.finditer(text):
            code = _normalize_code(match.group(1))
            if _code_key(code) not in ref_keys:
                continue
            add("standard", code)
        clause["cross_refs"] = found


def extract_terms(clauses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    terms: list[dict[str, Any]] = []
    for clause in clauses:
        if clause["part"] != schema.PART_BODY:
            continue
        if not re.match(r"^2\.1\.\d+$", clause["clause_no"]):
            continue
        heading = clause["heading"].strip()
        if not heading:
            continue
        term = re.split(r"[\s，。；：]", heading, maxsplit=1)[0]
        if not term:
            continue
        terms.append({
            "clause_no": clause["clause_no"],
            "term": term,
            "definition": clause["clean_text"],
            "page_from": clause["page_from"],
        })
    return terms


def _is_formula(text: str) -> bool:
    line = text.strip()
    if not line or line.startswith("表") or line.startswith("注"):
        return False
    if not re.search(r"[=＝]", line):
        return False
    if len(line) > 180:
        return False
    return bool(re.search(r"[√∑Σ∫Δσφλμ≤≥×÷±<>]", line)
                or re.search(r"[A-Za-z]\s*[=＝]\s*[\d(]", line))


def _latex_candidate(text: str) -> str:
    mapping = {
        "×": r"\times ", "÷": r"\div ", "≤": r"\leq ", "≥": r"\geq ",
        "±": r"\pm ", "√": r"\sqrt{}", "∑": r"\sum ", "Σ": r"\sum ",
        "∫": r"\int ", "Δ": r"\Delta ", "α": r"\alpha ", "β": r"\beta ",
        "γ": r"\gamma ", "σ": r"\sigma ", "φ": r"\varphi ", "λ": r"\lambda ",
        "μ": r"\mu ", "²": "^{2}", "³": "^{3}", "−": "-",
    }
    out = text
    for key, value in mapping.items():
        out = out.replace(key, value)
    return out


def extract_formulas(clauses: list[dict[str, Any]],
                     profiles: dict[str, Any]) -> list[dict[str, Any]]:
    line_index: dict[tuple[int, str], list[TextLine]] = {}
    for region in profiles["regions"]:
        for line in region.clean_lines:
            line_index.setdefault((region.physical_page, line.text.strip()), []).append(line)
    formulas: list[dict[str, Any]] = []
    for clause in clauses:
        for line in clause["clean_text"].splitlines():
            if not _is_formula(line):
                continue
            bbox = None
            page = clause["page_from"]
            for span in clause["page_spans"]:
                candidates = line_index.get((span["page"], line.strip()))
                if candidates:
                    page = span["page"]
                    bbox = list(candidates[0].bbox) if candidates[0].bbox else None
                    break
            formulas.append({
                "clause_no": clause["clause_no"],
                "part": clause["part"],
                "raw_text": line.strip(),
                "latex_candidate": _latex_candidate(line.strip()),
                "page": page,
                "bbox": bbox,
            })
    return formulas


def collect_referenced_standards(profiles: dict[str, Any],
                                 clauses: list[dict[str, Any]],
                                 own_code: str | None) -> list[dict[str, Any]]:
    own_key = _code_key(own_code or "")
    names: dict[str, str] = {}
    for region in profiles["regions"]:
        text = region.clean_text
        for match in NAME_CODE_REF.finditer(text):
            names[_code_key(_normalize_code(match.group(2)))] = _collapse(match.group(1))
    for clause in clauses:
        for match in NAME_CODE_REF.finditer(clause["clean_text"]):
            names.setdefault(_code_key(_normalize_code(match.group(2))),
                             _collapse(match.group(1)))
    found: dict[str, dict[str, Any]] = {}
    for region in profiles["regions"]:
        for match in CODE_RE.finditer(region.clean_text):
            code = _normalize_code(match.group(1))
            key = _code_key(code)
            if not key or key == own_key or key in found:
                continue
            found[key] = {"code": code, "name": names.get(key, ""),
                          "first_page": region.physical_page}
    for clause in clauses:
        for match in CODE_RE.finditer(clause["clean_text"]):
            code = _normalize_code(match.group(1))
            key = _code_key(code)
            if not key or key == own_key or key in found:
                continue
            found[key] = {"code": code, "name": names.get(key, ""),
                          "first_page": clause["page_from"]}
    return sorted(found.values(), key=lambda item: (_code_key(item["code"])))


# ---------------------------------------------------------------------------
# 文档类型与元数据
# ---------------------------------------------------------------------------
OLD_CLAUSE_HIT = re.compile(r"第\s*\d{1,2}(?:\s*[.．]\s*\d{1,2}){1,2}\s*条")
CODE_HINT = re.compile(
    r"(?:^|[^A-Za-z])(GB|JGJ|DB11|CECS|CJJ|JG)\s*/?\s*T?\s*\d", re.I)


def _inventory_role(entry: dict[str, Any] | None,
                    pdf_sha256: str | None) -> str | None:
    if not entry:
        return None
    for item in entry.get("files") or []:
        if pdf_sha256 and (item.get("file_sha256") or "").lower() == pdf_sha256.lower():
            return item.get("role")
    files = entry.get("files") or []
    return files[0].get("role") if len(files) == 1 else None


def detect_doc_type(edition_id: str, pdf_name: str,
                    page_texts: list[str], *, page_count: int | None = None,
                    inventory_role: str | None = None
                    ) -> tuple[str, str, str]:
    """返回 (doc_type, evidence, confidence)。"""
    head = "\n".join(page_texts[:3])
    short = f"{edition_id} {pdf_name}"
    # 局部修订必须有台账角色或“文件名 + 短件”双重证据；封面/前言出现
    # “局部修订”字样不足以把整本标准误判成补丁。
    partial = (inventory_role == "partial_revision"
               or ("局部修订" in short and page_count is not None and page_count < 60))
    if partial:
        return schema.DOC_PARTIAL, "台账角色或短件局部修订文件", "high"
    body = "\n".join(page_texts)
    numeric = len(re.findall(r"(?m)^\s*\d{1,2}(?:\.\s*\d{1,2}){2}\s+\S", body))
    old_style = len(OLD_CLAUSE_HIT.findall(body))
    policy = len(re.findall(r"第[一二三四五六七八九十百零〇]+条", body))
    chinese_chapter = len(re.findall(r"第[一二三四五六七八九十百零〇]+章", body))
    item_head = len(re.findall(r"(?m)^\s*[一二三四五六七八九十]+、\S", body))
    code_hint = bool(CODE_HINT.search(short))
    if numeric >= 5:
        return schema.DOC_ENGINEERING, f"正文 3 级条号 {numeric} 处", "high"
    if code_hint and (numeric >= 1 or old_style >= 3 or chinese_chapter >= 1):
        return (schema.DOC_ENGINEERING,
                f"标准编号 + 条号证据（三级 {numeric} / 旧式 {old_style} / "
                f"章 {chinese_chapter}）", "high")
    if code_hint:
        return schema.DOC_ENGINEERING, "标准编号优先判定为工程标准", "normal"
    if policy > 0:
        return schema.DOC_POLICY, f"第X条 {policy} 处", "high"
    if chinese_chapter > 0:
        return schema.DOC_POLICY, f"第X章 {chinese_chapter} 处", "normal"
    if item_head >= 2 and re.search(r"(导则|指南|技术要求|指导意见)", body + short):
        return schema.DOC_UNNUMBERED, f"一、式标题 {item_head} 处且无第X条", "high"
    if re.search(r"(导则|指南|技术要求|指导意见)", short):
        return schema.DOC_UNNUMBERED, "文件名含 导则/指南 且无编号条号", "normal"
    if re.search(r"〔\d{4}〕\s*\d+号|〔\d{4}〕\s*第?\s*\d+号", short + body):
        return schema.DOC_POLICY, "含 文号 且无编号条号", "normal"
    return schema.DOC_ENGINEERING, "无明确路由证据，默认按工程标准解析", "low"


def load_inventory_entry(path: str | Path, edition_id: str,
                         pdf_sha256: str | None = None) -> dict[str, Any] | None:
    """从台账 JSON 回填版次元数据；按 edition_id / PDF SHA / 编号+年份匹配。"""
    inventory_path = Path(path)
    if not inventory_path.exists():
        raise ValueError(f"inventory not found: {inventory_path}")
    payload = schema.read_json(inventory_path)
    editions = payload.get("editions") if isinstance(payload, dict) else payload
    if not isinstance(editions, list):
        raise ValueError(f"inventory has no editions list: {inventory_path}")
    wanted = _code_key(edition_id)
    for entry in editions:
        if not isinstance(entry, dict):
            continue
        if _code_key(str(entry.get("edition_id") or "")) == wanted:
            return entry
    if pdf_sha256:
        for entry in editions:
            if not isinstance(entry, dict):
                continue
            for item in entry.get("files") or []:
                if (item.get("file_sha256") or "").lower() == pdf_sha256.lower():
                    return entry
    return None


def extract_metadata(pdf: Path, edition_id: str, profiles: dict[str, Any],
                     doc_type: str, boundaries: dict[str, Any],
                     toc: dict[str, Any],
                     inventory_entry: dict[str, Any] | None = None) -> dict[str, Any]:
    head = "\n".join(r.clean_text for r in profiles["regions"][:6])
    raw_head = "\n".join(r.raw_text for r in profiles["regions"][:6])
    doc_no_match = (DOC_NO_RE.search(edition_id) or DOC_NO_RE.search(head)
                    or DOC_NO_RE.search(raw_head) or DOC_NO_RE.search(pdf.stem))
    doc_no = re.sub(r"\s+", "", doc_no_match.group(0)) if doc_no_match else None
    code = None
    if doc_type == schema.DOC_POLICY:
        # 政策件的编号取本文件文号；正文交叉引用的 DB11/GB 标准号一律不用
        code = doc_no or edition_id
    elif doc_type == schema.DOC_UNNUMBERED:
        # 无编号导则没有标准号；取不到文号就保持 null，不猜
        code = None
    else:
        m = CODE_RE.search(head)
        if m:
            code = _normalize_code(m.group(1))
        elif CODE_RE.search(edition_id):
            code = _normalize_code(CODE_RE.search(edition_id).group(1))
    name = ""
    for line in head.splitlines():
        text = line.strip()
        if 4 <= len(text) <= 70 and re.search(
                r"(标准|规范|规程|导则|办法|规定|条例|技术要求|通知|意见|细则)$", text) \
                and not re.search(r"(发布|实施|中华人民共和国|公告)", text):
            name = text
            break
    if not name:
        stem = pdf.stem
        m_name = re.search(r"\d{4}_(.+)$", stem)
        if m_name:
            name = m_name.group(1)
        elif "_" in stem:
            name = stem.split("_", 1)[1]
        else:
            name = edition_id
    status = "unknown"
    if inventory_entry:
        # 台账是版次名称/状态的权威来源，优先于封面启发式
        name = str(inventory_entry.get("name_zh") or name)
        status = str(inventory_entry.get("status") or status)
    version = None
    if doc_type in (schema.DOC_POLICY, schema.DOC_UNNUMBERED):
        m_year = re.search(r"〔(\d{4})〕", (code or "") + " " + edition_id)
        if not m_year:
            m_year = re.search(
                r"(?:成文日期|实施日期|发布(?:时间|日期))\s*[:：]?\s*(\d{4})", head)
        version = m_year.group(1) if m_year else None
    elif code:
        m_year = re.search(r"-(\d{4})$", code)
        version = m_year.group(1) if m_year else None
    elif re.search(r"-(\d{4})", edition_id):
        version = re.search(r"-(\d{4})", edition_id).group(1)
    elif re.search(r"〔(\d{4})〕", edition_id):
        version = re.search(r"〔(\d{4})〕", edition_id).group(1)

    def date_of(pattern: str) -> str | None:
        found = re.search(pattern, head)
        if not found:
            return None
        return f"{found.group(1)}-{int(found.group(2)):02d}-{int(found.group(3)):02d}"

    def date_near_label(label: str) -> str | None:
        found = re.search(
            rf"{label}\s*[:：]?\s*(\d{{4}})\s*[-年]\s*(\d{{1,2}})\s*[-月]\s*(\d{{1,2}})",
            head + "\n" + raw_head)
        if not found:
            return None
        return f"{found.group(1)}-{int(found.group(2)):02d}-{int(found.group(3)):02d}"

    try:
        source = str(pdf.resolve().relative_to(PROJECT))
    except ValueError:
        source = str(pdf.resolve())
    return {
        "edition_id": edition_id,
        "standard_code": code,
        "name_zh": name,
        "version": version,
        "status": status,
        "source_pdf": source,
        "source_pdf_sha256": schema.file_sha256(pdf),
        "page_count": profiles["page_count"],
        "doc_type": doc_type,
        "extractor_version": schema.EXTRACTOR_VERSION,
        "ocr_engine_version": profiles.get("ocr_engine_version", "unknown"),
        "publish_date": (date_of(r"(\d{4})\s*[-年]\s*(\d{1,2})\s*[-月]\s*(\d{1,2})\s*日?\s*发布")
                         or date_near_label("成文日期")),
        "implement_date": (date_of(r"(\d{4})\s*[-年]\s*(\d{1,2})\s*[-月]\s*(\d{1,2})\s*日?\s*实施")
                           or date_near_label("实施日期")),
        "part_boundaries": boundaries,
        "toc_pages": toc.get("pages", []),
    }


# ---------------------------------------------------------------------------
# 四件套
# ---------------------------------------------------------------------------
def build_page_coverage(profiles: dict[str, Any], clauses: list[dict[str, Any]],
                        boundaries: dict[str, Any], doc_type: str) -> dict[str, Any]:
    page_regions = _page_regions(profiles)
    by_page: dict[int, list[str]] = {}
    for clause in clauses:
        for page in range(clause["page_from"], clause["page_to"] + 1):
            by_page.setdefault(page, []).append(clause["clause_no"])
    pages: list[dict[str, Any]] = []
    for page in range(1, profiles["page_count"] + 1):
        regions = page_regions.get(page, [])
        if not regions:
            pages.append({"page": page, "role": schema.ROLE_BLANK, "part": "",
                          "extraction": schema.EXTRACTION_TEXT_LAYER,
                          "readable": schema.UNREADABLE, "char_count": 0,
                          "double_spread": False, "book_page": None,
                          "clause_nos": []})
            continue
        role = regions[0].role
        part = _page_part(page, boundaries, doc_type)
        if role in (schema.ROLE_COVER, schema.ROLE_PREFACE,
                    schema.ROLE_TOC, schema.ROLE_BLANK):
            part = ""
        elif role == schema.ROLE_APPENDIX:
            part = schema.PART_APPENDIX
        pages.append({
            "page": page,
            "role": role,
            "part": part,
            "extraction": _combine_extraction(regions),
            "readable": _combine_readable(regions),
            "char_count": sum(r.char_count for r in regions),
            "double_spread": any(r.double_spread for r in regions),
            "book_page": next((r.book_page for r in regions if r.book_page), None),
            "clause_nos": sorted(set(by_page.get(page, []))),
        })
    return {"edition_id": None, "page_count": profiles["page_count"],
            # 阶段 B 的逐页 page_profile 全量落盘（raw_text / clean_text 双轨）
            "page_profiles": profiles["pages"],
            "pages": pages}


def build_anomaly_queue(profiles: dict[str, Any], parsed: ParsedDoc,
                        metadata: dict[str, Any], clauses: list[dict[str, Any]],
                        toc: dict[str, Any], doc_type: str) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    items.extend(parsed.anomalies)
    for region in profiles["regions"]:
        if region.extraction == schema.EXTRACTION_OCR:
            items.append(schema.anomaly(
                schema.ANOM_OCR_SUSPECT, schema.SEVERITY_WARN,
                f"第 {region.physical_page} 页使用 OCR（{region.ocr_reason}），文本未经人工核验",
                page=region.physical_page,
                suggested_action="对照原页图像核验，review_ledger 中不得自动置 verified"))
        elif region.extraction == schema.EXTRACTION_HYBRID:
            items.append(schema.anomaly(
                schema.ANOM_OCR_SUSPECT, schema.SEVERITY_INFO,
                f"第 {region.physical_page} 页为文本层 + OCR 混合来源",
                page=region.physical_page))
        if region.readable == schema.UNREADABLE:
            items.append(schema.anomaly(
                schema.ANOM_PAGE_UNREADABLE, schema.SEVERITY_ERROR,
                f"第 {region.physical_page} 页不可读（{region.ocr_reason or '低文本'}）",
                page=region.physical_page,
                suggested_action="人工补录或重新扫描该页"))
        if region.double_spread:
            items.append(schema.anomaly(
                schema.ANOM_DOUBLE_SPREAD, schema.SEVERITY_INFO,
                f"第 {region.physical_page} 页判定为双页合扫（{region.side}）",
                page=region.physical_page,
                suggested_action="核对左右页条号与页码映射"))
        for note in region.normalization_notes:
            if note.startswith("suspected_clause_number_pollution"):
                items.append(schema.anomaly(
                    schema.ANOM_CLAUSE_NORMALIZED, schema.SEVERITY_WARN,
                    f"第 {region.physical_page} 页疑似污染条号：{note.split(':', 1)[-1]}",
                    page=region.physical_page,
                    suggested_action="对照原页确认条号，保留原文并登记差异"))
    if doc_type == schema.DOC_ENGINEERING and not toc.get("entries"):
        items.append(schema.anomaly(
            schema.ANOM_TOC_MISSING, schema.SEVERITY_WARN,
            "未解析到目录条目，无法做目录与正文对账",
            suggested_action="确认目次页是否有可识别文本层或补 OCR"))
    for clause in clauses:
        if not clause["synthetic_id"] and not re.match(
                r"^(?:\d|[A-Z]\.|第[一二三四五六七八九十])", clause["clause_no"]):
            items.append(schema.anomaly(
                schema.ANOM_STRUCTURE, schema.SEVERITY_ERROR,
                f"非法条号：{clause['clause_no']}",
                part=clause["part"], clause_no=clause["clause_no"],
                page=clause["page_from"],
                suggested_action="人工核对条号来源，禁止伪造"))
    return {
        "edition_id": metadata.get("edition_id"),
        "extractor_version": schema.EXTRACTOR_VERSION,
        "items": schema.sort_anomalies(schema.dedupe_anomalies(items)),
    }


def build_review_ledger(metadata: dict[str, Any], profiles: dict[str, Any],
                        clauses: list[dict[str, Any]]) -> dict[str, Any]:
    page_regions = _page_regions(profiles)
    pages = []
    for page in range(1, metadata["page_count"] + 1):
        regions = page_regions.get(page, [])
        state = _combine_readable(regions) if regions else schema.UNREADABLE
        pages.append({
            "page": page,
            "state": state,
            "extraction": _combine_extraction(regions) if regions else schema.EXTRACTION_TEXT_LAYER,
            "verified": False,
            "reviewed_by": "",
            "reviewed_on": None,
            "ai_diff_note": None,
        })
    entries = []
    for clause in clauses:
        entries.append({
            "clause_no": clause["clause_no"],
            "part": clause["part"],
            "text_sha256": clause["text_sha256"],
            "page_from": clause["page_from"],
            "page_to": clause["page_to"],
            "verified": False,
            "reviewed_by": "",
            "reviewed_on": None,
            "ai_diff_note": ("OCR 初稿，须对照原页图像人工核验"
                             if clause["extraction_source"] != schema.EXTRACTION_TEXT_LAYER
                             else None),
        })
    ledger = {
        "edition_id": metadata["edition_id"],
        "standard_code": metadata.get("standard_code"),
        "doc_type": metadata.get("doc_type"),
        "source_pdf_sha256": metadata["source_pdf_sha256"],
        "page_count": metadata["page_count"],
        "extractor_version": schema.EXTRACTOR_VERSION,
        "pages": pages,
        "clauses": entries,
        "verified_count": 0,
    }
    ledger["ledger_sha256"] = _sha256_text(schema.canonical_json(ledger))
    return ledger


def _sha256_text(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 顶层
# ---------------------------------------------------------------------------
def analyze_document(pdf: str | Path, edition_id: str, *,
                     doc_type: str | None = None,
                     enable_ocr: bool = True,
                     ocr_fn=None,
                     inventory: str | Path | None = None) -> dict[str, Any]:
    pdf_path = Path(pdf).resolve()
    profiles = profile_pdf(pdf_path, enable_ocr=enable_ocr, ocr_fn=ocr_fn)
    page_texts = []
    for page in range(1, profiles["page_count"] + 1):
        page_texts.append("\n".join(r.clean_text for r in profiles["regions"]
                                    if r.physical_page == page))
    inventory_entry = None
    if inventory is not None:
        inventory_entry = load_inventory_entry(
            inventory, edition_id, schema.file_sha256(pdf_path))
    role = _inventory_role(inventory_entry, schema.file_sha256(pdf_path))
    detected, evidence, confidence = detect_doc_type(
        edition_id, pdf_path.name, page_texts,
        page_count=profiles["page_count"], inventory_role=role)
    doc_type = doc_type or detected
    boundaries = profiles["boundaries"]
    toc = parse_toc(profiles, boundaries)
    metadata = extract_metadata(pdf_path, edition_id, profiles, doc_type, boundaries,
                                toc, inventory_entry=inventory_entry)

    if doc_type == schema.DOC_ENGINEERING:
        parsed = parse_engineering(profiles, boundaries, toc)
    elif doc_type == schema.DOC_POLICY:
        parsed = parse_policy(profiles, boundaries, toc)
    elif doc_type == schema.DOC_UNNUMBERED:
        parsed = parse_guideline(profiles, boundaries, toc)
    elif doc_type == schema.DOC_PARTIAL:
        target = metadata.get("standard_code") or ""
        parsed = parse_partial(profiles, boundaries, toc, target_standard=target)
    else:  # pragma: no cover
        raise ValueError(f"unsupported doc_type: {doc_type}")

    if confidence == "low":
        parsed.anomalies.append(schema.anomaly(
            schema.ANOM_DOC_TYPE, schema.SEVERITY_WARN,
            f"文档类型路由证据不足，按 {doc_type} 解析：{evidence}",
            suggested_action="用 --doc-type 显式指定后重跑"))

    doc = fitz.open(str(pdf_path))
    try:
        tables = collect_tables(doc, profiles, parsed)
    finally:
        doc.close()
    clauses = finalize_clauses(parsed, profiles, metadata, doc_type,
                               table_boxes=_table_box_index(tables))
    attach_table_refs(clauses, tables)
    referenced = collect_referenced_standards(profiles, clauses,
                                              metadata.get("standard_code"))
    fill_cross_refs(clauses, referenced)
    formulas = extract_formulas(clauses, profiles)
    terms = extract_terms(clauses) if doc_type == schema.DOC_ENGINEERING else []

    coverage = build_page_coverage(profiles, clauses, boundaries, doc_type)
    coverage["edition_id"] = edition_id
    anomalies = build_anomaly_queue(profiles, parsed, metadata, clauses, toc, doc_type)
    ledger = build_review_ledger(metadata, profiles, clauses)

    elements = {
        "metadata": metadata,
        "chapters": parsed.chapters,
        "appendices": parsed.appendices,
        "clauses": clauses,
        "tables": tables,
        "terms": terms,
        "referenced_standards": referenced,
        "formulas": formulas,
        "toc": toc,
        "preamble": parsed.preamble,
        "partial_revision": parsed.partial_revision,
    }
    return {
        "edition_id": edition_id,
        "slug": schema.edition_slug(edition_id),
        "doc_type": doc_type,
        "doc_type_evidence": evidence,
        "elements": elements,
        "page_coverage": coverage,
        "anomaly_queue": anomalies,
        "review_ledger": ledger,
    }


def write_outputs(result: dict[str, Any], out_root: str | Path) -> Path:
    out_dir = Path(out_root).resolve() / result["slug"]
    schema.guard_out_dir(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    schema.write_json(out_dir / schema.ELEMENTS_FILE, result["elements"])
    schema.write_json(out_dir / schema.PAGE_COVERAGE_FILE, result["page_coverage"])
    schema.write_json(out_dir / schema.ANOMALY_QUEUE_FILE, result["anomaly_queue"])
    schema.write_json(out_dir / schema.REVIEW_LEDGER_FILE, result["review_ledger"])
    return out_dir


def extract_document(pdf: str | Path, edition_id: str, *,
                     out_root: str | Path | None = None,
                     doc_type: str | None = None, force: bool = False,
                     enable_ocr: bool = True, ocr_fn=None,
                     inventory: str | Path | None = None,
                     ) -> tuple[dict[str, Any], Path | None]:
    result = analyze_document(pdf, edition_id, doc_type=doc_type,
                              enable_ocr=enable_ocr, ocr_fn=ocr_fn,
                              inventory=inventory)
    out_dir = None
    if out_root is not None:
        target = Path(out_root).resolve() / result["slug"]
        schema.guard_out_dir(target)
        if target.exists() and any(target.iterdir()) and not force:
            raise FileExistsError(f"output exists, use --force to overwrite: {target}")
        out_dir = write_outputs(result, out_root)
    return result, out_dir


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="v2 PDF 结构化拆分（阶段 C/D）")
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--edition-id", required=True)
    ap.add_argument("--out-root", default=str(PROJECT / schema.DEFAULT_OUT_ROOT))
    ap.add_argument("--doc-type", choices=schema.DOC_TYPES)
    ap.add_argument("--inventory",
                    help="台账 JSON（如 data/standards_work/inventory/standards_inventory.json），"
                         "用于回填 name_zh 与 status")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--no-ocr", action="store_true", help="禁用 OCR（仅用于文本层 PDF 调试）")
    args = ap.parse_args(argv)
    try:
        result, out_dir = extract_document(
            args.pdf, args.edition_id, out_root=args.out_root,
            doc_type=args.doc_type, force=args.force,
            enable_ocr=not args.no_ocr, inventory=args.inventory)
    except FileExistsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    metadata = result["elements"]["metadata"]
    print(f"{result['edition_id']}  doc_type={result['doc_type']}  "
          f"pages={metadata['page_count']}  clauses={len(result['elements']['clauses'])}  "
          f"tables={len(result['elements']['tables'])}  "
          f"anomalies={len(result['anomaly_queue']['items'])}")
    print(f"out: {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""阶段 E：自动机检。

用法::

    python3 -m pipeline.standards.v2.check --dir <edition_dir>
    python3 -m pipeline.standards.v2.check --root data/standards_work/elements_v2

机检项：
1. 物理页 1..N 全覆盖
2. 目录 vs 正文对账
3. 同章同节条号单调递增 / 跳号
4. 正文吞条模式扫描（含 1. o. 2）
5. 表格完整性
6. 正文 / 条文说明分界
7. 文本层 OCR 污染扫描（数字/比较符前的 诊/娑/多/士/飞/;;/?:/~）

结果合并回该 edition 的 ``anomaly_queue.json``，汇总写到
``<root>/_check/<slug>.md``；存在 error 时退出码 1。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from pipeline.standards.v2 import schema

PROJECT = Path(__file__).resolve().parents[3]

CHECK_NAMES = {
    1: "物理页 100% 覆盖",
    2: "目录 vs 正文对账",
    3: "条号单调递增 / 跳号",
    4: "正文吞条模式扫描",
    5: "表格完整性",
    6: "正文 / 条文说明分界",
    7: "文本层 OCR 污染扫描",
}

POLLUTED_SWALLOW = re.compile(
    r"(?<![\d.])(\d{1,3})\s*[.．]\s*[oOlI]\s*[.．]\s*(\d{1,3})(?![\d.])")
BARE_CLAUSE_LINE = re.compile(
    r"^\s*(\d{1,3}(?:\s*[.．]\s*\d{1,3}){2})(?=[\s　]|$)")
POLICY_CLAUSE_LINE = re.compile(r"^\s*(第\s*(?:[一二三四五六七八九十百零〇]+|\d{1,3})\s*条)")
# PDF 自带脏 OCR 文本层：数字/比较符前残留 诊/娑/多/士/飞 或 ;; ?: ~ 等符号
# ~ 只在前面不是数字时算污染（放过 3~8、1989~2001 这类合法区间）
DIRTY_TEXT_LAYER = re.compile(
    r"(?:[诊娑多士飞]|;;|::|\?:|:;|\?\?|(?<!\d)~)\s*(?=\d|[<>=≤≥])")
# 带单位/量词前缀的 ~ 仍是合法数值区间：7 度~9 度、3.9m~7.2m、0.1%~0.15%、1 个 ~2 个
_LEGAL_RANGE_PREFIX = re.compile(r"(?:\d|年|月|日|[mM]|%|％|个|度)\s*$")


# ---------------------------------------------------------------------------
# 载入与结果容器
# ---------------------------------------------------------------------------
def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _status(items: list[dict[str, Any]]) -> str:
    if any(item["severity"] == schema.SEVERITY_ERROR for item in items):
        return "fail"
    if any(item["severity"] == schema.SEVERITY_WARN for item in items):
        return "warn"
    return "pass"


def _item(type_: str, severity: str, detail: str, *, part: str = "",
          clause_no: str = "", page: int | None = None,
          suggested_action: str = "") -> dict[str, Any]:
    return schema.anomaly(type_, severity, detail, part=part, clause_no=clause_no,
                          page=page, suggested_action=suggested_action,
                          source=schema.SOURCE_CHECK)


# ---------------------------------------------------------------------------
# 1) 物理页覆盖
# ---------------------------------------------------------------------------
def check_page_coverage(elements: dict[str, Any], coverage: dict[str, Any],
                        ledger: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    metadata = elements.get("metadata") or {}
    page_count = metadata.get("page_count")
    pages = coverage.get("pages") or []
    if not isinstance(page_count, int) or page_count < 1:
        items.append(_item(schema.ANOM_PAGE_COVERAGE, schema.SEVERITY_ERROR,
                           f"metadata.page_count 非法：{page_count!r}",
                           suggested_action="核对 PDF 页数并重跑提取"))
        return items
    if len(pages) != page_count:
        items.append(_item(schema.ANOM_PAGE_COVERAGE, schema.SEVERITY_ERROR,
                           f"page_coverage 条目数 {len(pages)} != page_count {page_count}",
                           suggested_action="补齐 1..N 的页级记录"))
    numbers = [p.get("page") for p in pages]
    ints = [n for n in numbers if isinstance(n, int)]
    if len(ints) != len(numbers):
        items.append(_item(schema.ANOM_PAGE_COVERAGE, schema.SEVERITY_ERROR,
                           "page_coverage 存在非整数页码"))
    duplicates = sorted({n for n in ints if ints.count(n) > 1})
    if duplicates:
        items.append(_item(schema.ANOM_PAGE_COVERAGE, schema.SEVERITY_ERROR,
                           f"页码重复：{duplicates[:10]}",
                           suggested_action="每个物理页只能有一条覆盖记录"))
    expected = set(range(1, page_count + 1))
    missing = sorted(expected - set(ints))
    extra = sorted(set(ints) - expected)
    if missing:
        items.append(_item(schema.ANOM_PAGE_COVERAGE, schema.SEVERITY_ERROR,
                           f"缺失物理页：{missing[:20]}" + ("..." if len(missing) > 20 else ""),
                           suggested_action="补齐缺失页的角色/提取方式/可读性"))
    if extra:
        items.append(_item(schema.ANOM_PAGE_COVERAGE, schema.SEVERITY_ERROR,
                           f"页码越界：{extra[:20]}（page_count={page_count}）",
                           suggested_action="删除越界页或修正 page_count"))
    if ints != sorted(ints):
        items.append(_item(schema.ANOM_PAGE_COVERAGE, schema.SEVERITY_WARN,
                           "page_coverage 页码未按升序排列"))
    for page in pages:
        role = page.get("role")
        if role not in schema.PAGE_ROLES:
            items.append(_item(schema.ANOM_PAGE_COVERAGE, schema.SEVERITY_WARN,
                               f"第 {page.get('page')} 页角色非法：{role!r}"))
        extraction = page.get("extraction")
        if extraction not in schema.EXTRACTIONS:
            items.append(_item(schema.ANOM_PAGE_COVERAGE, schema.SEVERITY_WARN,
                               f"第 {page.get('page')} 页提取方式非法：{extraction!r}"))
        readable = page.get("readable")
        if readable not in schema.READABILITY:
            items.append(_item(schema.ANOM_PAGE_COVERAGE, schema.SEVERITY_WARN,
                               f"第 {page.get('page')} 页可读性非法：{readable!r}"))
        if readable == schema.UNREADABLE:
            items.append(_item(schema.ANOM_PAGE_UNREADABLE, schema.SEVERITY_ERROR,
                               f"第 {page.get('page')} 页不可读",
                               page=page.get("page"),
                               suggested_action="人工补录或重新扫描该页"))

    # ledger 页集合必须与 PDF 页数一致（v1 clause_ledger 的硬约束）
    ledger_pages = [p.get("page") for p in ledger.get("pages") or []]
    if not ledger_pages:
        items.append(_item(schema.ANOM_LEDGER_UNVERIFIED, schema.SEVERITY_ERROR,
                           "review_ledger.pages 为空",
                           suggested_action="重建 review_ledger 页级骨架"))
    elif ledger_pages != list(range(1, page_count + 1)):
        items.append(_item(schema.ANOM_LEDGER_UNVERIFIED, schema.SEVERITY_ERROR,
                           "review_ledger.pages 不是 1..page_count 的完整有序集合",
                           suggested_action="重建 review_ledger 页级骨架"))
    if ledger.get("page_count") not in (None, page_count):
        items.append(_item(schema.ANOM_LEDGER_UNVERIFIED, schema.SEVERITY_ERROR,
                           f"review_ledger.page_count={ledger.get('page_count')} "
                           f"与 metadata.page_count={page_count} 不一致"))
    if ledger.get("source_pdf_sha256") and metadata.get("source_pdf_sha256") \
            and ledger["source_pdf_sha256"] != metadata["source_pdf_sha256"]:
        items.append(_item(schema.ANOM_LEDGER_UNVERIFIED, schema.SEVERITY_ERROR,
                           "review_ledger 绑定的 PDF SHA-256 与 elements.json 不一致",
                           suggested_action="用同一原始 PDF 重新生成台账"))
    return items


# ---------------------------------------------------------------------------
# 2) 目录 vs 正文
# ---------------------------------------------------------------------------
def check_toc(elements: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    metadata = elements.get("metadata") or {}
    doc_type = metadata.get("doc_type")
    toc_entries = ((elements.get("toc") or {}).get("entries") or [])
    compared = [entry for entry in toc_entries
                if entry.get("level") in ("chapter", "section", "appendix")]
    if not compared:
        if doc_type == schema.DOC_ENGINEERING:
            items.append(_item(schema.ANOM_TOC_MISSING, schema.SEVERITY_WARN,
                               "目录条目为空，无法完成目录与正文对账",
                               suggested_action="检查目次页文本层/OCR 后重跑"))
        return items

    body: dict[tuple[str, str], dict[str, Any]] = {}
    for chapter in elements.get("chapters") or []:
        if chapter.get("part") in (schema.PART_BODY, schema.PART_APPENDIX):
            body[(chapter.get("level"), str(chapter.get("id")))] = chapter
    for appendix in elements.get("appendices") or []:
        if appendix.get("part") in (schema.PART_BODY, schema.PART_APPENDIX):
            body[("appendix", str(appendix.get("id")))] = appendix

    # 目录解析完整性：OCR 差的件不能因为只解析出一两条目录就“静默通过”
    if doc_type == schema.DOC_ENGINEERING:
        chapter_toc = [entry for entry in toc_entries
                       if entry.get("level") in ("chapter", "appendix")]
        body_chapters = [chapter for chapter in elements.get("chapters") or []
                         if chapter.get("level") == "chapter"
                         and chapter.get("part") == schema.PART_BODY]
        if len(chapter_toc) < 2:
            items.append(_item(
                schema.ANOM_TOC_MISSING, schema.SEVERITY_WARN,
                f"章级（含附录）目录条目仅 {len(chapter_toc)} 条（<2），"
                f"目录解析不完整，无法可靠完成目录与正文对账",
                suggested_action="检查目次页文本层/OCR，必要时人工补录目录"))
        toc_keys = {(entry.get("level"), str(entry.get("id")))
                    for entry in compared}
        missing = [chapter.get("id") for chapter in body_chapters
                   if ("chapter", str(chapter.get("id"))) not in toc_keys]
        if missing and len(missing) >= max(2, len(body_chapters) // 2):
            items.append(_item(
                schema.ANOM_TOC_MISMATCH, schema.SEVERITY_WARN,
                f"正文 {len(body_chapters)} 个章级标题中有 {len(missing)} 个未出现在目录："
                f"{missing[:8]}",
                suggested_action="确认目录是否漏项或正文章号是否 OCR 误读"))

    for entry in compared:
        key = (entry.get("level"), str(entry.get("id")))
        actual = body.get(key)
        if actual is None:
            items.append(_item(
                schema.ANOM_TOC_MISMATCH, schema.SEVERITY_ERROR,
                f"目录有「{entry.get('level')} {entry.get('id')} "
                f"{entry.get('title', '')}」，正文未解析到对应条目",
                page=entry.get("physical_page"),
                suggested_action="核对正文标题是否被 OCR/排版拆分，必要时人工补录"))
            continue
        toc_title = re.sub(r"\s+", "", entry.get("title") or "")
        body_title = re.sub(r"\s+", "", actual.get("title") or "")
        if toc_title and body_title and toc_title != body_title:
            items.append(_item(
                schema.ANOM_TOC_TITLE_MISMATCH, schema.SEVERITY_WARN,
                f"{entry.get('level')} {entry.get('id')} 标题不一致："
                f"目录「{entry.get('title')}」/ 正文「{actual.get('title')}」",
                page=entry.get("physical_page"),
                suggested_action="人工核对标题用字"))
    toc_keys = {(entry.get("level"), str(entry.get("id"))) for entry in compared}
    for key, actual in body.items():
        if key not in toc_keys:
            items.append(_item(
                schema.ANOM_TOC_MISMATCH, schema.SEVERITY_INFO,
                f"正文有 {key[0]} {key[1]}「{actual.get('title', '')}」，目录未列",
                page=actual.get("body_page"),
                suggested_action="确认目录是否缺项"))
    return items


# ---------------------------------------------------------------------------
# 3) 条号单调 / 跳号
# ---------------------------------------------------------------------------
def _clause_sequence(clause_no: str) -> tuple[str, int] | None:
    no = (clause_no or "").strip()
    m = re.fullmatch(r"(\d{1,2}(?:\.\d{1,2}){1,2})\.(\d{1,2})", no)
    if m:
        return m.group(1), int(m.group(2))
    m = re.fullmatch(r"([A-Z](?:\.\d{1,2}){1,2})\.(\d{1,2})", no)
    if m:
        return m.group(1), int(m.group(2))
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})", no)
    if m:
        return f"第{m.group(1)}节", int(m.group(2))
    m = re.fullmatch(r"第([一二三四五六七八九十百零〇]+)条", no)
    if m:
        return "第X条", schema.cn2int(m.group(1))
    m = re.fullmatch(r"第(\d{1,3})条", no)
    if m:
        return "第X条", int(m.group(1))
    return None


def check_monotonic(elements: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    clauses = elements.get("clauses") or []
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for index, clause in enumerate(clauses):
        no = clause.get("clause_no") or ""
        part = clause.get("part") or ""
        if clause.get("synthetic_id") or not no:
            continue
        key = (part, no)
        if key in seen:
            items.append(_item(schema.ANOM_CLAUSE_DUPLICATE, schema.SEVERITY_ERROR,
                               f"同 part 重号：{part}/{no}",
                               part=part, clause_no=no,
                               page=clause.get("page_from"),
                               suggested_action="确认是否目录/正文误重，合并或改号"))
            continue
        seen[key] = clause
        seq = _clause_sequence(no)
        if seq is None:
            continue
        prefix, number = seq
        groups.setdefault((part, prefix), []).append(
            {**clause, "_number": number, "_order": index})
    for (part, prefix), group in groups.items():
        if len(group) < 2:
            continue
        ordered = sorted(group, key=lambda c: c["_order"])
        for prev, cur in zip(ordered, ordered[1:]):
            if cur["_number"] <= prev["_number"]:
                items.append(_item(
                    schema.ANOM_CLAUSE_ORDER, schema.SEVERITY_WARN,
                    f"{prev['clause_no']} → {cur['clause_no']} 条号未递增",
                    part=part, clause_no=cur["clause_no"],
                    page=cur.get("page_from"),
                    suggested_action="核对是否跨页/OCR 导致条号错位"))
            elif cur["_number"] > prev["_number"] + 1:
                items.append(_item(
                    schema.ANOM_CLAUSE_GAP, schema.SEVERITY_WARN,
                    f"{prev['clause_no']} → {cur['clause_no']} 跳号"
                    f"（缺 {cur['_number'] - prev['_number'] - 1} 条）",
                    part=part, clause_no=cur["clause_no"],
                    page=cur.get("page_from"),
                    suggested_action="确认缺号条文是否被吞并或本就不存在"))
    return items


# ---------------------------------------------------------------------------
# 4) 吞条扫描
# ---------------------------------------------------------------------------
def _norm_swallow(text: str) -> str:
    normalized = re.sub(r"\s*[.．]\s*", ".", text)
    for letter, digit in (("o", "0"), ("O", "0"), ("l", "1"), ("I", "1")):
        normalized = normalized.replace(letter, digit)
    return normalized


def _same_clause(normalized: str, own: str) -> bool:
    """污染号是否就是本条自己的条号（含 05 与 15 这类首位 OCR 丢字）。"""
    own_norm = _norm_swallow(own)
    if normalized == own_norm:
        return True
    a, b = normalized.split("."), own_norm.split(".")
    if len(a) != len(b) or a[1:] != b[1:]:
        return False
    left = a[0].lstrip("0") or "0"
    right = b[0].lstrip("0") or "0"
    return left == right or left.endswith(right) or right.endswith(left)


def _is_reference_occurrence(line: str, match: re.Match[str]) -> bool:
    """第X条/表X/图X/式(X) 以及公式编号，都是引用而非被吞的独立条文。"""
    before = line[:match.start()].rstrip()
    after = line[match.end():].lstrip()
    if before.endswith("第"):
        return True
    if after.startswith("条"):
        return True
    if re.match(r"^[-–—]\s*\d", after):
        return True
    return before.endswith(("表", "图", "式", "见", "按", "符合", "执行", "采用", "参", "照"))


def check_swallowed(elements: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for clause in elements.get("clauses") or []:
        text = clause.get("clean_text") or ""
        if not text:
            continue
        own = clause.get("clause_no") or ""
        part = clause.get("part") or ""
        lines = [line for line in text.splitlines() if line.strip()]
        for line_no, line in enumerate(lines):
            for match in POLLUTED_SWALLOW.finditer(line):
                normalized = _norm_swallow(match.group(0))
                if _same_clause(normalized, own):
                    if line_no == 0:
                        items.append(_item(
                            schema.ANOM_CLAUSE_NORMALIZED, schema.SEVERITY_WARN,
                            f"{own} 条号原文存在污染写法「{match.group(0)}」，已正确切分",
                            part=part, clause_no=own, page=clause.get("page_from"),
                            suggested_action="对照原页确认条号，保留原文并登记差异"))
                    continue
                if _is_reference_occurrence(line, match):
                    continue
                rest = line[match.end():]
                if not re.search(r"[一-鿿]{2,}", rest):
                    # 目录式编号、公式标签或孤立编号列表，不是被吞的条文
                    continue
                items.append(_item(
                    schema.ANOM_SWALLOWED_CLAUSE, schema.SEVERITY_ERROR,
                    f"{own} 正文内出现污染条号「{match.group(0)}」，疑似吞条",
                    part=part, clause_no=own, page=clause.get("page_from"),
                    suggested_action="按该条号拆分条文，原文保留，人工核对原页"))
            if line_no == 0 and POLLUTED_SWALLOW.search(line):
                continue
            m = BARE_CLAUSE_LINE.match(line)
            if m:
                normalized = re.sub(r"\s*[.．]\s*", ".", m.group(1))
                if normalized != own:
                    items.append(_item(
                        schema.ANOM_SWALLOWED_CLAUSE, schema.SEVERITY_WARN,
                        f"{own} 正文行首出现独立条号「{normalized}」，疑似吞条",
                        part=part, clause_no=own, page=clause.get("page_from"),
                        suggested_action="确认该行是否应为独立条文；若是交叉引用请在台账标注"))
            p = POLICY_CLAUSE_LINE.match(line)
            if p and own and not own.startswith("第"):
                items.append(_item(
                    schema.ANOM_SWALLOWED_CLAUSE, schema.SEVERITY_WARN,
                    f"{own} 正文行首出现「{p.group(1)}」，疑似吞条",
                    part=part, clause_no=own, page=clause.get("page_from"),
                    suggested_action="确认是否应拆分为独立条文"))
    return items


# ---------------------------------------------------------------------------
# 5) 表格完整性
# ---------------------------------------------------------------------------
def check_tables(elements: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    tables = elements.get("tables") or []
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for table in tables:
        table_no = table.get("table_no") or ""
        part = table.get("part") or ""
        if table_no:
            key = (part, table_no)
            if key in seen:
                items.append(_item(schema.ANOM_TABLE_DUPLICATE, schema.SEVERITY_ERROR,
                                   f"表号重复：{part}/{table_no}",
                                   part=part, page=table.get("page_from"),
                                   suggested_action="确认是跨页续表未合并还是重复提取"))
            else:
                seen[key] = table
        if not table_no:
            items.append(_item(schema.ANOM_TABLE_CAPTION_MISSING, schema.SEVERITY_WARN,
                               f"第 {table.get('page_from')} 页表格缺少表号",
                               part=part, page=table.get("page_from"),
                               suggested_action="补录表号或确认是否续表"))
        if not (table.get("title") or "").strip():
            items.append(_item(schema.ANOM_TABLE_INCOMPLETE, schema.SEVERITY_WARN,
                               f"表 {table_no or '?'} 缺少表题",
                               part=part, page=table.get("page_from")))
        if table.get("caption_found") is False:
            items.append(_item(schema.ANOM_TABLE_CAPTION_MISSING, schema.SEVERITY_WARN,
                               f"表 {table_no or '?'} 表题与表格对象未配对",
                               part=part, page=table.get("page_from")))
        headers = table.get("headers") or []
        rows = table.get("rows_json") or []
        width = max([len(row) for row in headers + rows] or [0])
        declared = table.get("column_count")
        if isinstance(declared, int) and declared != width:
            items.append(_item(schema.ANOM_TABLE_INCOMPLETE, schema.SEVERITY_WARN,
                               f"表 {table_no or '?'} 列数声明 {declared} 与实际 {width} 不一致",
                               part=part, page=table.get("page_from")))
        if headers and rows:
            header_width = max(len(row) for row in headers)
            for index, row in enumerate(rows, 1):
                if len(row) != header_width:
                    items.append(_item(
                        schema.ANOM_TABLE_INCOMPLETE, schema.SEVERITY_WARN,
                        f"表 {table_no or '?'} 第 {index} 行列数 {len(row)} "
                        f"≠ 表头列数 {header_width}",
                        part=part, page=table.get("page_from"),
                        suggested_action="核对合并单元格/列对齐，必要时人工补录"))
                    break
        if not headers and rows:
            items.append(_item(schema.ANOM_TABLE_INCOMPLETE, schema.SEVERITY_WARN,
                               f"表 {table_no or '?'} 缺表头",
                               part=part, page=table.get("page_from")))
        if not rows:
            items.append(_item(schema.ANOM_TABLE_INCOMPLETE, schema.SEVERITY_WARN,
                               f"表 {table_no or '?'} 无数据行",
                               part=part, page=table.get("page_from")))
        if table.get("has_note_marker") and not table.get("footnotes"):
            items.append(_item(schema.ANOM_TABLE_INCOMPLETE, schema.SEVERITY_WARN,
                               f"表 {table_no or '?'} 原页有「注」但表注未落库",
                               part=part, page=table.get("page_from"),
                               suggested_action="补录表注（注：1...）"))
        if table.get("continued_from") and not rows:
            items.append(_item(schema.ANOM_TABLE_INCOMPLETE, schema.SEVERITY_ERROR,
                               f"表 {table_no or '?'} 标记为续表但无数据行",
                               part=part, page=table.get("page_from")))
    return items


# ---------------------------------------------------------------------------
# 6) 正文 / 条文说明分界
# ---------------------------------------------------------------------------
def check_part_boundary(elements: dict[str, Any],
                        ledger: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    metadata = elements.get("metadata") or {}
    clauses = elements.get("clauses") or []
    boundaries = metadata.get("part_boundaries") or {}
    body_start = boundaries.get("body_start_page")
    explanation_start = boundaries.get("explanation_start_page")
    body_clauses = [c for c in clauses if c.get("part") == schema.PART_BODY]
    explanation_clauses = [c for c in clauses if c.get("part") == schema.PART_EXPLANATION]

    for clause in clauses:
        if clause.get("part") not in schema.PARTS:
            items.append(_item(schema.ANOM_PART_BOUNDARY, schema.SEVERITY_ERROR,
                               f"{clause.get('clause_no')} part 非法：{clause.get('part')!r}",
                               clause_no=clause.get("clause_no"),
                               page=clause.get("page_from")))

    if explanation_clauses:
        if not explanation_start:
            items.append(_item(schema.ANOM_PART_BOUNDARY, schema.SEVERITY_ERROR,
                               "存在条文说明条文，但未记录条文说明起始物理页",
                               suggested_action="定位「条文说明」标题页并重跑"))
        else:
            if body_start and explanation_start <= body_start:
                items.append(_item(schema.ANOM_PART_BOUNDARY, schema.SEVERITY_ERROR,
                                   f"条文说明起始页 {explanation_start} 不晚于正文起始页 {body_start}"))
            for clause in body_clauses:
                if clause.get("page_from") and clause["page_from"] >= explanation_start:
                    items.append(_item(
                        schema.ANOM_PART_MIXIN, schema.SEVERITY_ERROR,
                        f"正文条文 {clause.get('clause_no')} 位于条文说明起始页 "
                        f"{explanation_start} 之后（page_from={clause['page_from']}）",
                        part=schema.PART_BODY, clause_no=clause.get("clause_no"),
                        page=clause.get("page_from"),
                        suggested_action="修正 part 归属或分界页"))
            for clause in explanation_clauses:
                if clause.get("page_to") and clause["page_to"] < explanation_start:
                    items.append(_item(
                        schema.ANOM_PART_MIXIN, schema.SEVERITY_ERROR,
                        f"条文说明条文 {clause.get('clause_no')} 落在分界页之前"
                        f"（page_to={clause['page_to']} < {explanation_start}）",
                        part=schema.PART_EXPLANATION, clause_no=clause.get("clause_no"),
                        page=clause.get("page_to")))
    elif explanation_start:
        items.append(_item(schema.ANOM_PART_BOUNDARY, schema.SEVERITY_WARN,
                           f"记录条文说明起始页 {explanation_start}，但未抽出条文说明条文",
                           suggested_action="确认该页是否仅为标题页或解析失败"))

    # 同文跨库：正文与条文说明文本哈希完全相同，疑似串库
    body_hashes = {c.get("text_sha256"): c for c in body_clauses if c.get("text_sha256")}
    for clause in explanation_clauses:
        digest = clause.get("text_sha256")
        if digest and digest in body_hashes:
            items.append(_item(
                schema.ANOM_PART_MIXIN, schema.SEVERITY_WARN,
                f"{clause.get('clause_no')} 的正文/条文说明文本完全相同，疑似串库",
                part=schema.PART_EXPLANATION, clause_no=clause.get("clause_no"),
                page=clause.get("page_from"),
                suggested_action="核对分界页归属"))

    # 台账条文必须与 elements 的条文一一对应且哈希一致
    element_hashes = {(c.get("clause_no"), c.get("part")): c.get("text_sha256")
                      for c in clauses}
    ledger_keys = set()
    for entry in ledger.get("clauses") or []:
        key = (entry.get("clause_no"), entry.get("part"))
        ledger_keys.add(key)
        expected = element_hashes.get(key)
        if expected is None:
            items.append(_item(
                schema.ANOM_LEDGER_UNVERIFIED, schema.SEVERITY_WARN,
                f"review_ledger 条文 {key[0]}/{key[1]} 在 elements.json 中不存在",
                part=key[1], clause_no=key[0],
                suggested_action="重新生成台账"))
        elif entry.get("text_sha256") != expected:
            items.append(_item(
                schema.ANOM_LEDGER_UNVERIFIED, schema.SEVERITY_ERROR,
                f"review_ledger 条文 {key[0]}/{key[1]} 文本哈希与 elements.json 不一致",
                part=key[1], clause_no=key[0],
                suggested_action="条文改动后必须重新生成台账，不得沿用旧哈希"))
    for key in element_hashes:
        if key not in ledger_keys:
            items.append(_item(
                schema.ANOM_LEDGER_UNVERIFIED, schema.SEVERITY_WARN,
                f"条文 {key[0]}/{key[1]} 未纳入 review_ledger",
                part=key[1], clause_no=key[0],
                suggested_action="补登记页级/条级核验状态"))

    # 台账不得自动置 verified=true
    for entry in ledger.get("clauses") or []:
        if entry.get("verified") is True:
            if not entry.get("reviewed_by") or not entry.get("reviewed_on"):
                items.append(_item(
                    schema.ANOM_LEDGER_UNVERIFIED, schema.SEVERITY_ERROR,
                    f"review_ledger 条文 {entry.get('clause_no')} 被置 verified=true "
                    f"但无 reviewed_by/reviewed_on",
                    part=entry.get("part"), clause_no=entry.get("clause_no"),
                    suggested_action="程序只能写 pending/ai_diff_note，不能代填人工签认"))
    for page in ledger.get("pages") or []:
        if page.get("verified") is True and not page.get("reviewed_by"):
            items.append(_item(
                schema.ANOM_LEDGER_UNVERIFIED, schema.SEVERITY_ERROR,
                f"review_ledger 第 {page.get('page')} 页被置 verified=true 但无签认人",
                page=page.get("page")))
    stored = ledger.get("ledger_sha256")
    if stored:
        payload = {key: value for key, value in ledger.items() if key != "ledger_sha256"}
        import hashlib
        actual = hashlib.sha256(
            schema.canonical_json(payload).encode("utf-8")).hexdigest()
        if actual != stored:
            items.append(_item(schema.ANOM_LEDGER_UNVERIFIED, schema.SEVERITY_ERROR,
                               "review_ledger.ledger_sha256 校验失败（内容被改动）",
                               suggested_action="重新生成台账，勿手改后保留旧哈希"))
    return items


# ---------------------------------------------------------------------------
# 7) 文本层 OCR 污染
# ---------------------------------------------------------------------------
def _dirty_hits(text: str | None) -> list[str]:
    text = text or ""
    hits: list[str] = []
    for match in DIRTY_TEXT_LAYER.finditer(text):
        token = match.group(0).strip()
        if token == "~":
            prefix = text[max(0, match.start() - 6):match.start()]
            if _LEGAL_RANGE_PREFIX.search(prefix):
                continue
        hits.append(token)
    return hits


def _dirty_item(detail: str, *, part: str = "", clause_no: str = "",
                page: int | None = None) -> dict[str, Any]:
    item = _item(schema.ANOM_DIRTY_TEXT_LAYER, schema.SEVERITY_WARN, detail,
                 part=part, clause_no=clause_no, page=page,
                 suggested_action="对照原页图像核验；该条/该表已标记 needs_review")
    item["needs_review"] = True
    return item


def check_dirty_text_layer(elements: dict[str, Any]) -> list[dict[str, Any]]:
    """扫描文本层自带的 OCR 污染（如 GB 55021 附表里的 士2/多17/诊2.5）。"""
    items: list[dict[str, Any]] = []
    for clause in elements.get("clauses") or []:
        hits = _dirty_hits(clause.get("clean_text"))
        if not hits:
            continue
        shown = "、".join(hits[:5])
        suffix = f" 等 {len(hits)} 处" if len(hits) > 5 else ""
        items.append(_dirty_item(
            f"{clause.get('clause_no')} 文本层存在 OCR 污染字符：{shown}{suffix}",
            part=clause.get("part") or "", clause_no=clause.get("clause_no") or "",
            page=clause.get("page_from")))
    for table in elements.get("tables") or []:
        cells = [cell for row in (table.get("headers") or [])
                 + (table.get("rows_json") or []) for cell in row]
        cells += list(table.get("footnotes") or [])
        cells.append(table.get("title") or "")
        hits = [hit for cell in cells for hit in _dirty_hits(cell)]
        if not hits:
            continue
        shown = "、".join(hits[:5])
        suffix = f" 等 {len(hits)} 处" if len(hits) > 5 else ""
        table_no = table.get("table_no") or f"第{table.get('page_from')}页表"
        items.append(_dirty_item(
            f"表 {table_no} 文本层存在 OCR 污染字符：{shown}{suffix}",
            part=table.get("part") or "", page=table.get("page_from")))
    return items


# ---------------------------------------------------------------------------
# 汇总
# ---------------------------------------------------------------------------
def check_edition(directory: Path) -> dict[str, Any]:
    directory = Path(directory)
    problems: list[dict[str, Any]] = []
    payload: dict[str, Any] = {}
    for filename in schema.OUTPUT_FILES:
        path = directory / filename
        if not path.exists():
            problems.append(_item(schema.ANOM_STRUCTURE, schema.SEVERITY_ERROR,
                                  f"缺少输出文件 {filename}",
                                  suggested_action="重新运行 extract 生成四件套"))
            payload[filename] = None
            continue
        try:
            payload[filename] = _load(path)
        except (OSError, json.JSONDecodeError) as exc:
            problems.append(_item(schema.ANOM_STRUCTURE, schema.SEVERITY_ERROR,
                                  f"{filename} 无法解析：{exc}"))
            payload[filename] = None

    elements = payload.get(schema.ELEMENTS_FILE) or {}
    coverage = payload.get(schema.PAGE_COVERAGE_FILE) or {}
    ledger = payload.get(schema.REVIEW_LEDGER_FILE) or {}
    queue = payload.get(schema.ANOMALY_QUEUE_FILE) or {}
    if not elements or not coverage:
        checks = {n: {"id": n, "name": CHECK_NAMES[n], "status": "fail",
                      "items": []} for n in CHECK_NAMES}
        return {"directory": directory, "elements": elements, "checks": checks,
                "items": problems, "queue": queue}

    results = {
        1: check_page_coverage(elements, coverage, ledger),
        2: check_toc(elements),
        3: check_monotonic(elements),
        4: check_swallowed(elements),
        5: check_tables(elements),
        6: check_part_boundary(elements, ledger),
        7: check_dirty_text_layer(elements),
    }
    doc_type = (elements.get("metadata") or {}).get("doc_type")
    if doc_type in (schema.DOC_ENGINEERING, schema.DOC_POLICY,
                    schema.DOC_UNNUMBERED) and not (elements.get("clauses") or []):
        results[2].append(_item(
            schema.ANOM_STRUCTURE, schema.SEVERITY_ERROR,
            "零条文：结构拆分未产出任何条文/块",
            suggested_action="检查 doc_type 路由与正文起始页，必要时人工补录"))
    checks = {}
    all_items: list[dict[str, Any]] = list(problems)
    for number, items in results.items():
        checks[number] = {
            "id": number,
            "name": CHECK_NAMES[number],
            "status": _status(items),
            "items": items,
        }
        all_items.extend(items)
    return {"directory": directory, "elements": elements, "checks": checks,
            "items": all_items, "queue": queue}


def merge_queue(directory: Path, result: dict[str, Any]) -> dict[str, Any]:
    existing = result.get("queue") or {}
    kept = [item for item in existing.get("items") or []
            if item.get("source") != schema.SOURCE_CHECK]
    merged = schema.sort_anomalies(schema.dedupe_anomalies(kept + result["items"]))
    queue = {
        "edition_id": (result.get("elements", {}).get("metadata") or {}).get("edition_id")
        or existing.get("edition_id"),
        "extractor_version": schema.EXTRACTOR_VERSION,
        "items": merged,
    }
    schema.write_json(directory / schema.ANOMALY_QUEUE_FILE, queue)
    return queue


def render_report(directory: Path, result: dict[str, Any],
                  queue: dict[str, Any]) -> str:
    metadata = (result.get("elements") or {}).get("metadata") or {}
    slug = directory.name
    errors = sum(1 for item in queue.get("items", [])
                 if item.get("severity") == schema.SEVERITY_ERROR)
    warnings = sum(1 for item in queue.get("items", [])
                   if item.get("severity") == schema.SEVERITY_WARN)
    lines = [
        f"# {slug} v2 机检报告",
        "",
        f"- edition_id：{metadata.get('edition_id', '')}",
        f"- doc_type：{metadata.get('doc_type', '')}",
        f"- 物理页：{metadata.get('page_count', '')}",
        f"- 条文：{len((result.get('elements') or {}).get('clauses') or [])}",
        f"- 表格：{len((result.get('elements') or {}).get('tables') or [])}",
        f"- error：{errors}；warn：{warnings}",
        "",
        "## 自动机检",
        "",
        "| # | 检查项 | 状态 | error | warn |",
        "|---|---|---|---|---|",
    ]
    for number in sorted(result["checks"]):
        check = result["checks"][number]
        err = sum(1 for item in check["items"] if item["severity"] == schema.SEVERITY_ERROR)
        warn = sum(1 for item in check["items"] if item["severity"] == schema.SEVERITY_WARN)
        lines.append(f"| {number} | {check['name']} | {check['status']} | {err} | {warn} |")
    lines.append("")
    if queue.get("items"):
        lines += ["## 异常队列", "",
                  "| 严重度 | 类型 | part | 条号 | 页 | 说明 |",
                  "|---|---|---|---|---|---|"]
        for item in queue["items"]:
            detail = (item.get("detail") or "").replace("|", "／")
            lines.append(
                f"| {item.get('severity')} | {item.get('type')} | "
                f"{item.get('part') or ''} | {item.get('clause_no') or ''} | "
                f"{item.get('page') if item.get('page') is not None else ''} | {detail} |")
        lines.append("")
    else:
        statuses = {check.get("status") for check in (result.get("checks") or {}).values()}
        if statuses - {"pass"}:
            lines += ["异常队列为空；请以上表机检状态为准。", ""]
        else:
            lines += ["全部机检项通过。", ""]
    return "\n".join(lines)


def check_and_write(directory: Path, report_root: Path | None = None) -> dict[str, Any]:
    directory = Path(directory).resolve()
    result = check_edition(directory)
    if result.get("elements") and result.get("checks"):
        queue = merge_queue(directory, result)
    else:
        queue = result.get("queue") or {}
        if not queue.get("items") and result.get("items"):
            queue = {"items": result["items"]}
    root = Path(report_root).resolve() if report_root else directory.parent
    report_dir = root / schema.CHECK_REPORT_DIR
    report_dir.mkdir(parents=True, exist_ok=True)
    report = render_report(directory, result, queue)
    (report_dir / f"{directory.name}.md").write_text(report + "\n", encoding="utf-8")
    errors = sum(1 for item in result.get("items", [])
                 if item.get("severity") == schema.SEVERITY_ERROR)
    return {**result, "queue_written": queue, "report": report,
            "report_path": report_dir / f"{directory.name}.md",
            "errors": errors}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="v2 六项自动机检（阶段 E）")
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--dir", help="单个 edition 目录")
    group.add_argument("--root", help="elements_v2 根目录，批量检查其下 edition")
    args = ap.parse_args(argv)

    directories: list[Path] = []
    report_root = None
    if args.dir:
        directories = [Path(args.dir)]
        report_root = Path(args.dir).resolve().parent
    else:
        root = Path(args.root).resolve()
        report_root = root
        directories = sorted(
            p for p in root.iterdir()
            if p.is_dir() and not p.name.startswith("_")
            and (p / schema.ELEMENTS_FILE).exists())

    if not directories:
        print("no edition directories found", file=sys.stderr)
        return 2
    total_errors = 0
    for directory in directories:
        result = check_and_write(directory, report_root)
        total_errors += result["errors"]
        statuses = " ".join(f"{n}:{result['checks'][n]['status']}"
                            for n in sorted(result.get("checks", {})))
        print(f"{directory.name}  errors={result['errors']}  {statuses}")
        print(f"  report: {result['report_path']}")
    return 1 if total_errors else 0


if __name__ == "__main__":
    sys.exit(main())

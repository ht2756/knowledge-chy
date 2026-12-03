#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""共同约定：版本号、版次 slug、输出文件名、枚举与异常项结构。

本模块只放纯常量与无副作用的小函数，不依赖 PDF / 数据库 / 网络。
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

EXTRACTOR_VERSION = "v2.0.0"

# 输出目录铁律：v2 只写 elements_v2，禁止触碰 v1 的 elements/。
DEFAULT_OUT_ROOT = "data/standards_work/elements_v2"
V1_ELEMENTS_DIR = "data/standards_work/elements"

ELEMENTS_FILE = "elements.json"
PAGE_COVERAGE_FILE = "page_coverage.json"
ANOMALY_QUEUE_FILE = "anomaly_queue.json"
REVIEW_LEDGER_FILE = "review_ledger.json"
OUTPUT_FILES = (ELEMENTS_FILE, PAGE_COVERAGE_FILE, ANOMALY_QUEUE_FILE, REVIEW_LEDGER_FILE)
CHECK_REPORT_DIR = "_check"

# doc_type 路由
DOC_ENGINEERING = "engineering_standard"
DOC_POLICY = "policy_notice"
DOC_UNNUMBERED = "unnumbered_guideline"
DOC_PARTIAL = "partial_revision"
DOC_TYPES = (DOC_ENGINEERING, DOC_POLICY, DOC_UNNUMBERED, DOC_PARTIAL)

# part 分库；正文与条文说明同号并存
PART_BODY = "正文"
PART_EXPLANATION = "条文说明"
PART_APPENDIX = "附录"
PART_REVISION = "局部修订"
PARTS = (PART_BODY, PART_EXPLANATION, PART_APPENDIX, PART_REVISION)

# 页角色
ROLE_COVER = "cover"
ROLE_PREFACE = "preface"
ROLE_TOC = "toc"
ROLE_BODY = "body"
ROLE_APPENDIX = "appendix"
ROLE_EXPLANATION = "explanation"
ROLE_BLANK = "blank"
PAGE_ROLES = (ROLE_COVER, ROLE_PREFACE, ROLE_TOC, ROLE_BODY,
              ROLE_APPENDIX, ROLE_EXPLANATION, ROLE_BLANK)

# 页级提取方式与可读性
EXTRACTION_TEXT_LAYER = "text_layer"
EXTRACTION_OCR = "ocr"
EXTRACTION_HYBRID = "hybrid"
EXTRACTIONS = (EXTRACTION_TEXT_LAYER, EXTRACTION_OCR, EXTRACTION_HYBRID)

READABLE = "readable"
OCR_SUSPECT = "ocr_suspect"
UNREADABLE = "unreadable"
READABILITY = (READABLE, OCR_SUSPECT, UNREADABLE)

# 异常严重度
SEVERITY_INFO = "info"
SEVERITY_WARN = "warn"
SEVERITY_ERROR = "error"
SEVERITIES = (SEVERITY_INFO, SEVERITY_WARN, SEVERITY_ERROR)

# anomaly type
ANOM_PAGE_COVERAGE = "page_coverage_gap"
ANOM_PAGE_UNREADABLE = "page_unreadable"
ANOM_OCR_SUSPECT = "ocr_suspect"
ANOM_DOUBLE_SPREAD = "double_spread"
ANOM_NORMALIZATION = "normalization_note"
ANOM_CLAUSE_NORMALIZED = "clause_number_normalized"
ANOM_DOC_TYPE = "doc_type_low_confidence"
ANOM_STRUCTURE = "structure_error"
ANOM_CLAUSE_DUPLICATE = "clause_duplicate"
ANOM_CLAUSE_GAP = "clause_number_gap"
ANOM_CLAUSE_ORDER = "clause_number_out_of_order"
ANOM_CLAUSE_REPEAT_MERGED = "clause_repeat_merged"
ANOM_SWALLOWED_CLAUSE = "swallowed_clause"
ANOM_TOC_MISSING = "toc_missing"
ANOM_TOC_MISMATCH = "toc_body_mismatch"
ANOM_TOC_TITLE_MISMATCH = "toc_title_mismatch"
ANOM_TABLE_INCOMPLETE = "table_incomplete"
ANOM_TABLE_CAPTION_MISSING = "table_caption_missing"
ANOM_TABLE_DUPLICATE = "table_duplicate"
ANOM_DIRTY_TEXT_LAYER = "dirty_text_layer"
ANOM_TEXT_LAYER_UNREADABLE = "text_layer_unreadable_numbering"
ANOM_PART_BOUNDARY = "part_boundary"
ANOM_PART_MIXIN = "part_mixin"
ANOM_LEDGER_UNVERIFIED = "review_ledger_invalid"
ANOM_PARTIAL_REVISION = "partial_revision_unresolved"

SOURCE_EXTRACT = "extract"
SOURCE_CHECK = "check"

_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_NUM_RE = re.compile(r"^\d{1,2}(?:\.\d{1,2}){1,3}$")


def edition_slug(edition_id: str) -> str:
    """把版次号转换为固定目录名。

    规则：空白、``/``、``〔``、``〕`` 各替换为 ``_``，连续 ``_`` 合并，
    只保留中文、字母、数字、``.``、``-``、``_``。
    """
    text = str(edition_id or "").strip()
    for ch in (" ", "\t", "\n", "\r", "　", "/", "〔", "〕"):
        text = text.replace(ch, "_")
    text = re.sub(r"_+", "_", text)
    text = re.sub(r"[^\w.\-]", "", text, flags=re.UNICODE)
    text = text.strip("_")
    return text or "unknown_edition"


def cn2int(text: str) -> int:
    """中文数字（一~九百九十九）转整数。"""
    total, cur = 0, 0
    for ch in text:
        if ch in _CN_DIGITS:
            cur = _CN_DIGITS[ch]
        elif ch == "十":
            total += (cur or 1) * 10
            cur = 0
        elif ch == "百":
            total += (cur or 1) * 100
            cur = 0
    return total + cur


def is_numeric_clause_no(value: str) -> bool:
    return bool(_NUM_RE.match(str(value or "").strip()))


def text_sha256(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass
class Anomaly:
    """自动拦截队列的最小项。字段名与计划阶段 D/E 对齐。"""

    type: str
    severity: str
    detail: str
    part: str = ""
    clause_no: str = ""
    page: int | None = None
    suggested_action: str = ""
    source: str = SOURCE_EXTRACT

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        if data["page"] is None:
            data["page"] = None
        return data


def anomaly(type_: str, severity: str, detail: str, *, part: str = "",
            clause_no: str = "", page: int | None = None,
            suggested_action: str = "", source: str = SOURCE_EXTRACT) -> dict[str, Any]:
    return Anomaly(type=type_, severity=severity, detail=detail, part=part,
                   clause_no=clause_no, page=page,
                   suggested_action=suggested_action, source=source).to_dict()


def sort_anomalies(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    order = {SEVERITY_ERROR: 0, SEVERITY_WARN: 1, SEVERITY_INFO: 2}

    def key(item: dict[str, Any]):
        return (order.get(item.get("severity"), 9),
                item.get("type") or "",
                item.get("page") if isinstance(item.get("page"), int) else 10 ** 9,
                item.get("clause_no") or "",
                item.get("detail") or "")

    return sorted(items, key=key)


_SINGULAR_TYPES = {ANOM_TOC_MISSING, ANOM_DOC_TYPE, ANOM_PARTIAL_REVISION}


def dedupe_anomalies(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """去掉完全重复项；目录缺失/路由低置信等全局项只保留一条。"""
    seen: set[tuple[Any, ...]] = set()
    out: list[dict[str, Any]] = []
    for item in items:
        if item.get("type") in _SINGULAR_TYPES:
            key: tuple[Any, ...] = ("singular", item.get("type"))
        else:
            key = (item.get("type"), item.get("part"), item.get("clause_no"),
                   item.get("page"), item.get("detail"))
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def write_json(path: Path, payload: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")


def read_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def canonical_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def guard_out_dir(out_dir: Path, *, project_root: Path | None = None) -> Path:
    """拒绝把 v2 产物写进 v1 的 elements/ 目录或其子目录。"""
    project_root = Path(project_root or Path(__file__).resolve().parents[3])
    target = Path(out_dir).resolve()
    forbidden = (project_root / V1_ELEMENTS_DIR).resolve()
    if target == forbidden or forbidden in target.parents:
        raise ValueError(f"refusing to write into v1 elements dir: {target}")
    return target

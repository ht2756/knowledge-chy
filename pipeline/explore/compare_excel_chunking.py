"""Read-only comparison of current vs. proposed Excel chunking strategies.

This script never writes to the database and never mutates ``core.tracks`` or
``core.extract``. It streams a historical inspection workbook with
``openpyxl(read_only=True, data_only=True)`` and produces:

* ``comparison_report.md`` -- human-readable comparison tables and conclusions.
* ``metrics.json`` -- machine-readable counters for the same dimensions.
* ``audit_samples.json`` -- random samples for manual spot checks.

Usage::

    python -m pipeline.explore.compare_excel_chunking \
        --input data/data_small.xlsx --output-dir data/reports/chunking_compare

The five compared dimensions are:

A. Source data quality and pre-ingest cleaning gates.
B. Business track assignment / grade mapping coverage (strict axis isolation).
C. ``AD`` splitting granularity, boilerplate filtering, and label leakage.
D. Defect-vocabulary recall and ``AH`` quantitative index coverage.
E. Chunk-count and vector/HNSW storage extrapolation to 40k / 80k rows.

All decisions and denominators are documented in the generated report so the
numbers can be reproduced or challenged.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

import openpyxl
from openpyxl.utils import column_index_from_string

from core.extract import rules as extract_rules
from core.tracks import DEFAULT_MAPPING_VERSION, assign_tracks, map_grade_for_track


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

SAMPLE_SIZE = 20
DEFAULT_SCALE_TARGET = 80_000
MAPPING_VERSION = DEFAULT_MAPPING_VERSION
HALFVEC_BYTES = 2_048  # halfvec(1024) = 2 bytes * 1024 dimensions
HNSW_NODE_BYTES = 256  # graph links + per-node metadata, see report assumptions
RUNTIME_SLACK = 1.15  # allocator / maintenance headroom

MAX_BLOCK_CHARS = 450
MIN_BLOCK_TARGET = 120

# Column contract: (logical key, exact header, expected Excel column letter).
# The expected letter is used to disambiguate the duplicated
# ``房屋综合安全鉴定名称`` header (BK = name, BM = code).
COLUMN_SPECS: tuple[tuple[str, str, str], ...] = (
    ("id", "id", "A"),
    ("zhuang_id", "幢id", "B"),
    ("detection_date", "房屋检测日期", "K"),
    ("appraisal_slug", "鉴定类型", "AI"),
    ("appraisal_name", "房屋鉴定类型名称", "M"),
    ("basis_name", "房屋安全鉴定依据名称", "H"),
    ("seismic_basis", "房屋抗震鉴定依据", "T"),
    ("damage_desc", "鉴定结论-现场检查检测情况及主要损坏", "AD"),
    ("conclusion_code", "鉴定结论-鉴定结论", "AE"),
    ("conclusion_name", "鉴定结论-鉴定结论名称", "AF"),
    ("conclusion_explain", "鉴定结论-鉴定结论解释", "AG"),
    ("check_rating_result", "鉴定结论-验算评级结果", "AH"),
    ("project_type", "项目类型名称", "AK"),
    ("usage_status", "使用状态", "AL"),
    ("unique_code", "唯一标记code", "AM"),
    ("org_code", "机构编码", "BG"),
    ("safety_conclusion_name", "房屋安全鉴定结论名称", "BH"),
    ("safety_conclusion_code", "房屋安全鉴定结论", "BL"),
    ("comprehensive_name", "房屋综合安全鉴定名称", "BK"),
    ("comprehensive_code", "房屋综合安全鉴定名称", "BM"),
    ("dangerous_name", "危房鉴定结论名称", "BR"),
    ("dangerous_code", "危房鉴定结论", "BP"),
    ("return_date", "退回日期", "BO"),
)

# Placeholder cells that carry no observation content.
PLACEHOLDER_WORDS = {
    "无",
    "略",
    "同上",
    "不涉及",
    "不适用",
    "无内容",
    "无此内容",
    "无此项",
    "见报告",
    "详见报告",
    "详见检测报告",
    "详见鉴定报告",
    "详见附件",
    "详见正文",
    "见附件",
    "见正文",
}

POINTER_PATTERN = (
    r"(?:详见|参见|见本报告|见报告|见附件|见正文|见检测结论|见鉴定结论|见结论"
    r"|见第[一二三四五六七八九十百\d.．]+[节章条页]|见(?:照片|附图)|见(?:表|图)\s*\d)"
)
POINTER_RE = re.compile(POINTER_PATTERN)
POINTER_CLAUSE_RE = POINTER_RE
NO_CONTENT_RE = re.compile(
    r"^(?:(?:本项目|该工程|该项目|本工程)?\s*(?:只做|仅做)(?:结构)?检测"
    r"(?:[，,]?不涉及(?:鉴定|评级))?"
    r"|不涉及鉴定|无该检查项|无现场检查|无损伤情况|无检查项|未检查|无此内容|无内容)"
)
_PARENTHETICAL_POINTER_RE = re.compile(
    rf"[（(][^（）()]*(?:{POINTER_CLAUSE_RE.pattern})[^（）()]*[）)]"
)
_POINTER_CLAUSE_STRIP_RE = re.compile(
    rf"(?:{POINTER_CLAUSE_RE.pattern})[^，,。；;！？!?]*[，,。；;]?"
)
DEFINITION_SUFFIX_RE = re.compile(
    r"(?:对|对于|低于|高于|符合|达到|满足|不符合|不满足|略低于|略高于|要求)\s*[:：]?\s*$"
)
DIRECTORY_TAIL_RE = re.compile(
    r"(?:情况|核查|检查|检测|评定|分析|内容|结论|概述|说明|项目|结果|记录|测绘|调查"
    r"|抽检|测试|量测|强度|尺寸|厚度|配置|位移|垂直度|材料强度|涂层|损伤|缺陷|外观"
    r"|裂缝|倾斜|沉降|配筋|钢筋|构造|连接|焊缝|质量|防腐|防火|防雷|渗漏|空鼓|老化"
    r"|设备|系统|概况|现状|调查结果|检测结果|检查结果)$"
)
LEADING_NUMBER_RE = re.compile(
    r"^\s*(?:\d{1,2}[、.．)）]|[一二三四五六七八九十]{1,3}[、.．]|（[一二三四五六七八九十\d]{1,3}）|\([一二三四五六七八九十\d]{1,3}\))\s*"
)

PUNCT_RE = re.compile(r"[\s。；，,.：:;、（）()【】\[\]《》\"'“”‘’!?！？/\\|_\-—–~·]+")

# Baseline defect vocabulary from ``core.extract.rules`` plus engineering terms
# that are common in Beijing inspection reports but absent from the base list.
EXTENDED_DEFECTS: dict[str, str] = {
    "蜂窝": "蜂窝",
    "麻面": "麻面",
    "孔洞": "孔洞",
    "跑模": "跑模",
    "污损": "污损",
    "老化": "老化",
    "龟裂": "龟裂",
    "发霉": "发霉",
    "泛碱": "泛碱",
    "鼓包": "鼓包",
    "酥松": "酥松",
    "粉化": "粉化",
    "锈胀": "锈胀",
    "脱漆": "脱漆",
    "漏雨": "漏雨",
    "水渍": "水渍",
    "潮湿": "潮湿",
    "开焊": "开焊",
    "挠度": "挠度",
    "翘边": "翘边",
    "断裂": "断裂",
    "坍塌": "坍塌",
    "下沉": "下沉",
    "腐蚀": "腐蚀",
    "积水": "积水",
    "堵塞": "堵塞",
    "断丝": "断丝",
    "断股": "断股",
    "损坏": "损坏",
    "失效": "失效",
    "缺失": "缺失",
    "夹渣": "夹渣",
    "疏松": "疏松",
    "返潮": "返潮",
    "受潮": "受潮",
    "歪闪": "歪闪",
    "外露": "外露",
    "裸露": "裸露",
    "霉变": "霉变",
    "下垂": "下垂",
    "弯曲": "弯曲",
    "缺损": "缺损",
    "起壳": "起壳",
    "磨损": "磨损",
    "故障": "故障",
    "腐朽": "腐朽",
    "受损": "受损",
    "偏低": "偏低",
    "偏小": "偏小",
    "不足": "不足",
    "超限": "超限",
    "危险构件": "危险构件",
    "危险点": "危险点",
    "不满足": "不满足",
    "不符合": "不符合",
    "不能满足": "不能满足",
    "低于": "低于",
    "破坏": "破坏",
    "淤积": "淤积",
}
EXTENDED_DEFECT_RE = re.compile("|".join(EXTENDED_DEFECTS))

DEFECT_GUARD_RE = re.compile("|".join([*extract_rules.DEFECTS, *EXTENDED_DEFECTS]))

TITLE_CITATION_RE = re.compile(r"《[^》]*》")
GRADE_TOKEN = r"[ABCD](?:su|se|eu|[a-zA-Z]?[uU]|[eE]\d*)?"
GRADE_GROUP = rf"{GRADE_TOKEN}(?:\s*(?:或|、|和|及)\s*{GRADE_TOKEN})*"
LEAKAGE_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Unit-level safety/seismic/comprehensive labels.
    re.compile(r"[ABCD]\s*(?:su|se|eu)(?![a-zA-Z])", re.IGNORECASE),
    # Bare component/subunit grades: cu级 / du级 / Au级 / Ae级 / De1级.
    re.compile(r"(?<![A-Za-z])[ABCD]\s*(?:[uU]|[eE]\d+)\s*级", re.IGNORECASE),
    # Repair-fund eligibility conclusions.
    re.compile(r"(?:符合|不符合)\s*[^。；;\n]{0,8}维修条件"),
    # Explicit assessment verbs: 评定为Bsu级 / 安全性为au级 / 抗震能力为Ae级.
    re.compile(
        r"(?:评定为|评为|评级为|鉴定评级为|安全性(?:等级|评级)?为|"
        r"综合安全性(?:等级|评级)?为|抗震能力(?:等级)?为)"
        rf"\s*{GRADE_TOKEN}\s*(?:级|su|se|eu)",
        re.IGNORECASE,
    ),
    # 安全性...等级/评级/鉴定结论 + 为/评为/评定为 + grade.
    re.compile(
        r"(?:安全性|综合安全性|抗震能力|抗震鉴定|危险性)[^。；;\n]{0,12}"
        rf"(?:等级|评级|鉴定结论)(?:为|评为|评定为|均为|全部为|都为)\s*{GRADE_TOKEN}\s*级",
        re.IGNORECASE,
    ),
    # 安全性鉴定评级：Beu级 / 综合安全性鉴定结论\nCeu级.
    re.compile(
        r"(?:安全性|综合安全性|抗震能力|抗震鉴定|危险性)[^。；;\n]{0,12}"
        rf"(?:等级|评级|鉴定结论)\s*[:：]\s*{GRADE_TOKEN}\s*级",
        re.IGNORECASE,
    ),
    # Component/subunit labels in conclusion phrasing:
    # 安全性等级评级结果为Bu级 / 鉴定评级：bu级 / 评级不低于Bu级 / 级别均为au级.
    re.compile(
        r"(?:安全性|鉴定|评级|级别|构件集)[^。；;\n]{0,14}"
        rf"(?:为|是|评为|评定为|不低于|不高于|均为|全部为|都为|结果[为是]?|[:：]|[（(])\s*"
        rf"[（(]?\s*{GRADE_GROUP}\s*[）)]?\s*级",
        re.IGNORECASE,
    ),
    # Repair-fund eligibility in longer phrasing.
    re.compile(r"符合[^。；;\n]{0,12}维修资金[^。；;\n]{0,6}(?:条件|要求)"),
    # Traditional 637-2009 labels.
    re.compile(
        rf"{GRADE_TOKEN}\s*级\s*(?:（安全）|（有缺陷）|（局部危险）|（整体危险）|房屋)",
        re.IGNORECASE,
    ),
    # Repair-scope / grade conclusions.
    re.compile(
        rf"结论[为是]\s*(?:大修|中修|小修|{GRADE_TOKEN}\s*级)", re.IGNORECASE
    ),
)

COMPREHENSIVE_CODE_MAP: dict[str, str] = {
    "10910074": "Aeu",
    "10910073": "Beu",
    "10910072": "Ceu",
    "10910071": "Deu",
}
DANGEROUS_CODE_MAP: dict[str, str | None] = {
    "108100104100": "A",
    "108100104101": "B",
    "108100104102": "C",
    "108100104103": "D",
    "108100104104": None,
}
# AE (鉴定结论-鉴定结论) dangerous-house code namespace, seen for JGJ 125 rows.
DANGEROUS_AF_CODE_MAP: dict[str, str] = {
    "108100100100": "A",
    "108100100101": "B",
    "108100100102": "C",
    "108100100103": "D",
    "108100100104": "A",
    "108100100105": "B",
    "108100100106": "C",
    "108100100107": "D",
}

SCOPE_RE = re.compile(r"(大修|中修|小修)")
CONDITION_GRADE_RE = re.compile(r"(基本完好房|完好房|一般损坏房|严重损坏房|危险房(?!屋))")
QUANT_UNIT_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:MPa|kN(?:/(?:m[²2]?|㎡))?|N/mm[²2]?|mm|cm|m[²2]?|‰)(?![A-Za-z])",
    re.IGNORECASE,
)
QUANT_GRADE_RE = re.compile(
    r"(?<![A-Za-z])(?:MU\d+|C\d{2}|M\d+(?:\.\d+)?)(?![A-Za-z])", re.IGNORECASE
)
QUANT_SYMBOL_RE = re.compile(r"[≥≤<>＜＞]\s*\d+(?:\.\d+)?")
QUANT_REBAR_RE = re.compile(r"[Φφ]\s*\d+(?:\s*@\s*\d+)?")
QUANT_DIMENSION_RE = re.compile(
    r"(?:尺寸|截面|宽|高|厚|长|直径)[^。；;\n]{0,8}\d+\s*[×xX]\s*\d+"
)
QUANT_POINTER_RE = re.compile(r"见(?:表|图|附图|照片|正文)")
TABLE_REF_RE = re.compile(
    r"(?:见|参见|满足|符合|按|依据|根据)?\s*(?:表|图|附图)\s*[0-9]+(?:[.\-．][0-9]+)*"
)
STANDARD_REF_RE = re.compile(
    r"(?:DB11/T|GB/T|JGJ/T|DB11|GB|JGJ|CJJ|JG)\s*/?\s*[A-Z]?\s*\d+(?:\.\d+)?(?:[-—–]\d{2,4})?"
    r"|第\s*\d+(?:\.\d+)*\s*[条章节款]"
)
QUANT_KEYWORD_RE = re.compile(
    r"(?:倾斜|沉降|配筋|高厚比|承载力|抗压强度|保护层|垂直度|挠度|截面尺寸|钢筋|裂缝宽度)"
    r"[^。；;\n]{0,12}(?:\d+\.\d+|\d+[Φφ]\d+|[Hh]?\s*/\s*\d+|\d+/\d+)"
)

SEISMIC_NEG_RE = re.compile(
    r"(?:不满足|不符合|未满足|不能满足)[^。；;\n]{0,24}抗震"
    r"|抗震[^。；;\n]{0,12}(?:不满足|不符合|未满足|不能满足)"
)
SEISMIC_POS_RE = re.compile(
    r"(?<!不)(?<!未)(?<!不能)(?:满足|符合)[^。；;\n]{0,24}抗震"
    r"|抗震[^。；;\n]{0,12}(?<!不)(?<!未)(?<!不能)(?:满足|符合)"
)
SHORT_NEGATION_RE = re.compile(r"^(?:无|未见|未发现|不存在|没有)")


class CompareError(RuntimeError):
    """A deterministic, user-facing input/configuration error."""


# ---------------------------------------------------------------------------
# Small utilities
# ---------------------------------------------------------------------------


def _clean_text(value: Any) -> str | None:
    """Normalize an Excel cell into stripped text, preserving code-like strings."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float):
        if math.isnan(value):
            return None
        if value.is_integer():
            text = str(int(value))
        else:
            text = repr(value)
    else:
        text = str(value)
    text = text.replace("\ufeff", "").strip()
    if not text or text.lower() in {"nan", "none", "null", "nat", "<none>"}:
        return None
    return text


def _clean_code(value: Any) -> str | None:
    text = _clean_text(value)
    if text is None:
        return None
    if re.fullmatch(r"-?\d+\.0+", text):
        text = text.split(".", 1)[0]
    if text in {"-1", "/", "//", "////"}:
        return None
    return text


def _has(text: str | None, *needles: str) -> bool:
    return bool(text and any(needle in text for needle in needles))


def _strip_punctuation(text: str) -> str:
    return PUNCT_RE.sub("", text or "")


def _effective_len(text: str) -> int:
    return len(_strip_punctuation(text))


def _has_defect_term(text: str) -> bool:
    return bool(DEFECT_GUARD_RE.search(text or ""))


def _strip_title_citations(text: str | None) -> str:
    """Remove 《标准名称》 before auditing labels: a title is not a grade."""
    return TITLE_CITATION_RE.sub("", text or "")


def leakage_spans(text: str | None) -> list[tuple[int, int]]:
    """Offsets of rating/conclusion labels, with 《titles》 blanked in place."""
    source = text or ""
    masked = TITLE_CITATION_RE.sub(lambda match: " " * len(match.group(0)), source)
    spans: list[tuple[int, int]] = []
    for index, pattern in enumerate(LEAKAGE_PATTERNS):
        for match in pattern.finditer(masked):
            # Bare Ase..Dse / Aeu..Deu / Asu..Dsu mentions can be definitions
            # ("对Ase级的要求"); the same token-level filter as grade extraction
            # applies to the leakage audit.
            if index == 0 and _is_definitional_prefix(
                masked[max(0, match.start() - 12):match.start()]
            ):
                continue
            spans.append((match.start(), match.end()))
    return spans


def leakage_matches(text: str | None) -> list[str]:
    source = text or ""
    return [source[start:end] for start, end in leakage_spans(source)]


def has_label_leakage(text: str | None) -> bool:
    return bool(leakage_spans(text))


def strip_rating_clauses(sentence: str) -> tuple[str, bool]:
    """Drop clauses containing rating labels, keep measurement clauses.

    Returns ``(cleaned, had_rating)``. A sentence with a rating label and a
    separate measurement clause yields the measurement clause instead of being
    discarded wholesale.
    """
    spans = leakage_spans(sentence)
    if not spans:
        return sentence, False
    parts = re.split(r"(?<=[，,；;。！？!?])", sentence)
    kept: list[str] = []
    offset = 0
    for part in parts:
        start = offset
        end = offset + len(part)
        offset = end
        if any(span_start < end and span_end > start for span_start, span_end in spans):
            continue
        kept.append(part)
    return "".join(kept).strip("，,；;。 "), True


def _percent(numerator: int | float, denominator: int | float) -> float:
    if not denominator:
        return 0.0
    return round(100.0 * numerator / denominator, 2)


def _quantile(sorted_values: Sequence[int], q: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    position = (len(sorted_values) - 1) * q
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return float(sorted_values[low])
    weight = position - low
    return sorted_values[low] * (1 - weight) + sorted_values[high] * weight


def _length_summary(lengths: Sequence[int]) -> dict[str, Any]:
    if not lengths:
        return {
            "count": 0,
            "p10": 0,
            "p50": 0,
            "p90": 0,
            "max": 0,
            "mean": 0.0,
            "le_10": 0,
            "le_10_rate": 0.0,
            "le_15": 0,
            "le_15_rate": 0.0,
        }
    ordered = sorted(lengths)
    return {
        "count": len(ordered),
        "p10": round(_quantile(ordered, 0.10), 1),
        "p50": round(_quantile(ordered, 0.50), 1),
        "p90": round(_quantile(ordered, 0.90), 1),
        "max": ordered[-1],
        "mean": round(sum(ordered) / len(ordered), 1),
        "le_10": sum(1 for item in ordered if item <= 10),
        "le_10_rate": _percent(sum(1 for item in ordered if item <= 10), len(ordered)),
        "le_15": sum(1 for item in ordered if item <= 15),
        "le_15_rate": _percent(sum(1 for item in ordered if item <= 15), len(ordered)),
    }


def _md_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ")


def _md_table(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    lines = ["| " + " | ".join(_md_cell(h) for h in headers) + " |"]
    lines.append("|" + "|".join("---" for _ in headers) + "|")
    for row in rows:
        lines.append("| " + " | ".join(_md_cell(cell) for cell in row) + " |")
    return "\n".join(lines)


class Reservoir:
    """Deterministic reservoir sampler with at most ``k`` retained items."""

    def __init__(self, k: int, seed: int) -> None:
        self.k = k
        self.rng = random.Random(seed)
        self.items: list[dict[str, Any]] = []
        self.seen = 0

    def add(self, item: dict[str, Any]) -> None:
        self.seen += 1
        if len(self.items) < self.k:
            self.items.append(item)
            return
        index = self.rng.randrange(self.seen)
        if index < self.k:
            self.items[index] = item

    def sample(self) -> list[dict[str, Any]]:
        return list(self.items)


@dataclass
class TrackProbe:
    in_scope: bool
    status: str  # mapped | unmapped | missing | conflict | out_of_scope
    label: str | None = None
    reason: str = ""


@dataclass
class PoolStats:
    rows: int = 0
    baseline_assigned: int = 0
    baseline_mapped: int = 0
    proposed_in_scope: int = 0
    proposed_mapped: int = 0
    proposed_uncovered: int = 0


@dataclass
class TrackCounters:
    in_scope: int = 0
    mapped: int = 0
    unmapped: int = 0
    missing: int = 0
    conflict: int = 0
    labels: Counter = field(default_factory=Counter)
    reasons: Counter = field(default_factory=Counter)

    def add(self, probe: TrackProbe) -> None:
        if not probe.in_scope:
            return
        self.in_scope += 1
        if probe.status == "mapped":
            self.mapped += 1
            self.labels[probe.label or "?"] += 1
        elif probe.status == "conflict":
            self.conflict += 1
            self.reasons[f"conflict: {probe.reason}"] += 1
        elif probe.status == "missing":
            self.missing += 1
            self.reasons[f"missing: {probe.reason}"] += 1
        else:
            self.unmapped += 1
            self.reasons[f"unmapped: {probe.reason}"] += 1

    def as_dict(self) -> dict[str, Any]:
        return {
            "in_scope": self.in_scope,
            "mapped": self.mapped,
            "unmapped": self.unmapped,
            "missing": self.missing,
            "conflict": self.conflict,
            "mapped_rate": _percent(self.mapped, self.in_scope),
            "mapping_rate_production": _percent(
                self.mapped, self.mapped + self.unmapped + self.conflict
            ),
            "labels": dict(self.labels.most_common()),
            "reasons": dict(self.reasons.most_common(10)),
        }


# ---------------------------------------------------------------------------
# Workbook reading
# ---------------------------------------------------------------------------


class WorkbookReader:
    """Stream rows from the first worksheet after validating the header contract."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.workbook = None
        self.worksheet = None
        self.index: dict[str, int] = {}
        self.headers: list[str] = []
        self.sheet_name = ""

    def __enter__(self) -> "WorkbookReader":
        try:
            try:
                self.workbook = openpyxl.load_workbook(
                    self.path, read_only=True, data_only=True
                )
            except Exception as exc:  # noqa: BLE001 - fail fast with context
                raise CompareError(f"无法读取 Excel 文件 {self.path}: {exc}") from exc
            if not self.workbook.worksheets:
                raise CompareError(f"Excel 文件没有工作表: {self.path}")
            target = "Sheet1" if "Sheet1" in self.workbook.sheetnames else self.workbook.sheetnames[0]
            self.worksheet = self.workbook[target]
            self.sheet_name = self.worksheet.title
            header_row = next(
                self.worksheet.iter_rows(min_row=1, max_row=1, values_only=True), None
            )
            if header_row is None:
                raise CompareError(f"工作表 {self.sheet_name!r} 为空，缺少表头")
            self.headers = [str(value).replace("\ufeff", "").strip() if value is not None else "" for value in header_row]
            self._validate_headers()
        except Exception:
            if self.workbook is not None:
                self.workbook.close()
            raise
        return self

    def __exit__(self, *exc_info: Any) -> None:
        if self.workbook is not None:
            self.workbook.close()

    def _validate_headers(self) -> None:
        # Report missing names before any duplicate-column disambiguation so a
        # shifted/removed column produces the useful error first.
        missing = [
            f"{header} ({letter})"
            for _, header, letter in COLUMN_SPECS
            if header not in self.headers
        ]
        if missing:
            raise CompareError(
                "缺少必填表头: " + ", ".join(missing) + f"（实际列数 {len(self.headers)}）"
            )
        ambiguous: list[str] = []
        for key, header, letter in COLUMN_SPECS:
            expected_index = column_index_from_string(letter) - 1
            if (
                expected_index < len(self.headers)
                and self.headers[expected_index] == header
            ):
                self.index[key] = expected_index
                continue
            if key in {"comprehensive_name", "comprehensive_code"}:
                raise CompareError(
                    f"重复表头 {header!r} 必须位于 {letter} 列，实际为 "
                    f"{self.headers[expected_index] if expected_index < len(self.headers) else '(缺列)'!r}"
                )
            occurrences = [i for i, value in enumerate(self.headers) if value == header]
            if len(occurrences) == 1:
                self.index[key] = occurrences[0]
            else:
                ambiguous.append(
                    f"{header} ({letter}) 出现在第 {[i + 1 for i in occurrences]} 列，且不在预期列"
                )
        if ambiguous:
            raise CompareError("表头存在歧义: " + "; ".join(ambiguous))

    def rows(self) -> Iterator[tuple[int, tuple[Any, ...]]]:
        for row_no, row in enumerate(
            self.worksheet.iter_rows(min_row=2, values_only=True), start=2
        ):
            if row is None:
                continue
            if not any(
                cell is not None and str(cell).strip() != "" for cell in row
            ):
                continue
            yield row_no, row

    def value(self, row: Sequence[Any], key: str) -> Any:
        index = self.index[key]
        return row[index] if index < len(row) else None


# ---------------------------------------------------------------------------
# Dimension B: track probes (proposed multi-track extension, script-local only)
# ---------------------------------------------------------------------------


@dataclass
class RowContext:
    row_no: int
    row_id: str | None
    appraisal_slug: str | None
    appraisal_name: str | None
    project_type: str | None
    basis: str | None
    seismic_basis: str | None
    damage_desc: str | None
    conclusion_code: str | None
    conclusion_name: str | None
    conclusion_explain: str | None
    check_rating: str | None
    safety_conclusion_name: str | None
    safety_conclusion_code: str | None
    comprehensive_name: str | None
    comprehensive_code: str | None
    dangerous_name: str | None
    dangerous_code: str | None
    usage_status: str | None
    return_date: str | None
    unique_code: str | None
    org_code: str | None
    zhuang_id: str | None
    detection_date: str | None


def _is_definitional_prefix(prefix: str) -> bool:
    """True when a grade is introduced as a definition/reference, not a result."""
    return bool(DEFINITION_SUFFIX_RE.search(prefix))


def _extract_labeled_grades(
    text: str | None, suffix: str, anchors: Sequence[str]
) -> set[str]:
    """Extract a full ``A..D + suffix`` label from conclusion text.

    Definitional mentions (``对Aeu级`` / ``略低于...对Asu级``) are ignored by a
    token-level prefix check. Working sentence by sentence prevents anchors from
    crossing newlines or ``《standard titles》``. Two genuinely different labels
    (e.g. two building zones) are returned as a conflict set.
    """
    if not text:
        return set()
    cleaned = _strip_title_citations(text)
    sentences = [
        part for part in re.split(r"(?<=[。；;！？!?])|\n+", cleaned) if part.strip()
    ]
    nondefinitional: set[str] = set()
    anchored: set[str] = set()
    leading_labels: set[str] = set()
    for sentence in sentences:
        for match in re.finditer(rf"([ABCD])\s*{suffix}(?![a-zA-Z])", sentence, re.I):
            prefix = sentence[max(0, match.start() - 12):match.start()]
            if _is_definitional_prefix(prefix):
                continue
            nondefinitional.add(f"{match.group(1).upper()}{suffix}")
        for anchor in anchors:
            for match in re.finditer(
                rf"{anchor}[^。；;\n]{{0,30}}?([ABCD])\s*{suffix}(?![a-zA-Z])",
                sentence,
                re.I,
            ):
                prefix = sentence[max(0, match.start(1) - 12):match.start(1)]
                if _is_definitional_prefix(prefix):
                    continue
                anchored.add(f"{match.group(1).upper()}{suffix}")
        leading = re.match(
            rf"^\s*[（(]?\s*(?:[0-9一二三四五六七八九十]+[）)、.]\s*)?([ABCD])\s*{suffix}(?![a-zA-Z])",
            sentence,
            re.I,
        )
        if leading:
            leading_labels.add(f"{leading.group(1).upper()}{suffix}")
    if nondefinitional:
        return nondefinitional
    if anchored:
        return anchored
    if leading_labels:
        return leading_labels
    return set()


def probe_repair_fund(ctx: RowContext) -> TrackProbe:
    grade = map_grade_for_track(
        "repair_fund",
        conclusion_name=ctx.conclusion_name,
        conclusion_code=ctx.conclusion_code,
        mapping_version=MAPPING_VERSION,
    )
    has_basis = _has(ctx.basis, "272号", "专项维修资金")
    has_explicit = _has(ctx.conclusion_name, "维修条件", "维修资金")
    in_scope = has_basis or has_explicit or grade.status in {"mapped", "conflict"}
    if not in_scope:
        return TrackProbe(False, "out_of_scope")
    if grade.status == "mapped":
        return TrackProbe(True, "mapped", grade.grade_code, "272 basis / eligibility conclusion")
    if grade.status == "conflict":
        return TrackProbe(True, "conflict", None, "eligibility text conflicts with code")
    if grade.status == "missing":
        return TrackProbe(True, "missing", None, "272 basis but no conclusion columns")
    return TrackProbe(True, "unmapped", None, "repair-fund context without eligibility label")


def probe_safety(ctx: RowContext) -> TrackProbe:
    """Script-local safety scope probe (637 / 50292 / 55021), axis-isolated.

    Deliberately does not reuse ``assign_tracks`` scope, so safety-axis gaps in
    the baseline can surface. The grade itself still comes from
    ``core.tracks.map_safety_grade`` to preserve strict axis isolation.
    """
    grade = map_grade_for_track(
        "safety",
        safety_conclusion_name=ctx.safety_conclusion_name,
        safety_conclusion_code=ctx.safety_conclusion_code,
        conclusion_name=ctx.conclusion_name,
        conclusion_code=ctx.conclusion_code,
        basis_raw=ctx.basis,
        appraisal_name=ctx.appraisal_name,
        mapping_version=MAPPING_VERSION,
    )
    has_std = _has(
        ctx.basis,
        "637",
        "50292",
        "55021",
        "民用建筑可靠性鉴定",
        "房屋结构综合安全性鉴定",
        "既有建筑鉴定与加固通用规范",
    )
    has_explicit = (
        bool(ctx.safety_conclusion_name or ctx.safety_conclusion_code)
        or grade.status in {"mapped", "conflict"}
        or _has(
            ctx.conclusion_name,
            "Asu",
            "Bsu",
            "Csu",
            "Dsu",
            "Au级",
            "Bu级",
            "Cu级",
            "Du级",
        )
    )
    jgj_only = _has(ctx.basis, "125", "危险房屋") and not has_std
    in_scope = (has_std or has_explicit) and not (jgj_only and not has_explicit)
    if not in_scope:
        return TrackProbe(False, "out_of_scope")
    source = grade.source_column or "BH/BL/AF/AE"
    if grade.status == "mapped":
        return TrackProbe(True, "mapped", grade.grade_code, source)
    if grade.status == "missing":
        return TrackProbe(
            True, "missing", None, "safety context but BH/BL/AF/AE all empty"
        )
    if grade.status == "conflict":
        return TrackProbe(True, "conflict", None, f"safety grade conflict in {source}")
    return TrackProbe(
        True,
        "unmapped",
        None,
        f"safety context without Asu..Dsu/Au..Du label in {source}",
    )


def probe_repair_scope(ctx: RowContext) -> TrackProbe:
    basis_scope = _has(ctx.basis, "930号", "509-")
    text = " ".join(
        part
        for part in (ctx.conclusion_name, ctx.conclusion_explain)
        if part
    )
    words = set(SCOPE_RE.findall(text))
    in_scope = basis_scope or bool(words)
    if not in_scope:
        return TrackProbe(False, "out_of_scope")
    if len(words) > 1:
        return TrackProbe(True, "conflict", None, "multiple scope labels")
    if words:
        return TrackProbe(True, "mapped", next(iter(words)), "930 / DB11 509 scope")
    return TrackProbe(True, "unmapped", None, "scope basis without 大/中/小修 conclusion")


def _seismic_statement(texts: Sequence[str | None]) -> str | None:
    combined = " ".join(text for text in texts if text)
    if not combined:
        return None
    has_neg = bool(SEISMIC_NEG_RE.search(combined))
    has_pos = bool(SEISMIC_POS_RE.search(combined))
    if has_neg and has_pos:
        # "抗震措施满足，但部分构件承载力不满足" is a determinate nonconformity,
        # not an unresolvable conflict. Keep conflict for cross-zone contradictions.
        local_negative = bool(
            re.search(
                r"(?:抗震)?(?:措施|承载能力|承载力|构件|部分|个别|局部)"
                r"[^。；;\n]{0,12}(?:不满足|不符合|未满足|不能满足)",
                combined,
            )
            or re.search(
                r"(?:不满足|不符合|未满足|不能满足)"
                r"[^。；;\n]{0,12}(?:措施|承载能力|承载力|构件|部分|个别|局部)",
                combined,
            )
        )
        return "不满足抗震要求" if local_negative else "conflict"
    if has_neg:
        return "不满足抗震要求"
    if has_pos:
        return "满足抗震要求"
    return None


def probe_seismic(ctx: RowContext) -> TrackProbe:
    source_texts = [
        ctx.conclusion_name,
        ctx.safety_conclusion_name,
        ctx.comprehensive_name,
        ctx.check_rating,
        ctx.conclusion_explain,
    ]
    grades: set[str] = set()
    for text in source_texts:
        grades.update(_extract_labeled_grades(text, "se", ("抗震", "抗震能力")))
    statement = _seismic_statement(source_texts)
    in_scope = bool(ctx.seismic_basis) or bool(grades) or bool(statement)
    if not in_scope:
        return TrackProbe(False, "out_of_scope")
    if len(grades) > 1:
        return TrackProbe(True, "conflict", None, "cross-source/multi-zone Ase..Dse disagreement")
    if grades:
        return TrackProbe(True, "mapped", next(iter(grades)), "seismic conclusion/verification text")
    if statement == "conflict":
        return TrackProbe(True, "conflict", None, "positive and negative seismic statements")
    if statement:
        return TrackProbe(True, "mapped", statement, "seismic conclusion text")
    return TrackProbe(True, "unmapped", None, "seismic basis but no seismic label")


def probe_comprehensive(ctx: RowContext) -> TrackProbe:
    code_grade = COMPREHENSIVE_CODE_MAP.get(ctx.comprehensive_code or "")
    source_grades = [
        _extract_labeled_grades(
            ctx.comprehensive_name, "eu", ("综合安全性", "综合安全")
        ),
        {code_grade} if code_grade else set(),
        _extract_labeled_grades(
            ctx.conclusion_name, "eu", ("综合安全性", "综合安全")
        ),
        _extract_labeled_grades(
            ctx.check_rating, "eu", ("综合安全性", "综合安全")
        ),
        _extract_labeled_grades(
            ctx.conclusion_explain, "eu", ("综合安全性", "综合安全")
        ),
    ]
    structured: set[str] = set().union(*source_grades)
    in_scope = (
        _has(ctx.basis, "637")
        or bool(ctx.comprehensive_name)
        or bool(ctx.comprehensive_code)
        or bool(structured)
    )
    if not in_scope:
        return TrackProbe(False, "out_of_scope")
    if len(structured) > 1:
        return TrackProbe(
            True, "conflict", None, "cross-source/multi-zone Aeu..Deu disagreement"
        )
    if structured:
        return TrackProbe(True, "mapped", next(iter(structured)), "BK/BM/AF/AH/AG text")
    return TrackProbe(True, "unmapped", None, "637/comprehensive context without Aeu..Deu")


def _dangerous_conclusion_grades(ctx: RowContext) -> set[str]:
    """Dangerous grades from AF text plus the AE dangerous-code namespace.

    Only rows already in a dangerous-house context are eligible. Otherwise
    DB11/T 637-2009 safety labels such as ``B级（有缺陷）房屋`` / ``108100101101``
    would be misread as JGJ 125 dangerous grades.
    """
    dangerous_context = (
        _has(ctx.basis, "125", "危险房屋")
        or bool(ctx.dangerous_name)
        or bool(ctx.dangerous_code)
        or (ctx.conclusion_code or "").startswith("1081001001")
    )
    if not dangerous_context:
        return set()
    labels = {
        match.upper()
        for match in re.findall(r"([ABCD])\s*级", ctx.conclusion_name or "")
    }
    code_grade = DANGEROUS_AF_CODE_MAP.get(ctx.conclusion_code or "")
    if code_grade:
        labels.add(code_grade)
    return labels


def probe_dangerous(ctx: RowContext) -> TrackProbe:
    """JGJ 125 dangerous building: BR first, then BP code, then AF/AE fallback."""
    raw = (ctx.dangerous_name or "").strip()
    normalized = _strip_punctuation(raw)
    conclusion_grades = _dangerous_conclusion_grades(ctx)
    if normalized.startswith("不适用"):
        # BR explicitly says not applicable; a conflicting AF/AE grade is a
        # data contradiction, not a silent out-of-scope row.
        if conclusion_grades:
            return TrackProbe(
                True, "conflict", None, "BR=不适用 but AF/AE carries a dangerous grade"
            )
        return TrackProbe(False, "out_of_scope", reason="BR=不适用")

    if not normalized:
        if ctx.dangerous_code in DANGEROUS_CODE_MAP:
            code_grade = DANGEROUS_CODE_MAP[ctx.dangerous_code or ""]
            if code_grade:
                if conclusion_grades and code_grade not in conclusion_grades:
                    return TrackProbe(
                        True, "conflict", None, "BP code disagrees with AF/AE grade"
                    )
                return TrackProbe(True, "mapped", code_grade, "BP code fallback")
            if conclusion_grades:
                return TrackProbe(
                    True, "conflict", None, "BP=不适用 but AF/AE carries a dangerous grade"
                )
            return TrackProbe(False, "out_of_scope", reason="BP=不适用")
        if conclusion_grades:
            return _mapped_or_conflict(conclusion_grades, "AF/AE dangerous conclusion")
        if _has(ctx.basis, "125", "危险房屋"):
            return TrackProbe(True, "missing", None, "JGJ 125 basis but no BR/BP/AF/AE label")
        return TrackProbe(False, "out_of_scope")

    labels = {match.upper() for match in re.findall(r"([ABCD])\s*级", raw)}
    if len(labels) > 1:
        return TrackProbe(True, "conflict", None, "multiple dangerous grades in BR")
    if labels:
        if conclusion_grades and labels != conclusion_grades:
            return TrackProbe(
                True, "conflict", None, "BR disagrees with AF/AE dangerous grade"
            )
        return TrackProbe(True, "mapped", next(iter(labels)), "BR 危房鉴定结论名称")
    if conclusion_grades:
        return _mapped_or_conflict(conclusion_grades, "AF/AE dangerous conclusion")
    return TrackProbe(True, "unmapped", None, "BR present but no A/B/C/D label")


def _mapped_or_conflict(labels: set[str], reason: str) -> TrackProbe:
    if len(labels) > 1:
        return TrackProbe(True, "conflict", None, f"multiple dangerous grades in {reason}")
    return TrackProbe(True, "mapped", next(iter(labels)), reason)


def _assessment_label(text: str | None) -> str | None:
    if not text:
        return None
    if re.search(r"不符合[^。；;\n]{0,12}安全使用", text):
        return "不符合安全使用要求"
    if re.search(r"基本符合[^。；;\n]{0,12}安全使用", text):
        return "基本符合安全使用要求"
    stripped = text.replace("不符合", "").replace("基本符合", "")
    if re.search(r"符合[^。；;\n]{0,12}安全使用", stripped):
        return "符合安全使用要求"
    if "未发现安全隐患" in text:
        return "未发现安全隐患"
    if re.search(r"存在[^。；;\n]{0,8}安全隐患", text):
        return "存在安全隐患"
    return None


def probe_safety_assessment(ctx: RowContext) -> TrackProbe:
    in_scope = (
        ctx.appraisal_name == "安全评估"
        or _has(ctx.basis, "安全评估技术规程")
        or _has(ctx.conclusion_name, "安全评估")
    )
    if not in_scope:
        return TrackProbe(False, "out_of_scope")
    text = " ".join(
        part for part in (ctx.conclusion_name, ctx.conclusion_explain) if part
    )
    label = _assessment_label(text)
    if label:
        return TrackProbe(True, "mapped", label, "安全评估 conclusion text")
    if not text:
        return TrackProbe(True, "missing", None, "no conclusion columns")
    return TrackProbe(True, "unmapped", None, "安全评估 context without assessment label")


def probe_condition_grade(ctx: RowContext) -> TrackProbe:
    in_scope = ctx.appraisal_name == "完损等级" or _has(ctx.basis, "完损等级")
    if not in_scope:
        return TrackProbe(False, "out_of_scope")
    text = " ".join(
        part
        for part in (ctx.conclusion_name, ctx.conclusion_explain, ctx.check_rating)
        if part
    )
    labels = set(CONDITION_GRADE_RE.findall(text))
    if len(labels) > 1:
        return TrackProbe(True, "conflict", None, "multiple condition grades")
    if labels:
        return TrackProbe(True, "mapped", next(iter(labels)), "完损等级 conclusion text")
    if not text:
        return TrackProbe(True, "missing", None, "no conclusion columns")
    return TrackProbe(True, "unmapped", None, "完损等级 context without grade label")


PROPOSED_TRACKS: tuple[tuple[str, Any], ...] = (
    ("repair_fund", probe_repair_fund),
    ("safety", probe_safety),
    ("repair_scope", probe_repair_scope),
    ("seismic", probe_seismic),
    ("comprehensive", probe_comprehensive),
    ("dangerous", probe_dangerous),
    ("safety_assessment", probe_safety_assessment),
    ("condition_grade", probe_condition_grade),
)


# ---------------------------------------------------------------------------
# Dimension C: boilerplate filtering and semantic block splitting
# ---------------------------------------------------------------------------


def _is_directory_title(segment: str) -> bool:
    text = segment.strip()
    if not text:
        return True
    text = LEADING_NUMBER_RE.sub("", text).strip()
    if not text or len(text) > 40:
        return False
    if _has_defect_term(text):
        return False
    return bool(DIRECTORY_TAIL_RE.search(text))


def _pointer_residual(text: str) -> str:
    """Remove pointer clauses and directory headings, preserving real content.

    A pointer inside a parenthetical (e.g. ``（缺陷照片见附件三）``) must not
    delete the whole sentence: only the pointer clause is stripped.
    """
    segments = [part for part in re.split(r"(?<=[。；;！？!?])|\n+", text) if part.strip()]
    kept: list[str] = []
    def keep_defect_parenthetical(match: re.Match[str]) -> str:
        inner = match.group(0)
        if _has_defect_term(inner):
            return _POINTER_CLAUSE_STRIP_RE.sub("", inner)
        return ""

    for segment in segments:
        segment = _PARENTHETICAL_POINTER_RE.sub(keep_defect_parenthetical, segment)
        segment = _POINTER_CLAUSE_STRIP_RE.sub("", segment)
        segment = segment.strip("，,；; ")
        if not segment:
            continue
        if _is_directory_title(segment):
            continue
        kept.append(segment)
    return "\n".join(kept)


def classify_boilerplate(text: str) -> tuple[bool, bool, str | None, str]:
    """Return ``(intercepted, guard_saved, class, reason)``.

    The two strategy classes are placeholder (including the ≤4-char sub-reason)
    and pointer. ``empty``/``short`` are sub-reasons, not separate strategies.
    A defect-term guard prevents the literal short/pointer rules from deleting
    real short findings; negation-prefixed short phrases are still intercepted.
    """
    normalized = _strip_punctuation(text)
    if not normalized:
        return True, False, "empty", "empty after punctuation removal"
    if normalized in PLACEHOLDER_WORDS:
        return True, False, "placeholder", "pure placeholder word/phrase"
    if NO_CONTENT_RE.match(normalized) and not _has_defect_term(normalized):
        return True, False, "placeholder", "no-content phrase"
    if len(normalized) <= 4:
        if SHORT_NEGATION_RE.match(normalized):
            return True, False, "short", "<=4 effective characters with a negation prefix"
        if _has_defect_term(normalized):
            return False, True, "short", "short but contains a defect term"
        return True, False, "short", "<=4 effective characters"
    if POINTER_RE.search(text):
        residual = _pointer_residual(text)
        if _effective_len(residual) < 15:
            if SHORT_NEGATION_RE.match(_strip_punctuation(residual)):
                return True, False, "pointer", "pointer residual is a short negation"
            if _has_defect_term(residual):
                return False, True, "pointer", "pointer residual contains a defect term"
            return True, False, "pointer", "pointer-only content with <15 residual characters"
    return False, False, None, ""


def rule_self_check() -> list[dict[str, Any]]:
    """Deterministic regression cases for the anti-false-kill contract."""
    cases = [
        ("外墙空鼓开裂", False, False),
        ("钢丝绳断丝", False, False),
        ("墙体裂缝", False, True),
        ("外墙空鼓开裂（详见照片）", False, True),
        ("外观检查（存在裂缝，详见照片）", False, True),
        ("钢筋外露", False, True),
        ("房屋存在多处损坏，详见报告正页。", False, True),
        ("无", True, False),
        ("无情况", True, False),
        ("详见报告4.1节", True, False),
        ("见本报告4.2节", True, False),
        ("只做检测，不涉及鉴定", True, False),
        ("详见鉴定报告“海(鉴)字第(1410247)号”", True, False),
        (
            "1、结构体系及构件平面布置情况核查\n"
            "本工程结构体系及构件平面布置情况核查详见报告4.1节。",
            True,
            False,
        ),
    ]
    results = []
    for text, expected_intercept, expected_guard in cases:
        intercepted, guard_saved, boiler_class, reason = classify_boilerplate(text)
        results.append(
            {
                "text": text,
                "intercepted": intercepted,
                "guard_saved": guard_saved,
                "class": boiler_class,
                "expected_intercepted": expected_intercept,
                "expected_guard_saved": expected_guard,
                "pass": intercepted == expected_intercept
                and guard_saved == expected_guard,
            }
        )
    return results


def _paragraph_units(text: str) -> list[str]:
    prepared = re.sub(
        r"([。；;！？!?])\s*(?=(?:\d{1,2}[、)]|（\d{1,2}）|\([0-9]{1,2}\)))",
        r"\1\n",
        text,
    )
    units: list[str] = []
    for line in re.split(r"\n+", prepared):
        line = line.strip()
        if not line:
            continue
        units.append(line)
    return units


def _split_sentences(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"(?<=[。；;！？!?])|\n+", text) if part.strip()]


def _hard_pack(piece: str, limit: int) -> list[str]:
    if len(piece) <= limit:
        return [piece]
    chunks: list[str] = []
    remaining = piece
    while len(remaining) > limit:
        cut = limit
        window = remaining[:limit]
        for marker in ("。", "；", "，", "、", " "):
            position = window.rfind(marker)
            if position >= limit - 80:
                cut = position + 1
                break
        chunks.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    if remaining:
        chunks.append(remaining)
    return chunks


def _balanced_split(text: str) -> tuple[str, str] | None:
    """Split a 240-900 char block into two blocks of at least 120 chars."""
    if not (2 * MIN_BLOCK_TARGET <= len(text) <= 2 * MAX_BLOCK_CHARS):
        return None
    target = len(text) // 2
    best: tuple[int, int] | None = None
    for match in re.finditer(r"[。；;，,、\s]", text):
        position = match.end()
        if (
            MIN_BLOCK_TARGET <= position <= MAX_BLOCK_CHARS
            and MIN_BLOCK_TARGET <= len(text) - position <= MAX_BLOCK_CHARS
        ):
            score = abs(position - target)
            if best is None or score < best[0]:
                best = (score, position)
    if best is not None:
        cut = best[1]
    else:
        cut = min(MAX_BLOCK_CHARS, max(MIN_BLOCK_TARGET, target))
        if len(text) - cut < MIN_BLOCK_TARGET:
            cut = len(text) - MIN_BLOCK_TARGET
    left = text[:cut].strip()
    right = text[cut:].strip()
    if (
        MIN_BLOCK_TARGET <= len(left) <= MAX_BLOCK_CHARS
        and MIN_BLOCK_TARGET <= len(right) <= MAX_BLOCK_CHARS
    ):
        return left, right
    return None


def _rebalance_short_blocks(blocks: list[str]) -> list[str]:
    """Absorb a trailing short block by merging or re-splitting with its neighbor."""
    result: list[str] = []
    for block in blocks:
        if result and len(block) < MIN_BLOCK_TARGET:
            combined = f"{result[-1]}\n{block}"
            if len(combined) <= MAX_BLOCK_CHARS:
                result[-1] = combined
                continue
            balanced = _balanced_split(combined)
            if balanced is not None:
                result[-1], right = balanced
                result.append(right)
                continue
        result.append(block)
    # A short first block cannot see a predecessor in the loop above.
    if len(result) >= 2 and len(result[0]) < MIN_BLOCK_TARGET:
        combined = f"{result[0]}\n{result[1]}"
        if len(combined) <= MAX_BLOCK_CHARS:
            result[0] = combined
            del result[1]
        else:
            balanced = _balanced_split(combined)
            if balanced is not None:
                result[0], result[1] = balanced
    return result


def split_semantic_blocks(text: str) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if len(text) <= MAX_BLOCK_CHARS:
        return [text]
    pieces: list[str] = []
    for unit in _paragraph_units(text):
        if len(unit) <= MAX_BLOCK_CHARS:
            pieces.append(unit)
        else:
            for sentence in _split_sentences(unit):
                pieces.extend(_hard_pack(sentence, MAX_BLOCK_CHARS))
    blocks: list[str] = []
    current = ""
    for piece in pieces:
        piece = piece.strip()
        if not piece:
            continue
        if not current:
            current = piece
            continue
        candidate = f"{current}\n{piece}"
        if len(candidate) <= MAX_BLOCK_CHARS:
            current = candidate
        else:
            blocks.append(current)
            current = piece
    if current:
        blocks.append(current)
    return _rebalance_short_blocks(blocks)


def _is_quantitative(sentence: str) -> bool:
    # Strip pointer clauses and citations rather than rejecting the sentence:
    # "钢拉杆直径20mm，检测结果见正文" still carries a measurement.
    body = _POINTER_CLAUSE_STRIP_RE.sub("", sentence)
    body = QUANT_POINTER_RE.sub("", body)
    body = TABLE_REF_RE.sub("", LEADING_NUMBER_RE.sub("", body))
    body = STANDARD_REF_RE.sub("", body)
    return bool(
        QUANT_UNIT_RE.search(body)
        or QUANT_GRADE_RE.search(body)
        or QUANT_SYMBOL_RE.search(body)
        or QUANT_REBAR_RE.search(body)
        or QUANT_DIMENSION_RE.search(body)
        or QUANT_KEYWORD_RE.search(body)
    )


def extract_quantitative_sentences(ah: str) -> tuple[list[str], list[str], list[str]]:
    """Split ``AH`` into (quantitative, clean/stripped, rating-leaked) sentences.

    A quantitative sentence that carries a rating label is not discarded
    wholesale: rating clauses are removed and any remaining measurement clause
    is retained in ``clean``. ``leaked`` keeps the original sentence for audit.
    """
    sentences = [part.strip() for part in re.split(r"(?<=[。；;])|\n+", ah) if part.strip()]
    quantitative = [sentence for sentence in sentences if _is_quantitative(sentence)]
    clean: list[str] = []
    leaked: list[str] = []
    for sentence in quantitative:
        stripped, had_rating = strip_rating_clauses(sentence)
        if had_rating:
            leaked.append(sentence)
            if stripped and _is_quantitative(stripped):
                clean.append(stripped)
        else:
            clean.append(sentence)
    return quantitative, clean, leaked


# ---------------------------------------------------------------------------
# Main analyzer
# ---------------------------------------------------------------------------


class Analyzer:
    def __init__(self, reader: WorkbookReader, seed: int) -> None:
        self.reader = reader
        self.seed = seed
        self.rows = 0
        self.timing: dict[str, float] = {}
        self.samples = {
            "boilerplate_intercepted": Reservoir(SAMPLE_SIZE, seed + 1),
            "boilerplate_guard_saved": Reservoir(SAMPLE_SIZE, seed + 2),
            "long_text_split": Reservoir(SAMPLE_SIZE, seed + 3),
            "unmapped_rows": Reservoir(SAMPLE_SIZE, seed + 4),
            "zero_defect_rows": Reservoir(SAMPLE_SIZE, seed + 5),
            "ah_quantitative_sentences": Reservoir(SAMPLE_SIZE, seed + 6),
            "usage_status_zero": Reservoir(SAMPLE_SIZE, seed + 7),
            "returned_but_status3": Reservoir(SAMPLE_SIZE, seed + 8),
            "label_leakage": Reservoir(SAMPLE_SIZE, seed + 10),
        }
        # Dimension A
        self.pingfang_rows = 0
        self.pingfang_shell = 0
        self.status_zero = 0
        self.returned = 0
        self.status_zero_and_returned = 0
        self.status_zero_or_returned = 0
        self.returned_status3 = 0
        self.non_pingfang_org_empty = 0
        self.cleaned_org_empty = 0
        self.unique_code_empty = 0
        self.zhuang_empty = 0
        self.zhuang_to_codes: dict[str, set[str]] = {}
        self.code_to_zhuangs: dict[str, set[str]] = {}
        self.zhuang_row_counts: Counter = Counter()
        self.code_row_counts: Counter = Counter()
        # Pools
        self.pools = {
            "all": PoolStats(),
            "non_pingfang": PoolStats(),
            "cleaned": PoolStats(),
        }
        self.cleaned_rows = 0
        self.text_rows = 0
        # Dimension B
        self.baseline_tracks: dict[str, TrackCounters] = {
            "repair_fund": TrackCounters(),
            "safety": TrackCounters(),
        }
        self.proposed_tracks: dict[str, TrackCounters] = {
            name: TrackCounters() for name, _ in PROPOSED_TRACKS
        }
        self.baseline_uncovered: Counter = Counter()
        self.proposed_uncovered: Counter = Counter()
        self.proposed_in_scope_unmapped: Counter = Counter()
        self.baseline_reasons: Counter = Counter()
        # Dimension C
        self.baseline_template_clauses = 0
        self.baseline_fully_template_rows = 0
        self.baseline_slices = 0
        self.baseline_slice_lengths: list[int] = []
        self.proposed_intercepted = 0
        self.proposed_guard_saved = 0
        self.proposed_blocks = 0
        self.proposed_block_lengths: list[int] = []
        self.proposed_long_rows = 0
        self.proposed_gt450_blocks = 0
        self.proposed_lt120_blocks = 0
        self.proposed_long_blocks = 0
        self.proposed_long_lt120 = 0
        self.proposed_blocks_with_pointer = 0
        self.proposed_blocks_with_title = 0
        self.proposed_kept_rows_with_pointer = 0
        self.ad_leakage_rows = 0
        self.ad_leakage_sample = Reservoir(SAMPLE_SIZE, seed + 9)
        # Dimension D
        self.proposed_kept_rows = 0
        self.baseline_zero_defect = 0
        self.baseline_zero_defect_kept = 0
        self.proposed_zero_defect = 0
        self.proposed_zero_defect_all = 0
        self.extended_gain_rows = 0
        self.ah_rows = 0
        self.ah_quant_records = 0
        self.ah_quant_sentences = 0
        self.ah_quant_clean_sentences = 0
        self.ah_leak_sentences = 0
        # Dimension E
        self.baseline_quant_rows = 0

    # -- per-row context -------------------------------------------------
    def _context(self, row_no: int, row: Sequence[Any]) -> RowContext:
        value = self.reader.value
        return RowContext(
            row_no=row_no,
            row_id=_clean_text(value(row, "id")),
            appraisal_slug=_clean_text(value(row, "appraisal_slug")),
            appraisal_name=_clean_text(value(row, "appraisal_name")),
            project_type=_clean_text(value(row, "project_type")),
            basis=_clean_text(value(row, "basis_name")),
            seismic_basis=_clean_text(value(row, "seismic_basis")),
            damage_desc=_clean_text(value(row, "damage_desc")),
            conclusion_code=_clean_code(value(row, "conclusion_code")),
            conclusion_name=_clean_text(value(row, "conclusion_name")),
            conclusion_explain=_clean_text(value(row, "conclusion_explain")),
            check_rating=_clean_text(value(row, "check_rating_result")),
            safety_conclusion_name=_clean_text(value(row, "safety_conclusion_name")),
            safety_conclusion_code=_clean_code(value(row, "safety_conclusion_code")),
            comprehensive_name=_clean_text(value(row, "comprehensive_name")),
            comprehensive_code=_clean_code(value(row, "comprehensive_code")),
            dangerous_name=_clean_text(value(row, "dangerous_name")),
            dangerous_code=_clean_code(value(row, "dangerous_code")),
            usage_status=_clean_code(value(row, "usage_status")),
            return_date=_clean_text(value(row, "return_date")),
            unique_code=_clean_text(value(row, "unique_code")),
            org_code=_clean_text(value(row, "org_code")),
            zhuang_id=_clean_text(value(row, "zhuang_id")),
            detection_date=_clean_text(value(row, "detection_date")),
        )

    # -- main loop -------------------------------------------------------
    def run(self) -> None:
        started = time.perf_counter()
        for row_no, row in self.reader.rows():
            self._process_row(row_no, row)
            if row_no % 20_000 == 0:
                print(
                    f"[compare_excel_chunking] 已处理 {row_no - 1} 行 "
                    f"({time.perf_counter() - started:.1f}s)",
                    file=sys.stderr,
                )
        self.timing["analysis_seconds"] = round(time.perf_counter() - started, 3)
        self._finalize()

    def _process_row(self, row_no: int, row: Sequence[Any]) -> None:
        ctx = self._context(row_no, row)
        self.rows += 1

        appraisal_slug = (ctx.appraisal_slug or "").lower()
        is_pingfang = "pingfang" in appraisal_slug
        is_shell = (
            is_pingfang
            and not ctx.detection_date
            and not ctx.damage_desc
            and not ctx.conclusion_name
        )
        returned = bool(ctx.return_date)
        status_zero = ctx.usage_status == "0"

        if is_pingfang:
            self.pingfang_rows += 1
            if is_shell:
                self.pingfang_shell += 1
        if status_zero:
            self.status_zero += 1
        if returned:
            self.returned += 1
        if status_zero and returned:
            self.status_zero_and_returned += 1
        if status_zero or returned:
            self.status_zero_or_returned += 1
        if returned and ctx.usage_status == "3":
            self.returned_status3 += 1
            self.samples["returned_but_status3"].add(
                {
                    "row_no": row_no,
                    "id": ctx.row_id,
                    "usage_status": ctx.usage_status,
                    "return_date": ctx.return_date,
                    "conclusion": ctx.conclusion_name,
                }
            )
        if status_zero:
            self.samples["usage_status_zero"].add(
                {
                    "row_no": row_no,
                    "id": ctx.row_id,
                    "usage_status": ctx.usage_status,
                    "return_date": ctx.return_date,
                    "appraisal_slug": ctx.appraisal_slug,
                }
            )

        if ctx.unique_code is None:
            self.unique_code_empty += 1
        if ctx.zhuang_id is None:
            self.zhuang_empty += 1
        if ctx.zhuang_id and ctx.unique_code:
            self.zhuang_to_codes.setdefault(ctx.zhuang_id, set()).add(ctx.unique_code)
            self.code_to_zhuangs.setdefault(ctx.unique_code, set()).add(ctx.zhuang_id)
            self.zhuang_row_counts[ctx.zhuang_id] += 1
            self.code_row_counts[ctx.unique_code] += 1

        cleaned = (
            not is_pingfang
            and not is_shell
            and not status_zero
            and not returned
        )
        if not is_pingfang and ctx.org_code is None:
            self.non_pingfang_org_empty += 1
        if cleaned:
            self.cleaned_rows += 1
            if ctx.org_code is None:
                self.cleaned_org_empty += 1

        # ---- Dimension B -------------------------------------------------
        assignment = assign_tracks(
            project_type=ctx.project_type,
            appraisal_name=ctx.appraisal_name,
            historical_basis=ctx.basis,
            conclusion_name=ctx.conclusion_name,
            conclusion_code=ctx.conclusion_code,
            safety_conclusion_name=ctx.safety_conclusion_name,
            safety_conclusion_code=ctx.safety_conclusion_code,
            mapping_version=MAPPING_VERSION,
        )
        grades_by_track = {}
        for track in assignment.tracks:
            grade = map_grade_for_track(
                track,
                safety_conclusion_name=ctx.safety_conclusion_name,
                safety_conclusion_code=ctx.safety_conclusion_code,
                conclusion_name=ctx.conclusion_name,
                conclusion_code=ctx.conclusion_code,
                basis_raw=ctx.basis,
                appraisal_name=ctx.appraisal_name,
                mapping_version=MAPPING_VERSION,
            )
            grades_by_track[track] = grade
            self.baseline_tracks[track].add(
                TrackProbe(True, grade.status, grade.grade_code, grade.source_column or "")
            )
        baseline_assigned = bool(assignment.tracks)
        baseline_mapped = any(
            grade.status == "mapped" for grade in grades_by_track.values()
        )
        for reason in assignment.assignment_reason.split("; "):
            if reason:
                self.baseline_reasons[reason] += 1

        probes: dict[str, TrackProbe] = {}
        for name, probe_fn in PROPOSED_TRACKS:
            probe = probe_fn(ctx)
            probes[name] = probe
            self.proposed_tracks[name].add(probe)
        proposed_in_scope = any(probe.in_scope for probe in probes.values())
        proposed_mapped = any(probe.status == "mapped" for probe in probes.values())

        pool_names = ["all"]
        if not is_pingfang:
            pool_names.append("non_pingfang")
        if cleaned:
            pool_names.append("cleaned")
        for pool_name in pool_names:
            pool = self.pools[pool_name]
            pool.rows += 1
            if baseline_assigned:
                pool.baseline_assigned += 1
            if baseline_mapped:
                pool.baseline_mapped += 1
            if proposed_in_scope:
                pool.proposed_in_scope += 1
            if proposed_mapped:
                pool.proposed_mapped += 1
            if not proposed_in_scope:
                pool.proposed_uncovered += 1

        key = (
            ctx.appraisal_slug or "(空)",
            ctx.appraisal_name or "(空)",
            (ctx.basis or "(空)")[:80],
        )
        if cleaned:
            if not baseline_assigned:
                self.baseline_uncovered[key] += 1
            if not proposed_in_scope:
                self.proposed_uncovered[key] += 1
                self.samples["unmapped_rows"].add(
                    {
                        "row_no": ctx.row_no,
                        "id": ctx.row_id,
                        "appraisal_slug": ctx.appraisal_slug,
                        "appraisal_name": ctx.appraisal_name,
                        "basis": ctx.basis,
                        "conclusion_name": ctx.conclusion_name,
                        "ad": (ctx.damage_desc or "")[:800],
                        "group": list(key),
                    }
                )
            elif not proposed_mapped:
                self.proposed_in_scope_unmapped[key] += 1

        # ---- Dimension C/D ----------------------------------------------
        if cleaned and ctx.damage_desc:
            self.text_rows += 1
            self._analyze_damage(ctx, key)

        if cleaned and ctx.check_rating:
            self._analyze_ah(ctx)

    # -- Dimension C/D ---------------------------------------------------
    def _analyze_damage(self, ctx: RowContext, key: tuple[str, str, str]) -> None:
        ad = ctx.damage_desc or ""
        clauses = list(extract_rules.clauses(ad))
        templates = [segment for _, segment in clauses if extract_rules.template(segment)]
        slices = [segment.strip() for _, segment in clauses if not extract_rules.template(segment)]
        self.baseline_template_clauses += len(templates)
        self.baseline_slices += len(slices)
        self.baseline_slice_lengths.extend(len(segment) for segment in slices if segment)
        if clauses and len(templates) == len(clauses):
            self.baseline_fully_template_rows += 1

        intercepted, guard_saved, boiler_class, reason = classify_boilerplate(ad)
        if guard_saved:
            self.proposed_guard_saved += 1
            self.samples["boilerplate_guard_saved"].add(
                {
                    "row_no": ctx.row_no,
                    "id": ctx.row_id,
                    "class": boiler_class,
                    "reason": reason,
                    "effective_len": _effective_len(ad),
                    "ad": ad,
                }
            )
        if intercepted:
            self.proposed_intercepted += 1
            self.samples["boilerplate_intercepted"].add(
                {
                    "row_no": ctx.row_no,
                    "id": ctx.row_id,
                    "class": boiler_class,
                    "reason": reason,
                    "ad_len": len(ad),
                    "ad": ad,
                }
            )
        else:
            blocks = split_semantic_blocks(ad)
            self.proposed_blocks += len(blocks)
            block_lengths = [len(block) for block in blocks]
            self.proposed_block_lengths.extend(block_lengths)
            self.proposed_gt450_blocks += sum(1 for length in block_lengths if length > MAX_BLOCK_CHARS)
            self.proposed_lt120_blocks += sum(1 for length in block_lengths if length < MIN_BLOCK_TARGET)
            pointer_blocks = sum(1 for block in blocks if POINTER_RE.search(block))
            title_blocks = sum(1 for block in blocks if TITLE_CITATION_RE.search(block))
            self.proposed_blocks_with_pointer += pointer_blocks
            self.proposed_blocks_with_title += title_blocks
            if pointer_blocks:
                self.proposed_kept_rows_with_pointer += 1
            if len(ad) > MAX_BLOCK_CHARS:
                self.proposed_long_rows += 1
                self.proposed_long_blocks += len(blocks)
                self.proposed_long_lt120 += sum(
                    1 for length in block_lengths if length < MIN_BLOCK_TARGET
                )
                self.samples["long_text_split"].add(
                    {
                        "row_no": ctx.row_no,
                        "id": ctx.row_id,
                        "original_len": len(ad),
                        "block_count": len(blocks),
                        "block_lengths": block_lengths,
                        "original": ad,
                        "blocks": blocks,
                    }
                )

        if has_label_leakage(ad):
            self.ad_leakage_rows += 1
            sample = {
                "source": "AD",
                "row_no": ctx.row_no,
                "id": ctx.row_id,
                "text": ad[:1200],
                "matches": sorted(set(leakage_matches(ad)))[:10],
            }
            self.ad_leakage_sample.add(sample)
            self.samples["label_leakage"].add(sample)

        baseline_findings = extract_rules.findings(ad)
        baseline_zero = not baseline_findings
        extended_hit = bool(EXTENDED_DEFECT_RE.search(ad))
        proposed_zero = baseline_zero and not extended_hit
        if baseline_zero:
            self.baseline_zero_defect += 1
        if proposed_zero:
            self.proposed_zero_defect_all += 1
        if not intercepted:
            self.proposed_kept_rows += 1
            if baseline_zero:
                self.baseline_zero_defect_kept += 1
            if baseline_zero and extended_hit:
                self.extended_gain_rows += 1
            if proposed_zero:
                self.proposed_zero_defect += 1
                self.samples["zero_defect_rows"].add(
                    {
                        "row_no": ctx.row_no,
                        "id": ctx.row_id,
                        "baseline_findings": 0,
                        "extended_hit": False,
                        "ad_len": len(ad),
                        "ad": ad,
                        "group": list(key),
                    }
                )

    def _analyze_ah(self, ctx: RowContext) -> None:
        self.ah_rows += 1
        self.baseline_quant_rows += 1
        quantitative, clean, leaked = extract_quantitative_sentences(ctx.check_rating or "")
        self.ah_quant_sentences += len(quantitative)
        self.ah_leak_sentences += len(leaked)
        self.ah_quant_clean_sentences += len(clean)
        for sentence in leaked:
            self.samples["label_leakage"].add(
                {
                    "source": "AH",
                    "row_no": ctx.row_no,
                    "id": ctx.row_id,
                    "text": sentence,
                    "matches": sorted(set(leakage_matches(sentence)))[:10],
                }
            )
        if clean:
            self.ah_quant_records += 1
            for sentence in clean[:5]:
                self.samples["ah_quantitative_sentences"].add(
                    {
                        "row_no": ctx.row_no,
                        "id": ctx.row_id,
                        "sentence": sentence,
                        "has_leakage": False,
                    }
                )

    # -- finalize --------------------------------------------------------
    def _finalize(self) -> None:
        self.zhuang_multi_code_groups = sum(
            1 for codes in self.zhuang_to_codes.values() if len(codes) > 1
        )
        self.zhuang_multi_code_rows = sum(
            self.zhuang_row_counts[zhuang_id]
            for zhuang_id, codes in self.zhuang_to_codes.items()
            if len(codes) > 1
        )
        self.code_multi_zhuang_groups = sum(
            1 for zhuangs in self.code_to_zhuangs.values() if len(zhuangs) > 1
        )
        self.code_multi_zhuang_rows = sum(
            self.code_row_counts[code]
            for code, zhuangs in self.code_to_zhuangs.items()
            if len(zhuangs) > 1
        )
        self.baseline_slice_lengths.sort()
        self.proposed_block_lengths.sort()

    # -- metrics ---------------------------------------------------------
    def metrics(self, input_path: Path, scale_target: int) -> dict[str, Any]:
        baseline_lengths = _length_summary(self.baseline_slice_lengths)
        proposed_lengths = _length_summary(self.proposed_block_lengths)
        pool_metrics = {
            name: {
                "rows": stats.rows,
                "baseline_assigned": stats.baseline_assigned,
                "baseline_assigned_rate": _percent(stats.baseline_assigned, stats.rows),
                "baseline_mapped": stats.baseline_mapped,
                "baseline_mapped_rate": _percent(stats.baseline_mapped, stats.rows),
                "proposed_in_scope": stats.proposed_in_scope,
                "proposed_in_scope_rate": _percent(stats.proposed_in_scope, stats.rows),
                "proposed_mapped": stats.proposed_mapped,
                "proposed_mapped_rate": _percent(stats.proposed_mapped, stats.rows),
                "proposed_uncovered": stats.proposed_uncovered,
                "proposed_uncovered_rate": _percent(stats.proposed_uncovered, stats.rows),
            }
            for name, stats in self.pools.items()
        }
        dimension_a = {
            "total_rows": self.rows,
            "pingfang_rows": self.pingfang_rows,
            "pingfang_shell_rows": self.pingfang_shell,
            "pingfang_shell_share_of_all": _percent(self.pingfang_shell, self.rows),
            "pingfang_shell_share_of_pingfang": _percent(
                self.pingfang_shell, self.pingfang_rows
            ),
            "usage_status_zero": self.status_zero,
            "return_date_present": self.returned,
            "status_zero_and_returned": self.status_zero_and_returned,
            "status_zero_or_returned": self.status_zero_or_returned,
            "returned_but_status3": self.returned_status3,
            "non_pingfang_rows": self.rows - self.pingfang_rows,
            "non_pingfang_org_empty": self.non_pingfang_org_empty,
            "non_pingfang_org_empty_rate": _percent(
                self.non_pingfang_org_empty, self.rows - self.pingfang_rows
            ),
            "cleaned_rows": self.cleaned_rows,
            "cleaned_org_empty": self.cleaned_org_empty,
            "cleaned_org_empty_rate": _percent(
                self.cleaned_org_empty, self.cleaned_rows
            ),
            "unique_code_empty": self.unique_code_empty,
            "unique_code_empty_rate": _percent(self.unique_code_empty, self.rows),
            "zhuang_id_empty": self.zhuang_empty,
            "zhuang_one_to_many_groups": self.zhuang_multi_code_groups,
            "zhuang_one_to_many_rows": self.zhuang_multi_code_rows,
            "code_many_to_one_groups": self.code_multi_zhuang_groups,
            "code_many_to_one_rows": self.code_multi_zhuang_rows,
        }
        dimension_b = {
            "baseline": {
                "tracks": {
                    name: counters.as_dict()
                    for name, counters in self.baseline_tracks.items()
                },
                "assignment_reasons": dict(self.baseline_reasons.most_common(30)),
                "uncovered_top15": self._top(self.baseline_uncovered, "cleaned"),
            },
            "proposed": {
                "tracks": {
                    name: counters.as_dict()
                    for name, counters in self.proposed_tracks.items()
                },
                "uncovered_top15": self._top(self.proposed_uncovered, "cleaned"),
                "in_scope_unmapped_top15": self._top(
                    self.proposed_in_scope_unmapped, "cleaned"
                ),
            },
            "pools": pool_metrics,
        }
        dimension_c = {
            "text_rows": self.text_rows,
            "baseline": {
                "template_clauses": self.baseline_template_clauses,
                "fully_template_rows": self.baseline_fully_template_rows,
                "total_slices": self.baseline_slices,
                "avg_slices_per_text_row": round(
                    self.baseline_slices / self.text_rows, 2
                )
                if self.text_rows
                else 0.0,
                "lengths": baseline_lengths,
            },
            "proposed": {
                "intercepted_rows": self.proposed_intercepted,
                "intercepted_rate": _percent(self.proposed_intercepted, self.text_rows),
                "guard_saved_rows": self.proposed_guard_saved,
                "total_blocks": self.proposed_blocks,
                "avg_blocks_per_kept_row": round(
                    self.proposed_blocks / self.proposed_kept_rows, 2
                )
                if self.proposed_kept_rows
                else 0.0,
                "long_rows": self.proposed_long_rows,
                "gt450_blocks": self.proposed_gt450_blocks,
                "lt120_blocks": self.proposed_lt120_blocks,
                "lt120_rate": _percent(
                    self.proposed_lt120_blocks, self.proposed_blocks
                ),
                "long_blocks": self.proposed_long_blocks,
                "long_lt120_blocks": self.proposed_long_lt120,
                "long_lt120_rate": _percent(
                    self.proposed_long_lt120, self.proposed_long_blocks
                ),
                "blocks_with_pointer": self.proposed_blocks_with_pointer,
                "blocks_with_pointer_rate": _percent(
                    self.proposed_blocks_with_pointer, self.proposed_blocks
                ),
                "blocks_with_title": self.proposed_blocks_with_title,
                "blocks_with_title_rate": _percent(
                    self.proposed_blocks_with_title, self.proposed_blocks
                ),
                "kept_rows_with_pointer": self.proposed_kept_rows_with_pointer,
                "lengths": proposed_lengths,
            },
            "ad_label_leakage_rows": self.ad_leakage_rows,
            "ad_label_leakage_rate": _percent(self.ad_leakage_rows, self.text_rows),
            "ad_label_leakage_samples": self.ad_leakage_sample.sample(),
            "rule_self_check": rule_self_check(),
        }
        dimension_d = {
            "baseline_zero_defect": self.baseline_zero_defect,
            "baseline_zero_defect_rate": _percent(
                self.baseline_zero_defect, self.text_rows
            ),
            "proposed_kept_rows": self.proposed_kept_rows,
            "baseline_zero_defect_kept": self.baseline_zero_defect_kept,
            "baseline_zero_defect_kept_rate": _percent(
                self.baseline_zero_defect_kept, self.proposed_kept_rows
            ),
            "proposed_zero_defect": self.proposed_zero_defect,
            "proposed_zero_defect_rate": _percent(
                self.proposed_zero_defect, self.proposed_kept_rows
            ),
            "proposed_zero_defect_all": self.proposed_zero_defect_all,
            "proposed_zero_defect_all_rate": _percent(
                self.proposed_zero_defect_all, self.text_rows
            ),
            "extended_vocabulary_gain_rows": self.extended_gain_rows,
            "ah_rows": self.ah_rows,
            "ah_quantitative_records": self.ah_quant_records,
            "ah_quantitative_record_rate": _percent(self.ah_quant_records, self.ah_rows),
            "ah_quantitative_sentences": self.ah_quant_sentences,
            "ah_quantitative_clean_sentences": self.ah_quant_clean_sentences,
            "ah_leakage_sentences": self.ah_leak_sentences,
        }
        baseline_obs = self.baseline_slices
        proposed_obs = self.proposed_blocks
        baseline_quant = self.baseline_quant_rows
        proposed_quant = self.ah_quant_clean_sentences
        baseline_total = self.cleaned_rows + baseline_obs + baseline_quant
        proposed_total = self.cleaned_rows + proposed_obs + proposed_quant
        scales = sorted({self.rows, 40_000, scale_target})
        extrapolation = []
        for scale in scales:
            factor = scale / self.rows if self.rows else 0
            baseline_chunks = {
                "profile": round(self.cleaned_rows * factor),
                "observation": round(baseline_obs * factor),
                "quantitative": round(baseline_quant * factor),
            }
            proposed_chunks = {
                "profile": round(self.cleaned_rows * factor),
                "observation": round(proposed_obs * factor),
                "quantitative": round(proposed_quant * factor),
            }
            baseline_chunks["total"] = sum(baseline_chunks.values())
            proposed_chunks["total"] = sum(proposed_chunks.values())
            extrapolation.append(
                {
                    "rows": scale,
                    "scale_factor": round(factor, 4),
                    "baseline": {
                        **baseline_chunks,
                        **self._memory(baseline_chunks["total"]),
                    },
                    "proposed": {
                        **proposed_chunks,
                        **self._memory(proposed_chunks["total"]),
                    },
                }
            )
        dimension_e = {
            "input_rows": self.rows,
            "halfvec_bytes_per_chunk": HALFVEC_BYTES,
            "hnsw_node_bytes": HNSW_NODE_BYTES,
            "runtime_slack": RUNTIME_SLACK,
            "input_scale": {
                "baseline": {
                    "profile": self.cleaned_rows,
                    "observation": baseline_obs,
                    "quantitative": baseline_quant,
                    "total": baseline_total,
                    **self._memory(baseline_total),
                },
                "proposed": {
                    "profile": self.cleaned_rows,
                    "observation": proposed_obs,
                    "quantitative": proposed_quant,
                    "total": proposed_total,
                    **self._memory(proposed_total),
                },
            },
            "extrapolation": extrapolation,
        }
        return {
            "meta": {
                "input": str(input_path),
                "sheet": self.reader.sheet_name,
                "total_rows": self.rows,
                "analysis_seconds": self.timing.get("analysis_seconds", 0.0),
                "sample_size": SAMPLE_SIZE,
                "mapping_version": MAPPING_VERSION,
                "seed": self.seed,
                "column_contract": {
                    key: {"header": header, "letter": letter}
                    for key, header, letter in COLUMN_SPECS
                },
                "definitions": {
                    "all": "工作簿全部数据行",
                    "non_pingfang": "鉴定类型不含 pingfang 的行",
                    "cleaned": "非平房、非平房空壳、使用状态≠0、退回日期为空",
                    "text_pool": "cleaned 且 AD 非空",
                    "pingfang_shell": "鉴定类型含 pingfang 且 K/AD/AF 全空",
                    "appraisal_slug": "AI 列“鉴定类型”业务 slug（anquan/kangzhen/...），用于平房识别；不是 L 列“房屋鉴定类型”码",
                },
            },
            "dimension_a": dimension_a,
            "dimension_b": dimension_b,
            "dimension_c": dimension_c,
            "dimension_d": dimension_d,
            "dimension_e": dimension_e,
            "audit_samples": {
                key: reservoir.sample() for key, reservoir in self.samples.items()
            },
        }

    def _top(self, counter: Counter, pool: str) -> list[dict[str, Any]]:
        denominator = self.pools[pool].rows
        items = []
        for key, count in counter.most_common(15):
            items.append(
                {
                    "鉴定类型": key[0],
                    "房屋鉴定类型名称": key[1],
                    "依据名称": key[2],
                    "rows": count,
                    "share_of_pool": _percent(count, denominator),
                }
            )
        return items

    @staticmethod
    def _memory(chunks: int) -> dict[str, Any]:
        vector_bytes = chunks * HALFVEC_BYTES
        index_bytes = chunks * HNSW_NODE_BYTES
        total_bytes = int(round((vector_bytes + index_bytes) * RUNTIME_SLACK))
        return {
            "vector_bytes": vector_bytes,
            "index_bytes": index_bytes,
            "total_bytes": total_bytes,
            "vector_gib": round(vector_bytes / 1024**3, 3),
            "index_gib": round(index_bytes / 1024**3, 3),
            "total_gib": round(total_bytes / 1024**3, 3),
        }


# ---------------------------------------------------------------------------
# Report rendering
# ---------------------------------------------------------------------------


def _track_table(
    track_map: dict[str, dict[str, Any]], *, show_production: bool = False
) -> str:
    rows = []
    for name, data in track_map.items():
        labels = ", ".join(
            f"{label}: {count}" for label, count in list(data["labels"].items())[:12]
        )
        row = [
            name,
            data["in_scope"],
            data["mapped"],
            data["unmapped"],
            data["missing"],
            data["conflict"],
            f'{data["mapped_rate"]:.2f}%',
        ]
        if show_production:
            row.append(f'{data["mapping_rate_production"]:.2f}%')
        row.append(labels or "-")
        rows.append(row)
    headers = [
        "轨道",
        "在轨行数",
        "mapped",
        "unmapped",
        "missing",
        "conflict",
        "映射率(在轨)",
    ]
    if show_production:
        headers.append("映射率(生产口径)")
    headers.append("标签分布")
    return _md_table(headers, rows)


def _top_table(items: list[dict[str, Any]]) -> str:
    if not items:
        return "_无_"
    return _md_table(
        ["鉴定类型", "房屋鉴定类型名称", "依据名称", "行数", "占有效池"],
        [
            [
                item["鉴定类型"],
                item["房屋鉴定类型名称"],
                item["依据名称"],
                item["rows"],
                f'{item["share_of_pool"]:.2f}%',
            ]
            for item in items
        ],
    )


def _memory_table(extrapolation: list[dict[str, Any]]) -> str:
    rows = []
    for entry in extrapolation:
        for strategy in ("baseline", "proposed"):
            data = entry[strategy]
            rows.append(
                [
                    f'{entry["rows"]:,}',
                    strategy,
                    data["profile"],
                    data["observation"],
                    data["quantitative"],
                    data["total"],
                    f'{data["vector_gib"]:.2f}',
                    f'{data["index_gib"]:.2f}',
                    f'{data["total_gib"]:.2f}',
                ]
            )
    return _md_table(
        [
            "规模(行)",
            "策略",
            "profile",
            "observation",
            "quantitative",
            "Chunk 总数",
            "裸向量(GiB)",
            "HNSW(GiB)",
            "合计(GiB,×1.15)",
        ],
        rows,
    )


def render_report(metrics: dict[str, Any]) -> str:
    meta = metrics["meta"]
    a = metrics["dimension_a"]
    b = metrics["dimension_b"]
    c = metrics["dimension_c"]
    d = metrics["dimension_d"]
    e = metrics["dimension_e"]
    pools = b["pools"]
    cleaned = pools["cleaned"]

    lines: list[str] = []
    lines.append("# 历史房屋鉴定 Excel 切分与治理策略对比报告")
    lines.append("")
    lines.append(f"- 输入文件：`{meta['input']}`")
    lines.append(f"- 工作表：`{meta['sheet']}`；数据行数：**{meta['total_rows']:,}**")
    lines.append(f"- 分析耗时：**{meta['analysis_seconds']:.2f}s**")
    lines.append(f"- 抽样规模：每类最多 {meta['sample_size']} 条，事件不足时按实际数量（seed={meta['seed']}）")
    lines.append(f"- 评级映射版本：`{meta['mapping_version']}`")
    lines.append("- 本报告为只读诊断，不修改数据库、表结构或现有核心模块。")
    lines.append("")
    lines.append("## 口径与假设")
    lines.append("")
    lines.append("| 口径 | 定义 |")
    lines.append("|---|---|")
    for name, definition in meta["definitions"].items():
        lines.append(f"| `{name}` | {definition} |")
    lines.append("")
    lines.append(
        "状态口径：`in_scope/在轨` = 命中该轨业务上下文；`mapped` = 有唯一可识别标签；"
        "`unmapped` = 在轨但无标签；`missing` = 在轨但结论列全空；"
        "`conflict` = 多标签或跨来源/多分区不一致；`proposed_uncovered` = 未命中任何 Proposed 轨道。"
    )
    lines.append("")
    lines.append(
        "- 数值型编码（如 `108100101100.0`）按整数文本归一后匹配；日期只保留到日，仅用于空值与门禁判断。"
    )
    lines.append("")
    lines.append("**Chunk 口径（用于规模推算）**")
    lines.append("")
    lines.append(
        "- `profile`：每个 cleaned 行 1 条（若线上只为已映射行建索引，可用映射率折算）。"
    )
    lines.append(
        "- Baseline `observation`：`core.extract.rules.clauses` 切句后，剔除 `core.extract.rules.template` 命中的切片，每条保留切片 1 条。"
    )
    lines.append(
        "- Proposed `observation`：先做空壳模板拦截；≤450 字整段保留，>450 字按编号/自然段切分并合并相邻短段（目标 120～450），超长句兜底拆分；每块 1 条。"
    )
    lines.append(
        "- Baseline `quantitative`：AH 非空即整格 1 条（现状未做定量/评级剥离）。"
    )
    lines.append(
        "- Proposed `quantitative`：AH 中命中数值+单位/定量关键词、且不含评级结论词的句子，每句 1 条。"
    )
    lines.append("")
    lines.append("## 维度 A：入库前置清洗门禁与源数据质量")
    lines.append("")
    lines.append(
        _md_table(
            ["指标", "数量", "占比/说明"],
            [
                ["总行数", f"{a['total_rows']:,}", "-"],
                ["平房行（鉴定类型含 pingfang）", f"{a['pingfang_rows']:,}", f"{_percent(a['pingfang_rows'], a['total_rows']):.2f}%"],
                [
                    "平房空壳行（K/AD/AF 全空）",
                    f"{a['pingfang_shell_rows']:,}",
                    f"占全量 {a['pingfang_shell_share_of_all']:.2f}%；占平房 {a['pingfang_shell_share_of_pingfang']:.2f}%",
                ],
                ["使用状态 = 0", f"{a['usage_status_zero']:,}", f"{_percent(a['usage_status_zero'], a['total_rows']):.2f}%"],
                ["退回日期非空", f"{a['return_date_present']:,}", f"{_percent(a['return_date_present'], a['total_rows']):.2f}%"],
                ["状态0 ∩ 退回非空", f"{a['status_zero_and_returned']:,}", "-"],
                ["状态0 ∪ 退回非空", f"{a['status_zero_or_returned']:,}", f"{_percent(a['status_zero_or_returned'], a['total_rows']):.2f}%"],
                ["退回非空但使用状态 = 3", f"{a['returned_but_status3']:,}", "需向业务方核实是否为退回后重提通过"],
                [
                    "非平房机构编码为空",
                    f"{a['non_pingfang_org_empty']:,}",
                    f"占非平房 {a['non_pingfang_org_empty_rate']:.2f}%",
                ],
                [
                    "有效池机构编码为空",
                    f"{a['cleaned_org_empty']:,}",
                    f"占有效池 {a['cleaned_org_empty_rate']:.2f}%",
                ],
                ["唯一标记code 为空", f"{a['unique_code_empty']:,}", f"{a['unique_code_empty_rate']:.2f}%"],
                ["幢id 为空", f"{a['zhuang_id_empty']:,}", "-"],
                [
                    "幢id 一对多（同幢多个 code）",
                    f"{a['zhuang_one_to_many_groups']:,} 组",
                    f"涉及 {a['zhuang_one_to_many_rows']:,} 行（仅计幢id与code均非空的行）",
                ],
                [
                    "code 多对一（多个幢id共用同一 code）",
                    f"{a['code_many_to_one_groups']:,} 组",
                    f"涉及 {a['code_many_to_one_rows']:,} 行（仅计幢id与code均非空的行）",
                ],
            ],
        )
    )
    lines.append("")
    lines.append("## 维度 B：业务分轨与评级映射覆盖率")
    lines.append("")
    lines.append("### B1. Baseline（现行 `core.tracks`）")
    lines.append("")
    lines.append(_track_table(b["baseline"]["tracks"], show_production=True))
    lines.append("")
    lines.append(
        "> 生产口径 = `mapped / (mapped + unmapped + conflict)`，与 "
        "`pipeline/ingest/governor.py` 的 `TrackMappingStats.mapping_rate` 一致；"
        "“在轨”口径的分母包含 `missing`。"
    )
    lines.append("")
    lines.append("### B2. Proposed（脚本内扩展多轨探针，严格轴隔离）")
    lines.append("")
    lines.append(_track_table(b["proposed"]["tracks"]))
    lines.append("")
    lines.append(
        "> 说明：同一行允许多轨并存，各轨道计数不可直接相加；行级去重覆盖率见 B3。"
    )
    lines.append("")
    lines.append(
        "> 说明：Proposed `safety` 独立按 637/50292/55021 或显式安全结论纳入，不依赖 "
        "`assign_tracks`；因此在轨行数高于 Baseline，多出的主要是“引用 637 但 "
        "BH/BL/AF/AE 无安全性结论”的缺失行。"
    )
    lines.append("")
    lines.append(
        "> 说明：`dangerous` 先读 BR，再读 BP 危房码，最后回退 AF/AE 的 `1081001001xx` 危房码或 A/B/C/D 等级；"
        "BR=不适用但 AF/AE 有等级时标 conflict。"
    )
    lines.append("")
    lines.append(
        "> 说明：`comprehensive` 的 18 个冲突是 BK/BM/AF/AH/AG 跨来源或多分区/多单体标签不一致，"
        "属于范围/数据问题；探针要求一行只能有一个 Aeu..Deu 标签。"
    )
    lines.append("")
    lines.append(
        "> 说明：`safety_assessment` 的 in-scope 按 `房屋鉴定类型名称 = 安全评估` 统计；"
        "该类型值混装了 272 维修资金与 930/509 修缮结论，只有少量行含真正的安全评估结论，"
        "因此映射率偏低反映的是业务类型与结论口径混用，而不是探针漏识别。"
    )
    lines.append("")
    lines.append("### B3. 三种口径下的行级覆盖率")
    lines.append("")
    lines.append(
        _md_table(
            ["口径", "行数", "Baseline 已分轨", "Baseline 已映射", "Proposed 在轨", "Proposed 已映射", "Proposed 完全未覆盖"],
            [
                [
                    name,
                    f"{data['rows']:,}",
                    f"{data['baseline_assigned']:,} ({data['baseline_assigned_rate']:.2f}%)",
                    f"{data['baseline_mapped']:,} ({data['baseline_mapped_rate']:.2f}%)",
                    f"{data['proposed_in_scope']:,} ({data['proposed_in_scope_rate']:.2f}%)",
                    f"{data['proposed_mapped']:,} ({data['proposed_mapped_rate']:.2f}%)",
                    f"{data['proposed_uncovered']:,} ({data['proposed_uncovered_rate']:.2f}%)",
                ]
                for name, data in pools.items()
            ],
        )
    )
    lines.append("")
    lines.append("### B4. 有效池中仍完全未覆盖 Top-15（Proposed）")
    lines.append("")
    lines.append(_top_table(b["proposed"]["uncovered_top15"]))
    lines.append("")
    lines.append("### B5. 有效池中在轨但未映射 Top-15（Proposed）")
    lines.append("")
    lines.append(_top_table(b["proposed"]["in_scope_unmapped_top15"]))
    lines.append("")
    lines.append("### B6. 有效池中 Baseline 未分轨 Top-15")
    lines.append("")
    lines.append(_top_table(b["baseline"]["uncovered_top15"]))
    lines.append("")
    lines.append("### B7. Proposed 各轨道未映射/缺失/冲突 Top 原因")
    lines.append("")
    reason_rows = []
    for track, data in b["proposed"]["tracks"].items():
        for reason, count in list(data["reasons"].items())[:5]:
            reason_rows.append([track, reason, count])
    lines.append(
        _md_table(["轨道", "状态与原因", "行数"], reason_rows) if reason_rows else "_无_"
    )
    lines.append("")
    lines.append("## 维度 C：AD 切分粒度、模板过滤与标签泄露")
    lines.append("")
    lines.append("### C1. Baseline vs Proposed 切分指标（text_pool）")
    lines.append("")
    baseline_c = c["baseline"]
    proposed_c = c["proposed"]
    lines.append(
        _md_table(
            ["指标", "Baseline", "Proposed"],
            [
                ["处理行数（AD 非空有效池）", f"{c['text_rows']:,}", f"{c['text_rows']:,}"],
                [
                    "模板/空壳拦截",
                    f"{baseline_c['template_clauses']:,} 条切片；整行全模板 {baseline_c['fully_template_rows']:,} 行",
                    f"{proposed_c['intercepted_rows']:,} 行（{proposed_c['intercepted_rate']:.2f}%）；guard 保留 {proposed_c['guard_saved_rows']:,} 行",
                ],
                ["总切片/块数", f"{baseline_c['total_slices']:,}", f"{proposed_c['total_blocks']:,}"],
                [
                    "平均每条 AD 切片/块数（Baseline=text_pool；Proposed=保留行）",
                    f"{baseline_c['avg_slices_per_text_row']}",
                    f"{proposed_c['avg_blocks_per_kept_row']}",
                ],
                [
                    "字符长度 P10 / P50 / P90 / Max",
                    f"{baseline_c['lengths']['p10']} / {baseline_c['lengths']['p50']} / {baseline_c['lengths']['p90']} / {baseline_c['lengths']['max']}",
                    f"{proposed_c['lengths']['p10']} / {proposed_c['lengths']['p50']} / {proposed_c['lengths']['p90']} / {proposed_c['lengths']['max']}",
                ],
                [
                    "≤10 字碎片率",
                    f"{baseline_c['lengths']['le_10']:,} ({baseline_c['lengths']['le_10_rate']:.2f}%)",
                    f"{proposed_c['lengths']['le_10']:,} ({proposed_c['lengths']['le_10_rate']:.2f}%)",
                ],
                [
                    "≤15 字碎片率",
                    f"{baseline_c['lengths']['le_15']:,} ({baseline_c['lengths']['le_15_rate']:.2f}%)",
                    f"{proposed_c['lengths']['le_15']:,} ({proposed_c['lengths']['le_15_rate']:.2f}%)",
                ],
                [
                    ">450 字块",
                    "-",
                    f"{proposed_c['gt450_blocks']:,}",
                ],
                [
                    "＜120 字块（全部，含原 AD 本身 ≤450 的短行）",
                    "-",
                    f"{proposed_c['lt120_blocks']:,} ({proposed_c['lt120_rate']:.2f}%)",
                ],
                [
                    "＞450 原行分块中 ＜120 字",
                    "-",
                    f"{proposed_c['long_lt120_blocks']:,} / {proposed_c['long_blocks']:,} "
                    f"({proposed_c['long_lt120_rate']:.2f}%)",
                ],
                [
                    "保留块仍含指针句（未剥离，保留原文可追溯）",
                    "-",
                    f"{proposed_c['blocks_with_pointer']:,} ({proposed_c['blocks_with_pointer_rate']:.2f}%)",
                ],
                [
                    "保留块仍含《标准名称》",
                    "-",
                    f"{proposed_c['blocks_with_title']:,} ({proposed_c['blocks_with_title_rate']:.2f}%)",
                ],
                [
                    ">450 字原行被分段",
                    "-",
                    f"{proposed_c['long_rows']:,} 行",
                ],
            ],
        )
    )
    lines.append("")
    lines.append("### C2. 标签泄露审计")
    lines.append("")
    lines.append(
        f"- AD 命中评级/结论词：**{c['ad_label_leakage_rows']:,} 行**（{c['ad_label_leakage_rate']:.2f}%）。"
    )
    retained_fragments = max(
        0,
        d["ah_quantitative_clean_sentences"]
        - (d["ah_quantitative_sentences"] - d["ah_leakage_sentences"]),
    )
    discarded_sentences = max(0, d["ah_leakage_sentences"] - retained_fragments)
    lines.append(
        f"- AH 定量句中命中评级/结论词：**{d['ah_leakage_sentences']:,} 句**；"
        f"评级分句已剥离，其中 {retained_fragments:,} 句保留实测分句、"
        f"{discarded_sentences:,} 句整句丢弃。"
    )
    lines.append("")
    lines.append(
        "> 说明：泄露审计先剥离《标准名称》并排除环境作用等级、抗震设计等级、材料强度等级；"
        "只统计评估/结论标签（如 Bsu、au级、评定为X级、符合维修条件、结论为中修）。"
    )
    lines.append("")
    lines.append(
        "> 说明：指针句/《标准名称》剥离仅用于空壳判定与泄露审计；保留块不删除这些内容，"
        "以保留原文可追溯性，C1 表同时给出残留块数量供上游决定是否二次清洗。"
    )
    lines.append("")
    lines.append(
        "> 说明：Baseline `core.extract.rules.template` 只匹配极短固定串（详见报告/同上/略），"
        "对“详见报告4.1节”类指针文本拦截为 0；Proposed 指针规则正是针对该缺口。"
        "字面 ≤4 字规则会误杀“墙体裂缝”等短真实病害，故增加病害词 guard；"
        "“无损坏”“无情况”等否定短句仍按空壳拦截。"
    )
    lines.append("")
    lines.append("### C3. 空壳规则自检（防误杀回归）")
    lines.append("")
    lines.append(
        _md_table(
            ["样例", "拦截", "guard 保留", "类别", "预期", "结果"],
            [
                [
                    case["text"],
                    "是" if case["intercepted"] else "否",
                    "是" if case["guard_saved"] else "否",
                    case["class"] or "-",
                    f'拦截={case["expected_intercepted"]}, guard={case["expected_guard_saved"]}',
                    "PASS" if case["pass"] else "FAIL",
                ]
                for case in c["rule_self_check"]
            ],
        )
    )
    lines.append("")
    lines.append("## 维度 D：缺陷词表抽空率与 AH 定量补齐")
    lines.append("")
    lines.append(
        _md_table(
            ["指标", "数量", "占比/说明"],
            [
                [
                    "Baseline 非空 AD 抽 0 条缺陷",
                    f"{d['baseline_zero_defect']:,}",
                    f"{d['baseline_zero_defect_rate']:.2f}%（分母 text_pool {c['text_rows']:,}）",
                ],
                [
                    "Baseline（与 Proposed 同口径：保留行）",
                    f"{d['baseline_zero_defect_kept']:,}",
                    f"{d['baseline_zero_defect_kept_rate']:.2f}%（分母保留行 {d['proposed_kept_rows']:,}）",
                ],
                [
                    "Proposed 空壳拦截后仍抽 0 条",
                    f"{d['proposed_zero_defect']:,}",
                    f"{d['proposed_zero_defect_rate']:.2f}%（分母保留行 {d['proposed_kept_rows']:,}）",
                ],
                [
                    "Proposed（不剔除空壳口径）",
                    f"{d['proposed_zero_defect_all']:,}",
                    f"{d['proposed_zero_defect_all_rate']:.2f}%（分母 text_pool）",
                ],
                ["扩展词表新增命中行", f"{d['extended_vocabulary_gain_rows']:,}", "保留行中 Baseline=0 且扩展词命中"],
                ["AH 非空行", f"{d['ah_rows']:,}", "-"],
                [
                    "AH 可剥离出定量句的记录",
                    f"{d['ah_quantitative_records']:,}",
                    f"占 AH 非空 {d['ah_quantitative_record_rate']:.2f}%",
                ],
                ["AH 定量句总数", f"{d['ah_quantitative_sentences']:,}", "-"],
                ["AH 无泄露定量句", f"{d['ah_quantitative_clean_sentences']:,}", "Proposed quantitative 候选"],
            ],
        )
    )
    lines.append("")
    lines.append(
        "> 说明：零抽取率是“词表可识别病害”的下界，不等同于语义上无病害；"
        "未被词表覆盖的拆除、改动、构造缺陷等仍可能出现在样本中。"
    )
    lines.append("")
    lines.append(
        "> 说明：AH 含评级词的句子采用“分句剥离”而不是整句丢弃：删除评级分句，"
        "保留同句其余实测分句；无法保留实测值的整句才丢弃。Cxx/MUxx 材料等级按约定计入定量。"
        "因此 clean 句数可能高于“定量句总数 − 泄露句数”，因为一个含评级句可保留一个实测分句。"
    )
    lines.append("")
    lines.append(
        "> 说明：AH 定量句要求含实测数值+单位（MPa/kN/mm/‰/MU/Cxx 等）或定量表达"
        "（Φ 配筋、@ 间距、× 截面、H/倾斜率、≥/≤ 验算比），并剔除表/图/标准号引用及"
        "评级结论词；因此记录数偏向“可直接索引的实测值”，不是 AH 全部数字句。"
    )
    lines.append("")
    lines.append("## 维度 E：扩量规模与存储/索引推算")
    lines.append("")
    lines.append(f"输入行数 {e['input_rows']:,}；halfvec(1024) = {e['halfvec_bytes_per_chunk']:,} B/条；"
                 f"HNSW 图+元数据按 {e['hnsw_node_bytes']} B/节点估算；总计再乘 {e['runtime_slack']} 运行时余量。")
    lines.append("")
    lines.append(
        "> 推算按输入行数线性外推，未考虑去重、重试、增量更新与 HNSW 删除墓碑；"
        "HNSW 估算为常驻内存量级，不含 PostgreSQL 页缓存、WAL 与副本。"
    )
    lines.append("")
    lines.append(_memory_table(e["extrapolation"]))
    lines.append("")
    lines.append("## 核心结论")
    lines.append("")
    conclusions = []
    conclusions.append(
        f"1. 平房空壳行 {a['pingfang_shell_rows']:,} 条，占全量 {a['pingfang_shell_share_of_all']:.2f}%；若直接入库将产生大量无内容 profile/observation 噪声。"
    )
    conclusions.append(
        f"2. 使用状态=0 共 {a['usage_status_zero']:,} 条，退回日期非空共 {a['return_date_present']:,} 条，"
        f"其中“退回但状态=3”{a['returned_but_status3']:,} 条，需要业务方确认是否为退回后重提通过。"
    )
    conclusions.append(
        f"3. 非平房口径机构编码缺失 {a['non_pingfang_org_empty']:,} 条（{a['non_pingfang_org_empty_rate']:.2f}%）；"
        f"唯一标记code 缺失 {a['unique_code_empty']:,} 条；幢id 一对多 {a['zhuang_one_to_many_groups']:,} 组，扩量后实体归并冲突需前置治理。"
    )
    conclusions.append(
        f"4. 有效池行级映射：Baseline {cleaned['baseline_mapped_rate']:.2f}% → Proposed {cleaned['proposed_mapped_rate']:.2f}%；"
        f"Proposed 完全未覆盖 {cleaned['proposed_uncovered_rate']:.2f}%。"
    )
    conclusions.append(
        f"5. AD 切分：Baseline ≤15 字碎片率 {baseline_c['lengths']['le_15_rate']:.2f}% → Proposed {proposed_c['lengths']['le_15_rate']:.2f}%；"
        f"Proposed 拦截 {proposed_c['intercepted_rows']:,} 行空壳，guard 保留 {proposed_c['guard_saved_rows']:,} 行短真实病害。"
    )
    conclusions.append(
        f"6. 缺陷召回（同一保留行口径）：Baseline 抽空率 {d['baseline_zero_defect_kept_rate']:.2f}% → Proposed {d['proposed_zero_defect_rate']:.2f}%，"
        f"扩展词表新增命中 {d['extended_vocabulary_gain_rows']:,} 行。"
    )
    conclusions.append(
        f"7. 最大推算规模 {e['extrapolation'][-1]['rows']:,} 行时，Proposed 总 Chunk {e['extrapolation'][-1]['proposed']['total']:,} 条，"
        f"裸向量约 {e['extrapolation'][-1]['proposed']['vector_gib']:.2f} GiB、HNSW 约 {e['extrapolation'][-1]['proposed']['index_gib']:.2f} GiB。"
    )
    assessment = b["proposed"]["tracks"]["safety_assessment"]
    conclusions.append(
        f"8. `房屋鉴定类型名称=安全评估` 共 {assessment['in_scope']:,} 行，仅 {assessment['mapped']:,} 行含安全评估结论标签（{assessment['mapped_rate']:.2f}%）；"
        "该类型值混装 272 维修资金与 930/509 修缮结论，建议拆分业务类型字段，避免下游按类型误路由。"
    )
    dangerous = b["proposed"]["tracks"]["dangerous"]
    conclusions.append(
        f"9. 危房轨道：BR/BP 明确不适用已过滤；仍有 {dangerous['missing']:,} 行引用 JGJ 125 但 BR/BP/AF/AE 均无有效危房等级，"
        f"另有 {dangerous['conflict']:,} 行 BR=不适用但 AF/AE 有危房等级，已标 conflict，需业务核实。"
    )
    lines.extend(conclusions)
    lines.append("")
    lines.append("## 附：审计样本")
    lines.append("")
    lines.append("人工核验请打开同目录 `audit_samples.json`，其中包含：")
    lines.append("")
    lines.append("- `boilerplate_intercepted`：Proposed 拦截的空壳模板（验证无误杀）")
    lines.append("- `boilerplate_guard_saved`：字面规则本会拦截、但被病害词 guard 保留的短句")
    lines.append("- `long_text_split`：>450 字分段切块前后对照")
    lines.append(
        "- `unmapped_rows`：完全未落入任何 Proposed 轨道的非平房有效池样本；"
        "`zero_defect_rows`：空壳拦截后仍抽不到词表缺陷的样本；"
        "`ah_quantitative_sentences`：AH 定量实测句"
    )
    lines.append(
        "- `label_leakage`：AD 与 AH 定量句中的评级/结论词泄露样本（按全部事件保留，本次非固定 20 条）"
    )
    lines.append("- `usage_status_zero` / `returned_but_status3`")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="只读对比历史房屋鉴定 Excel 的现行与重构切分策略。"
    )
    parser.add_argument("--input", required=True, help="输入 .xlsx 文件路径")
    parser.add_argument("--output-dir", required=True, help="报告输出目录")
    parser.add_argument(
        "--scale-target",
        type=int,
        default=DEFAULT_SCALE_TARGET,
        help=f"外推目标行数（默认 {DEFAULT_SCALE_TARGET:,}）",
    )
    parser.add_argument(
        "--seed", type=int, default=20261204, help="抽样随机种子（默认 20261204）"
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    input_path = Path(args.input).expanduser().resolve()
    output_dir = Path(args.output_dir).expanduser().resolve()

    if not input_path.exists():
        print(f"[compare_excel_chunking] ERROR: 输入文件不存在: {input_path}", file=sys.stderr)
        return 1
    if not input_path.is_file():
        print(f"[compare_excel_chunking] ERROR: 输入路径不是文件: {input_path}", file=sys.stderr)
        return 1
    if input_path.suffix.lower() not in {".xlsx", ".xlsm", ".xltx"}:
        print(
            f"[compare_excel_chunking] ERROR: 仅支持 .xlsx/.xlsm/.xltx，收到: {input_path.suffix}",
            file=sys.stderr,
        )
        return 1
    if args.scale_target <= 0:
        print("[compare_excel_chunking] ERROR: --scale-target 必须为正整数", file=sys.stderr)
        return 1

    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"[compare_excel_chunking] ERROR: 无法创建输出目录 {output_dir}: {exc}", file=sys.stderr)
        return 1
    if not output_dir.is_dir():
        print(f"[compare_excel_chunking] ERROR: 输出路径不是目录: {output_dir}", file=sys.stderr)
        return 1

    load_started = time.perf_counter()
    try:
        with WorkbookReader(input_path) as reader:
            analyzer = Analyzer(reader, args.seed)
            analyzer.run()
    except CompareError as exc:
        print(f"[compare_excel_chunking] ERROR: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"[compare_excel_chunking] ERROR: 读取失败: {exc}", file=sys.stderr)
        return 1

    elapsed = time.perf_counter() - load_started
    if analyzer.rows == 0:
        print("[compare_excel_chunking] ERROR: 工作簿没有数据行", file=sys.stderr)
        return 1

    metrics = analyzer.metrics(input_path, args.scale_target)
    report = render_report(metrics)
    samples = metrics.pop("audit_samples")
    try:
        (output_dir / "metrics.json").write_text(
            json.dumps(metrics, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (output_dir / "audit_samples.json").write_text(
            json.dumps(samples, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (output_dir / "comparison_report.md").write_text(report + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"[compare_excel_chunking] ERROR: 写入输出失败: {exc}", file=sys.stderr)
        return 1

    print(
        f"[compare_excel_chunking] 完成 rows={analyzer.rows:,} "
        f"elapsed={elapsed:.2f}s output={output_dir}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

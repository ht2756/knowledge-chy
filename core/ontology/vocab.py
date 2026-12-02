"""Canonical part/defect/severity/grade vocabularies and unknown-value normalization."""

from __future__ import annotations

import re
from typing import Any, Literal

from core.tracks.grades import map_grade_for_track

UnknownKind = Literal["unknown", "cannot_measure", "not_applicable"]

# Canonical building parts (ordered for deterministic display/matching)
CANONICAL_PARTS: tuple[str, ...] = (
    "承重墙",
    "外墙",
    "内墙",
    "墙体",
    "墙面",
    "抹灰层",
    "饰面砖",
    "女儿墙",
    "楼板",
    "屋面",
    "屋顶",
    "阳台",
    "楼梯",
    "基础",
    "地基",
    "梁",
    "柱",
    "窗台",
    "散水",
    "地下室",
    "变形缝",
    "屋架",
    "悬挑梁",
    "圈梁",
    "构造柱",
)

PART_ALIASES: dict[str, str] = {
    "外立面": "外墙",
    "外墙面": "外墙",
    "外墙饰面": "饰面砖",
    "外墙砖": "饰面砖",
    "面砖": "饰面砖",
    "墙皮": "抹灰层",
    "外墙抹灰": "抹灰层",
    "主体梁": "梁",
    "主梁": "梁",
    "次梁": "梁",
    "挑梁": "悬挑梁",
    "框架柱": "柱",
    "承重柱": "柱",
    "现浇板": "楼板",
    "预制板": "楼板",
    "屋面板": "屋面",
    "屋面防水": "屋面",
    "楼梯间": "楼梯",
    "地基基础": "基础",
    "室内墙面": "内墙",
    "户内墙面": "内墙",
}

COMMON_PART_SET: frozenset[str] = frozenset(
    {
        "外墙",
        "饰面砖",
        "抹灰层",
        "女儿墙",
        "屋面",
        "屋顶",
        "楼梯",
        "基础",
        "地基",
        "承重墙",
        "梁",
        "柱",
        "悬挑梁",
        "圈梁",
        "构造柱",
        "楼板",
        "屋架",
        "变形缝",
        "散水",
        "地下室",
    }
)

LOAD_BEARING_PART_SET: frozenset[str] = frozenset(
    {
        "承重墙",
        "基础",
        "地基",
        "梁",
        "柱",
        "悬挑梁",
        "楼板",
        "屋架",
        "构造柱",
        "圈梁",
    }
)

# Canonical defect types and alias dictionary
CANONICAL_DEFECTS: tuple[str, ...] = (
    "裂缝",
    "渗漏",
    "剥落",
    "脱落",
    "空鼓",
    "风化",
    "酥碱",
    "碳化",
    "锈蚀",
    "露筋",
    "倾斜",
    "变形",
    "沉降",
    "破损",
    "松动",
    "断裂",
    "异响",
)

DEFECT_ALIASES: dict[str, str] = {
    "裂缝": "裂缝",
    "开裂": "裂缝",
    "裂纹": "裂缝",
    "贯通裂缝": "裂缝",
    "斜裂缝": "裂缝",
    "渗漏": "渗漏",
    "渗水": "渗漏",
    "漏水": "渗漏",
    "返潮": "渗漏",
    "剥落": "剥落",
    "起皮": "剥落",
    "起壳": "剥落",
    "脱落": "脱落",
    "掉块": "脱落",
    "落块": "脱落",
    "掉砖": "脱落",
    "掉皮": "脱落",
    "坠落": "脱落",
    "空鼓": "空鼓",
    "起鼓": "空鼓",
    "鼓胀": "空鼓",
    "风化": "风化",
    "起砂": "风化",
    "酥碱": "酥碱",
    "碳化": "碳化",
    "锈蚀": "锈蚀",
    "露筋": "露筋",
    "倾斜": "倾斜",
    "歪斜": "倾斜",
    "变形": "变形",
    "挠曲": "变形",
    "沉降": "沉降",
    "下沉": "沉降",
    "破损": "破损",
    "损坏": "破损",
    "松动": "松动",
    "断裂": "断裂",
    "折断": "断裂",
    "异响": "异响",
}

CANONICAL_SEVERITIES: tuple[str, ...] = ("轻微", "局部", "多处", "明显", "普遍", "严重")

SEVERITY_ALIASES: dict[str, str] = {
    "轻微": "轻微",
    "细微": "轻微",
    "局部": "局部",
    "个别": "局部",
    "多处": "多处",
    "明显": "明显",
    "显著": "明显",
    "剧烈": "严重",
    "普遍": "普遍",
    "大面积": "普遍",
    "严重": "严重",
}

UNKNOWN_CANONICAL_MAP: dict[str, tuple[UnknownKind, str]] = {
    "不知道": ("unknown", "不知道"),
    "不清楚": ("unknown", "不知道"),
    "未知": ("unknown", "不知道"),
    "不详": ("unknown", "不知道"),
    "无法确认": ("unknown", "不知道"),
    "待核": ("unknown", "不知道"),
    "待查": ("unknown", "不知道"),
    "unknown": ("unknown", "不知道"),
    "unsure": ("unknown", "不知道"),
    "无法现场测得": ("cannot_measure", "无法现场测得"),
    "现场无法测得": ("cannot_measure", "无法现场测得"),
    "无法测量": ("cannot_measure", "无法现场测得"),
    "cannot_measure": ("cannot_measure", "无法现场测得"),
    "不适用": ("not_applicable", "不适用"),
    "na": ("not_applicable", "不适用"),
    "n/a": ("not_applicable", "不适用"),
    "not_applicable": ("not_applicable", "不适用"),
}

UNKNOWN_TOKENS: frozenset[str] = frozenset(UNKNOWN_CANONICAL_MAP.keys())


def _clean_text(raw: Any) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or s.lower() in {"nan", "none", "null", "<none>"}:
        return None
    return s


def normalize_unknown_kind(raw: Any) -> UnknownKind | None:
    """Classify an explicit unknown/unmeasurable/N/A response, or return None if known."""
    if raw is None:
        return "unknown"
    s = str(raw).strip()
    if not s:
        return "unknown"
    low = s.lower()
    if low in {"nan", "none", "null", "<none>"}:
        return "unknown"
    entry = UNKNOWN_CANONICAL_MAP.get(s) or UNKNOWN_CANONICAL_MAP.get(low)
    return entry[0] if entry else None


def is_unknown_value(raw: Any) -> bool:
    """Return True when ``raw`` represents missing, unknown, unmeasurable, or N/A."""
    return normalize_unknown_kind(raw) is not None


def normalize_part(raw: Any) -> str | None:
    """Normalize a building part string to a canonical term, or None if unknown."""
    s = _clean_text(raw)
    if s is None or is_unknown_value(s):
        return None
    if s in CANONICAL_PARTS:
        return s
    if s in PART_ALIASES:
        return PART_ALIASES[s]
    # Substring fallback longest-match across aliases + canonical parts
    for term in sorted(set(CANONICAL_PARTS) | set(PART_ALIASES), key=len, reverse=True):
        if term in s:
            return PART_ALIASES.get(term, term)
    return s


def normalize_defect(raw: Any) -> str | None:
    """Normalize a defect mention to a canonical defect term, or None if unknown."""
    s = _clean_text(raw)
    if s is None or is_unknown_value(s):
        return None
    if s in DEFECT_ALIASES:
        return DEFECT_ALIASES[s]
    for term in sorted(DEFECT_ALIASES, key=len, reverse=True):
        if term in s:
            return DEFECT_ALIASES[term]
    return s


def normalize_severity(raw: Any) -> str | None:
    """Normalize defect severity wording, or None if unknown."""
    s = _clean_text(raw)
    if s is None or is_unknown_value(s):
        return None
    if s in SEVERITY_ALIASES:
        return SEVERITY_ALIASES[s]
    for term in sorted(SEVERITY_ALIASES, key=len, reverse=True):
        if term in s:
            return SEVERITY_ALIASES[term]
    return s


def normalize_grade_label(raw: Any, *, track: str | None = None) -> str | None:
    """Normalize a track grade string/code while returning None on unknown/unmapped."""
    s = _clean_text(raw)
    if s is None or is_unknown_value(s):
        return None
    if track in {"repair_fund", "safety"}:
        res = map_grade_for_track(track, conclusion_name=s, conclusion_code=s)
        if res.status == "mapped":
            return res.grade_code
        if track == "safety":
            res2 = map_grade_for_track(track, safety_conclusion_name=s, safety_conclusion_code=s)
            if res2.status == "mapped":
                return res2.grade_code
        return None
    # Track-agnostic match
    if re.fullmatch(r"[ABCDabcd][suSU]?", s):
        if s.lower().endswith("su"):
            return f"{s[0].upper()}su"
        if s.lower().endswith("u"):
            return f"{s[0]}u"
    if s in {"eligible", "ineligible"}:
        return s
    return None


def is_common_part_name(part: str | None) -> bool | None:
    """Return True if canonical part is common, False if known indoor-private, None if unknown."""
    norm = normalize_part(part)
    if norm is None:
        return None
    if norm in COMMON_PART_SET:
        return True
    if norm in {"内墙", "户内装修", "专有部分"}:
        return False
    return None


def is_load_bearing_part_name(part: str | None) -> bool | None:
    """Return True if canonical part is load-bearing, False if non-structural, None if unknown."""
    norm = normalize_part(part)
    if norm is None:
        return None
    if norm in LOAD_BEARING_PART_SET:
        return True
    if norm in {"抹灰层", "饰面砖", "窗台", "散水", "女儿墙"}:
        return False
    return None


def normalize_answer_value(
    raw_val: Any,
    *,
    question_id: str | None = None,
    preserve_unknown_label: bool = False,
) -> tuple[str, str]:
    """Normalize user fact confirmation into ``(display_value, verify_status)``.

    Compatible with S3 ``normalize_fact_answer`` while supporting
    ``无法现场测得`` and ``不适用`` as distinct unknown statuses when requested.
    """
    if isinstance(raw_val, bool):
        return ("是" if raw_val else "否"), "confirmed"

    val = str(raw_val if raw_val is not None else "").strip()
    low = val.lower()

    unk_kind = normalize_unknown_kind(val)
    if unk_kind is not None:
        if preserve_unknown_label:
            canonical_label = (
                UNKNOWN_CANONICAL_MAP.get(val)
                or UNKNOWN_CANONICAL_MAP.get(low)
                or ("unknown", "不知道")
            )[1]
            return canonical_label, "unknown"
        return "不知道", "unknown"

    if question_id == "q_completion_or_review_record" and val in {
        "有",
        "yes",
        "true",
        "有记录",
        "有（用户自述，未核验原件）",
        "有（用户自述，系统未核验原件）",
    }:
        return "有（用户自述，系统未核验原件）", "confirmed"

    if low in {"yes", "true"}:
        return "是", "confirmed"
    if low in {"no", "false"}:
        return "否", "confirmed"
    return val, "confirmed"

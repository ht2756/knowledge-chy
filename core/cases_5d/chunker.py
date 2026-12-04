"""Deterministic AD/Observation cleaning and defect tagging for 5D cases.

This module is the production port of the validated algorithms in
``pipeline/explore/compare_excel_chunking.py``.  The exploratory script stays
read-only; production code imports these rules from here instead.

The rules serve four purposes:

1. Empty-shell/placeholder interception with a defect-term guard so short real
   findings (``墙体裂缝``) are never discarded by the ``<=4``-character rule.
2. Dual cleaning for observation chunks: ``display_content`` keeps the raw
   block for traceability, while ``content`` strips rating clauses and pointer
   sentences before indexing.
3. Semantic block packing (120-450 characters) with a short-tail rebalance.
4. Polarity-aware, canonical defect tags for AD text and user queries.

Importing this module has no side effects beyond compiling the module-level
regular expressions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterator

from core.extract import rules as extract_rules

# ---------------------------------------------------------------------------
# Block sizes and shared patterns
# ---------------------------------------------------------------------------

MAX_BLOCK_CHARS = 450
MIN_BLOCK_TARGET = 120
MIN_CONTENT_EFFECTIVE_CHARS = 10

# Base vocabulary from ``core.extract.rules`` is re-exported for callers that
# need the exact historical token set.  ``DEFECT_VOCABULARY`` merges it with the
# Beijing-inspection engineering terms below.
DEFECTS: dict[str, str] = dict(extract_rules.DEFECTS)
NEG = extract_rules.NEG
clauses = extract_rules.clauses
template = extract_rules.template
findings = extract_rules.findings

# Placeholder cells that carry no observation content.
PLACEHOLDER_WORDS: set[str] = {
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
POINTER_RE: re.Pattern[str] = re.compile(POINTER_PATTERN)
POINTER_CLAUSE_RE = POINTER_RE
NO_CONTENT_RE: re.Pattern[str] = re.compile(
    r"^(?:(?:本项目|该工程|该项目|本工程)?\s*(?:只做|仅做)(?:结构)?检测"
    r"(?:[，,]?不涉及(?:鉴定|评级))?"
    r"|不涉及鉴定|无该检查项|无现场检查|无损伤情况|无检查项|未检查|无此内容|无内容)"
)
_PARENTHETICAL_POINTER_RE: re.Pattern[str] = re.compile(
    rf"[（(][^（）()]*(?:{POINTER_CLAUSE_RE.pattern})[^（）()]*[）)]"
)
_POINTER_CLAUSE_STRIP_RE: re.Pattern[str] = re.compile(
    rf"(?:{POINTER_CLAUSE_RE.pattern})[^，,。；;！？!?]*[，,。；;]?"
)
DEFINITION_SUFFIX_RE: re.Pattern[str] = re.compile(
    r"(?:对|对于|低于|高于|符合|达到|满足|不符合|不满足|略低于|略高于|要求)\s*[:：]?\s*$"
)
DIRECTORY_TAIL_RE: re.Pattern[str] = re.compile(
    r"(?:情况|核查|检查|检测|评定|分析|内容|结论|概述|说明|项目|结果|记录|测绘|调查"
    r"|抽检|测试|量测|强度|尺寸|厚度|配置|位移|垂直度|材料强度|涂层|损伤|缺陷|外观"
    r"|裂缝|倾斜|沉降|配筋|钢筋|构造|连接|焊缝|质量|防腐|防火|防雷|渗漏|空鼓|老化"
    r"|设备|系统|概况|现状|调查结果|检测结果|检查结果)$"
)
LEADING_NUMBER_RE: re.Pattern[str] = re.compile(
    r"^\s*(?:\d{1,2}[、.．)）]|[一二三四五六七八九十]{1,3}[、.．]|（[一二三四五六七八九十\d]{1,3}）|\([一二三四五六七八九十\d]{1,3}\))\s*"
)
# A segment carrying a narrative/negation predicate is real content, never a
# directory heading, even when it happens to end in a heading-like noun.
DIRECTORY_NARRATIVE_RE: re.Pattern[str] = re.compile(
    r"未见|未发现|未出现|无明显|不存在|经(?:现场)?检查|经检测"
    r"|现场检查(?:发现|表明|显示)"
)
DIRECTORY_INLINE_PUNCT_RE: re.Pattern[str] = re.compile(r"[，,]")
PUNCT_RE: re.Pattern[str] = re.compile(
    r"[\s。；，,.：:;、（）()【】\[\]《》\"'“”‘’!?！？/\\|_\-—–~·]+"
)
TITLE_CITATION_RE: re.Pattern[str] = re.compile(r"《[^》]*》")
SHORT_NEGATION_RE: re.Pattern[str] = re.compile(r"^(?:无|未见|未发现|不存在|没有)")

# ---------------------------------------------------------------------------
# Defect vocabulary
# ---------------------------------------------------------------------------

# Base ``core.extract.rules.DEFECTS`` plus 59 engineering terms that are common
# in Beijing inspection reports but absent from the base list.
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
EXTENDED_DEFECT_RE: re.Pattern[str] = re.compile("|".join(EXTENDED_DEFECTS))

DEFECT_VOCABULARY: dict[str, str] = {**DEFECTS, **EXTENDED_DEFECTS}
DEFECT_GUARD_RE: re.Pattern[str] = re.compile(
    "|".join([*extract_rules.DEFECTS, *EXTENDED_DEFECTS])
)

# ---------------------------------------------------------------------------
# Rating / conclusion label leakage
# ---------------------------------------------------------------------------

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
    re.compile(rf"结论[为是]\s*(?:大修|中修|小修|{GRADE_TOKEN}\s*级)", re.IGNORECASE),
    # Dangerous-house / reliability wording:
    # 危房等级为B级 / 可靠性等级C级 / D级危房.
    re.compile(
        r"(?:危房|危险房屋|可靠性)(?:等级|鉴定等级)?\s*"
        r"(?:为|评为|评定为|均为|结果为|结果)?\s*[ABCD]\s*级",
        re.IGNORECASE,
    ),
    re.compile(r"[ABCD]\s*级\s*危房", re.IGNORECASE),
)

# Era codes from the frozen column contract -> terse Chinese labels.
ERA_LABELS: dict[str, str] = {
    "pre_1980": "1980年前",
    "1980s": "1980年代",
    "1990_2001": "1990-2001",
    "2002_2010": "2002-2010",
    "post_2011": "2011年后",
}

# Polarity cues for ``extract_defect_tags``.  These are deliberately narrower
# than ``core.extract.rules.NEG``: the production tagger must not treat a bare
# ``未`` or ``否认`` as a negation without a clause-level context.
TAG_NEGATION_RE: re.Pattern[str] = re.compile(
    r"没有发现有|未发现有|未见有|未出现有|没有发现存在|未发现存在"
    r"|没有发现|没有出现|未发现|未见|不存在|没有|未出现|未发生"
    r"|无|不能排除|不排除|疑似|可能|不详|待核"
)
TAG_CONTRAST_RE: re.Pattern[str] = re.compile(
    r"但|但是|然而|却|不过|唯独|仅见|仅局部|只是"
)
TAG_CLAUSE_SPLIT_RE: re.Pattern[str] = re.compile(r"[。；;！？!?，,\n]+")
TAG_SUFFIX_UNCERTAIN_RE: re.Pattern[str] = re.compile(
    r"^[\s，,、:：]*(?:不详|待核|未确认|不明确|未确定|不能排除|不排除|疑似|可能|不存在)"
)
TAG_TERM_RE: re.Pattern[str] = re.compile(
    "|".join(sorted(DEFECT_VOCABULARY, key=len, reverse=True))
)


# ---------------------------------------------------------------------------
# Small utilities
# ---------------------------------------------------------------------------


def _strip_punctuation(text: str) -> str:
    return PUNCT_RE.sub("", text or "")


def effective_len(text: str) -> int:
    """Length after removing whitespace and punctuation (the fiche metric)."""
    return len(_strip_punctuation(text))


def _has_defect_term(text: str) -> bool:
    return bool(DEFECT_GUARD_RE.search(text or ""))


def _is_definitional_prefix(prefix: str) -> bool:
    """True when a grade is introduced as a definition/reference, not a result."""
    return bool(DEFINITION_SUFFIX_RE.search(prefix))


# ---------------------------------------------------------------------------
# Rating label audit and dual cleaning
# ---------------------------------------------------------------------------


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
    """The literal label fragments found in ``text`` (titles excluded)."""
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


# ---------------------------------------------------------------------------
# Boilerplate classification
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
    # A narrative/negation predicate marks real content even when the segment
    # ends in a heading-like noun (e.g. "未发现…损伤").
    if DIRECTORY_NARRATIVE_RE.search(text):
        return False
    # A long segment with an inline comma is a sentence, not a heading.
    if len(text) > 20 and DIRECTORY_INLINE_PUNCT_RE.search(text):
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


def pointer_residual(text: str) -> str:
    """Public wrapper: remove pointer clauses and directory headings."""
    return _pointer_residual(text)


def classify_boilerplate(text: str) -> tuple[bool, bool, str | None, str]:
    """Return ``(intercepted, guard_saved, class, reason)``.

    The two strategy classes are placeholder (including the <=4-char sub-reason)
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
        if effective_len(residual) < 15:
            if SHORT_NEGATION_RE.match(_strip_punctuation(residual)):
                return True, False, "pointer", "pointer residual is a short negation"
            if _has_defect_term(residual):
                return False, True, "pointer", "pointer residual contains a defect term"
            return True, False, "pointer", "pointer-only content with <15 residual characters"
    return False, False, None, ""


def rule_self_check() -> list[dict[str, Any]]:
    """Deterministic regression cases for the anti-false-kill contract."""
    cases: list[tuple[str, bool, bool]] = [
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
    results: list[dict[str, Any]] = []
    for text, expected_intercept, expected_guard in cases:
        intercepted, guard_saved, boiler_class, _reason = classify_boilerplate(text)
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


# ---------------------------------------------------------------------------
# Semantic block packing
# ---------------------------------------------------------------------------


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
    """Pack text into semantic blocks of 120-450 characters."""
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


# ---------------------------------------------------------------------------
# Header and observations
# ---------------------------------------------------------------------------


def format_floors(value: int | str | None) -> str:
    """Render a floor count for a terse header or prose profile."""
    if value is None:
        return "未知"
    if isinstance(value, float) and value.is_integer():
        text = str(int(value))
    else:
        text = str(value).strip()
    if not text:
        return "未知"
    if re.fullmatch(r"\d+\.0+", text):
        text = text.split(".", 1)[0]
    if text.endswith("层"):
        return text
    return f"{text}层"


def format_build_year(value: int | str | None) -> str:
    """Render a build year as ``1985年`` without inventing a value."""
    if value is None:
        return "未知"
    text = str(value).strip()
    if not text:
        return "未知"
    if text.endswith("年"):
        return text
    if re.fullmatch(r"\d+\.0+", text):
        text = text.split(".", 1)[0]
    return f"{text}年"


def format_era(value: str | None) -> str:
    """Render a frozen era code (``pre_1980`` -> ``1980年前``)."""
    if value is None:
        return "未知"
    text = str(value).strip()
    if not text:
        return "未知"
    return ERA_LABELS.get(text, text)


def _header_part(value: str | None) -> str:
    """Sanitize one header value; rating labels are never allowed in a header."""
    if value is None:
        return "未知"
    text = str(value).replace("﻿", "").strip()
    if not text:
        return "未知"
    cleaned, had_rating = strip_rating_clauses(text)
    cleaned = cleaned.strip()
    if had_rating and not cleaned:
        return "未知"
    if has_label_leakage(cleaned):
        return "未知"
    return cleaned or "未知"


def build_house_header(
    *,
    structure_type: str | None = None,
    floors_count: int | None = None,
    build_year: int | None = None,
    build_year_era: str | None = None,
) -> str:
    """Return a terse ``[结构|层数|建造年代]`` header.

    Unknown parts render as ``未知``; an era code is only used when no explicit
    build year is available.  Rating/conclusion labels are stripped so the six
    dimensions' index bodies never inherit a grade.
    """
    structure = _header_part(structure_type)
    floors = format_floors(floors_count)
    if build_year is not None and str(build_year).strip():
        year = format_build_year(build_year)
    elif build_year_era is not None and str(build_year_era).strip():
        year = format_era(build_year_era)
    else:
        year = "未知"
    return f"[{structure}|{floors}|{year}]"


@dataclass(frozen=True)
class ObservationChunk:
    """One indexable observation plus its untouched source block."""

    block_index: int
    display_content: str
    content: str
    had_rating: bool
    pointer_stripped: bool


def build_observations(
    damage_desc: str | None,
    *,
    structure_type: str | None = None,
    floors_count: int | None = None,
    build_year: int | None = None,
    build_year_era: str | None = None,
) -> list[ObservationChunk]:
    """Turn an ``AD`` cell into cleaned observation chunks.

    ``display_content`` is the original semantic block (traceability);
    ``content`` is the index body after rating-clause and pointer cleaning, with
    a house header prefix.  A block that cleans down to fewer than
    ``MIN_CONTENT_EFFECTIVE_CHARS`` effective characters and carries no defect
    term is dropped.  ``block_index`` stays the index in the original semantic
    split so dropped blocks remain visible as index gaps.
    """
    if damage_desc is None or not damage_desc.strip():
        return []
    intercepted, guard_saved, _, _ = classify_boilerplate(damage_desc)
    if intercepted and not guard_saved:
        return []

    header = build_house_header(
        structure_type=structure_type,
        floors_count=floors_count,
        build_year=build_year,
        build_year_era=build_year_era,
    )
    chunks: list[ObservationChunk] = []
    for block_index, block in enumerate(split_semantic_blocks(damage_desc)):
        cleaned, had_rating = strip_rating_clauses(block)
        before_pointer = cleaned
        cleaned = pointer_residual(cleaned)
        # ``pointer_residual`` re-joins sentences with newlines, which can push a
        # 441-char block just past 450 without adding any content.  The source
        # block was already <= MAX_BLOCK_CHARS, so collapsing those newlines is
        # always enough to keep the index body inside the bound.
        if len(cleaned) > MAX_BLOCK_CHARS:
            compact = cleaned.replace("\n", "")
            if len(compact) <= MAX_BLOCK_CHARS:
                cleaned = compact
        # Punctuation normalization at segment boundaries is not a pointer
        # removal; only a drop in effective content counts.
        pointer_stripped = effective_len(cleaned) < effective_len(before_pointer)
        if not cleaned.strip():
            continue
        if (
            effective_len(cleaned) < MIN_CONTENT_EFFECTIVE_CHARS
            and not _has_defect_term(cleaned)
        ):
            continue
        content = f"{header}\n{cleaned}" if header else cleaned
        chunks.append(
            ObservationChunk(
                block_index=block_index,
                display_content=block,
                content=content,
                had_rating=had_rating,
                pointer_stripped=pointer_stripped,
            )
        )
    return chunks


# ---------------------------------------------------------------------------
# Polarity-aware defect tagging
# ---------------------------------------------------------------------------


def _term_is_negated(clause: str, start: int, end: int) -> bool:
    """Apply the clause-level negation/uncertainty test for one term span."""
    prefix = clause[:start]
    last_cue: re.Match[str] | None = None
    for match in TAG_NEGATION_RE.finditer(prefix):
        last_cue = match
    if last_cue is not None:
        # A contrast cue after the negation flips the clause back to positive:
        # "未见裂缝但存在渗漏" keeps 渗漏 but not 裂缝.
        if not TAG_CONTRAST_RE.search(prefix[last_cue.end():]):
            return True
    suffix = clause[end:]
    if TAG_SUFFIX_UNCERTAIN_RE.match(suffix):
        return True
    return False


def extract_defect_tags(text: str | None) -> list[str]:
    """Return canonical, positive-state defect tags in first-occurrence order.

    Clause punctuation (``。；;！？!?，,\\n``) starts a new polarity scope, so
    ``未见裂缝、无掉块`` yields ``[]`` while
    ``外墙空鼓开裂，存在渗漏`` yields ``['空鼓', '裂缝', '渗漏']``.  The same
    function is used for user queries, so a question such as
    ``我家墙面没有裂缝`` is not tagged as a defect.
    """
    if not text:
        return []
    # A standard title may contain a defect word (e.g. 《房屋裂缝检测标准》);
    # it is a citation, not an observation.
    source = TITLE_CITATION_RE.sub(" ", text)
    tags: list[str] = []
    seen: set[str] = set()
    for clause in TAG_CLAUSE_SPLIT_RE.split(source):
        if not clause:
            continue
        for match in TAG_TERM_RE.finditer(clause):
            if _term_is_negated(clause, match.start(), match.end()):
                continue
            canonical = DEFECT_VOCABULARY.get(match.group(0), match.group(0))
            if canonical and canonical not in seen:
                seen.add(canonical)
                tags.append(canonical)
    return tags


__all__ = [
    "DEFECTS",
    "DEFECT_GUARD_RE",
    "DEFECT_VOCABULARY",
    "DIRECTORY_TAIL_RE",
    "DEFINITION_SUFFIX_RE",
    "ERA_LABELS",
    "EXTENDED_DEFECTS",
    "EXTENDED_DEFECT_RE",
    "LEADING_NUMBER_RE",
    "LEAKAGE_PATTERNS",
    "MAX_BLOCK_CHARS",
    "MIN_BLOCK_TARGET",
    "MIN_CONTENT_EFFECTIVE_CHARS",
    "NEG",
    "NO_CONTENT_RE",
    "ObservationChunk",
    "PLACEHOLDER_WORDS",
    "POINTER_PATTERN",
    "POINTER_RE",
    "PUNCT_RE",
    "TITLE_CITATION_RE",
    "build_house_header",
    "build_observations",
    "clauses",
    "classify_boilerplate",
    "effective_len",
    "extract_defect_tags",
    "findings",
    "format_build_year",
    "format_era",
    "format_floors",
    "has_label_leakage",
    "leakage_matches",
    "leakage_spans",
    "pointer_residual",
    "rule_self_check",
    "split_semantic_blocks",
    "strip_rating_clauses",
    "template",
]

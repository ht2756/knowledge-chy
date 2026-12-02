"""Deterministic attribute normalization and standard-basis splitting.

All functions are pure Python. Raw strings are preserved verbatim; ``None`` or
empty values are kept as ``None`` (compatible/missing during reconciliation).
Standard segments NEVER have ``/T`` auto-added to ``editions_raw``.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Iterable, Sequence

from .models import (
    NormalizedBuildingAttrs,
    StandardMatchResult,
    StandardSegment,
    TrackStandardRuleSeed,
)
from .seeds import (
    BASIS_CODE_MAP,
    STANDARD_ALIAS_SEEDS,
    STANDARD_EDITION_SEEDS,
    TRACK_STANDARD_RULE_SEEDS,
)

# ---------------------------------------------------------------------------
# Structure type normalization
# ---------------------------------------------------------------------------

STRUCTURE_CODE_MAP: dict[str, str] = {
    "100": "木结构",
    "101": "砖木结构",
    "102": "砖混结构",
    "103": "钢筋混凝土结构",
    "104": "钢结构",
    "105": "其他",
}

_STRUCTURE_NAME_ALIASES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"钢筋混凝土|砼|框架|剪力墙|框剪|筒体|板柱"), "钢筋混凝土结构"),
    (re.compile(r"砖混|砌体|混合结构|底框"), "砖混结构"),
    (re.compile(r"砖木"), "砖木结构"),
    (re.compile(r"钢结构|钢架|网架"), "钢结构"),
    (re.compile(r"木结构|纯木"), "木结构"),
    (re.compile(r"^(?:其他|其它)$"), "其他"),
]


def _clean_text(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.lower() in {"nan", "none", "null", "n/a", "<none>"}:
        return None
    return s


def normalize_structure_type(
    raw_name: Any,
    raw_code: Any = None,
) -> tuple[str | None, str | None]:
    """Normalize building structure type while preserving the raw string.

    Returns ``(canonical_structure_type, raw_value)``.
    """
    name_s = _clean_text(raw_name)
    code_s = _clean_text(raw_code)
    raw_out = name_s if name_s is not None else code_s
    if name_s is None and code_s is None:
        return None, None

    if name_s is not None:
        for pat, canonical in _STRUCTURE_NAME_ALIASES:
            if pat.search(name_s):
                return canonical, raw_out
        if name_s in STRUCTURE_CODE_MAP:
            return STRUCTURE_CODE_MAP[name_s], raw_out

    if code_s is not None and code_s in STRUCTURE_CODE_MAP:
        return STRUCTURE_CODE_MAP[code_s], raw_out

    return name_s, raw_out


# ---------------------------------------------------------------------------
# Build year normalization
# ---------------------------------------------------------------------------

_NON_EXACT_YEAR_MARKERS = (
    "年代",
    "世纪",
    "以前",
    "之前",
    "以后",
    "之后",
    "左右",  # wait: '1987年左右' -> ambiguous or exact? Let's check below!
)
_AMBIGUOUS_YEAR_MARKERS = (
    "年代",
    "世纪",
    "以前",
    "之前",
    "以后",
    "之后",
    "不详",
    "未知",
    "详见",
    "见报告",
    "段",
)


def normalize_build_year(raw: Any) -> tuple[int | None, str | None]:
    """Normalize exact 4-digit build year; ambiguous/decade strings stay ``None``.

    Keeping decade/range/multi-year values as ``build_year=None`` while
    preserving ``build_year_raw`` prevents false ``attr_mismatch`` conflicts
    during entity reconciliation (e.g. ``'二十世纪八十年代'`` vs ``'1983'``).
    """
    raw_s = _clean_text(raw)
    if raw_s is None:
        return None, None

    # Numeric Excel float/int
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        iv = int(raw)
        if float(raw) == float(iv) and 1850 <= iv <= 2035:
            return iv, raw_s
        return None, raw_s

    if re.fullmatch(r"\d{4}\.0+", raw_s):
        iv = int(raw_s.split(".", 1)[0])
        return (iv, raw_s) if 1850 <= iv <= 2035 else (None, raw_s)

    if any(m in raw_s for m in _AMBIGUOUS_YEAR_MARKERS):
        return None, raw_s

    # Reject decimals (e.g. floor area accidentally entered like '12426.95')
    if re.search(r"\d+\.\d+", raw_s):
        return None, raw_s

    # Reject floor text accidentally entered in build_year column
    if "层" in raw_s:
        return None, raw_s

    # Extract 4-digit candidate years
    years = [int(y) for y in re.findall(r"(?<!\d)(1[89]\d{2}|20[0-3]\d)(?!\d)", raw_s)]
    unique_years = sorted(set(years))
    if len(unique_years) == 1:
        y = unique_years[0]
        if 1850 <= y <= 2035:
            return y, raw_s
    return None, raw_s


def classify_build_year_era(
    build_year: int | None,
    build_year_raw: str | None = None,
) -> str | None:
    """Bucket build year (or raw decade description) into Tier-1 seismic/safety eras."""
    if build_year is not None:
        if build_year <= 1979:
            return "pre_1980"
        if 1980 <= build_year <= 1989:
            return "1980s"
        if 1990 <= build_year <= 2001:
            return "1990_2001"
        if 2002 <= build_year <= 2010:
            return "2002_2010"
        return "post_2011"

    raw_s = _clean_text(build_year_raw)
    if raw_s is None:
        return None
    if any(k in raw_s for k in ("1949", "五十年代", "50年代", "六十年代", "60年代", "七十年代", "70年代")):
        return "pre_1980"
    if any(k in raw_s for k in ("八十年代", "80年代")):
        return "1980s"
    if any(k in raw_s for k in ("九十年代", "90年代")):
        return "1990_2001"
    if any(k in raw_s for k in ("二十一世纪初", "21世纪初")):
        return "2002_2010"
    return None


# ---------------------------------------------------------------------------
# Floors count normalization
# ---------------------------------------------------------------------------

_CN_NUM_MAP = {
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}


def _parse_cn_or_int(token: str) -> int | None:
    t = token.strip()
    if not t:
        return None
    if t.isdigit():
        return int(t)
    if t == "单":
        return 1
    # Parse Chinese numbers 1..99
    if all(ch in _CN_NUM_MAP for ch in t):
        if len(t) == 1:
            return _CN_NUM_MAP[t]
        if "十" in t:
            parts = t.split("十", 1)
            tens = _CN_NUM_MAP[parts[0]] if parts[0] else 1
            ones = _CN_NUM_MAP[parts[1]] if parts[1] else 0
            return tens * 10 + ones
    return None


_FLOORS_MULTI_BLDG_MARKERS = ("号楼", "#楼", "单体", "主楼", "段", "西区", "大厅", "裙房", "会议中心")
_FLOORS_RANGE_OR_LOCAL_RE = re.compile(r"[~～]|局部\s*[一二两三四五六七八九十\d]+\s*层|部分\s*[一二两三四五六七八九十\d]+\s*层")


def normalize_floors_count(raw: Any) -> tuple[int | None, str | None]:
    """Normalize above-ground floor count while preserving the raw string.

    Ambiguous multi-building/partial-height/underground-only strings return
    ``(None, raw_str)`` so reconciliation never raises false mismatches.
    """
    raw_s = _clean_text(raw)
    if raw_s is None:
        return None, None

    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        iv = int(raw)
        if float(raw) == float(iv) and 1 <= iv <= 150:
            return iv, raw_s
        return None, raw_s

    if re.fullmatch(r"\d+(?:\.0+)?", raw_s):
        iv = int(float(raw_s))
        return (iv, raw_s) if 1 <= iv <= 150 else (None, raw_s)

    if any(k in raw_s for k in ("不详", "未知", "见报告", "详见", "多层", "高层", "平房")):
        return None, raw_s

    if any(m in raw_s for m in _FLOORS_MULTI_BLDG_MARKERS):
        return None, raw_s

    if _FLOORS_RANGE_OR_LOCAL_RE.search(raw_s):
        return None, raw_s

    # Pattern: "地上 X 层" (possibly accompanied by "地下 Y 层" or "无地下室")
    m_above = re.search(r"地上\s*([一二两三四五六七八九十\d]+)\s*层", raw_s)
    if m_above:
        val = _parse_cn_or_int(m_above.group(1))
        return (val, raw_s) if val and 1 <= val <= 150 else (None, raw_s)

    # Pattern: "单层" / "单层房屋" / "单层，无地下室"
    if re.match(r"^单层(?:房屋)?(?:[，,（(].*)?$", raw_s):
        return 1, raw_s

    # Pattern: "22/-2" or "5(-1)" or "7（-2）"
    m_paren = re.match(r"^(\d+)\s*(?:[（(]\s*-\d+\s*[）)]|/-\d+)$", raw_s)
    if m_paren:
        val = int(m_paren.group(1))
        return (val, raw_s) if 1 <= val <= 150 else (None, raw_s)

    # Pattern: "-2/1" or "-3，6层"
    m_neg_lead = re.match(r"^-\d+\s*[/,，]\s*(\d+)\s*层?$", raw_s)
    if m_neg_lead:
        val = int(m_neg_lead.group(1))
        return (val, raw_s) if 1 <= val <= 150 else (None, raw_s)

    # Pattern: "4层" / "四层" / "地上四层" (if no 地下-only)
    if "地下" not in raw_s:
        m_simple = re.match(r"^([一二两三四五六七八九十\d]+)\s*层(?:[，,（(].*)?$", raw_s)
        if m_simple:
            val = _parse_cn_or_int(m_simple.group(1))
            return (val, raw_s) if val and 1 <= val <= 150 else (None, raw_s)

    return None, raw_s


def normalize_building_attrs(
    structure_type_name: Any = None,
    structure_type_code: Any = None,
    build_year_raw: Any = None,
    floors_raw: Any = None,
) -> NormalizedBuildingAttrs:
    """Normalize all Wave-01 building core attributes in one call."""
    st_canon, st_raw = normalize_structure_type(structure_type_name, structure_type_code)
    by_int, by_raw = normalize_build_year(build_year_raw)
    fl_int, fl_raw = normalize_floors_count(floors_raw)
    return NormalizedBuildingAttrs(
        structure_type=st_canon,
        structure_type_raw=st_raw,
        build_year=by_int,
        build_year_raw=by_raw,
        build_year_era=classify_build_year_era(by_int, by_raw),
        floors_count=fl_int,
        floors_raw=fl_raw,
    )


def are_attributes_compatible(
    left: NormalizedBuildingAttrs,
    right: NormalizedBuildingAttrs,
) -> tuple[bool, list[str]]:
    """Check Wave-01 §3.2 core attribute compatibility.

    ``None`` on either side is always treated as compatible/completable.
    Only when both sides are non-``None`` and unequal is a mismatch reported.
    """
    mismatches: list[str] = []
    for field in ("structure_type", "build_year", "floors_count"):
        lv = getattr(left, field)
        rv = getattr(right, field)
        if lv is not None and rv is not None and lv != rv:
            mismatches.append(field)
    return len(mismatches) == 0, mismatches


# ---------------------------------------------------------------------------
# Standard segment splitting & candidate resolution (NEVER auto-adding /T)
# ---------------------------------------------------------------------------

_SPLIT_DELIMS = set(",，;；、\n\r")
_OPEN_BRACKETS = {"《": "》", "（": "）", "(": ")", "【": "】", "[": "]", "〔": "〕"}
_CLOSE_BRACKETS = set(_OPEN_BRACKETS.values())


def _canonical_lookup_key(text: str) -> str:
    """Internal normalization ONLY for dictionary lookup (never persisted as raw)."""
    s = text.strip()
    # Normalize fullwidth ASCII letters/digits/slashes
    trans = str.maketrans(
        "ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ"
        "ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ"
        "０１２３４５６７８９／－：",
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        "abcdefghijklmnopqrstuvwxyz"
        "0123456789/-:",
    )
    s = s.translate(trans)
    s = re.sub(r"\s+", "", s)
    return s.upper()


def _build_lookup_tables() -> tuple[
    dict[str, tuple[str, str | None]],
    dict[str, StandardEditionSeed],
]:
    alias_lookup: dict[str, tuple[str, str | None]] = {}
    for ed in STANDARD_EDITION_SEEDS:
        alias_lookup[_canonical_lookup_key(ed.edition_id)] = (ed.standard_id, ed.edition_id)
    for al in STANDARD_ALIAS_SEEDS:
        alias_lookup[_canonical_lookup_key(al.alias)] = (al.standard_id, al.edition_id)
    edition_map = {ed.edition_id: ed for ed in STANDARD_EDITION_SEEDS}
    return alias_lookup, edition_map


_ALIAS_LOOKUP, _EDITION_MAP = _build_lookup_tables()

# Regex to extract raw standard code token WITHOUT modifying '/T'
_CODE_TOKEN_RE = re.compile(
    r"(?:"
    r"京建发\s*[〔【\[]\s*\d{4}\s*[〕】\]]\s*\d+\s*号"
    r"|京房地修字\s*[〔（(]\s*\d{4}\s*[〕）)]\s*第?\s*\d+\s*号"
    r"|城住字\s*[〔（(]\s*\d{2,4}\s*[〕）)]\s*第?\s*\d+\s*号"
    r"|建设部令第\s*\d+\s*号"
    r"|(?:T\s*/\s*)?(?:DB\s*\d{2}|GB|JGJ|CECS)\s*(?:/\s*[TＴ]?)?\s*\d+(?:\.\d+)?\s*-\s*\d{2,4}"
    r")",
    re.I,
)

_BOOK_TITLE_RE = re.compile(r"《([^》]+)》")
_NOISE_SEGMENTS = {"其他", "其它", "无", "没有", "无鉴定内容", "见报告", "见报告。", "不涉及"}


def _split_outside_brackets(text: str) -> list[str]:
    """Split on comma/semicolon/dunhao/newline ONLY when outside brackets/guillemets."""
    parts: list[str] = []
    buf: list[str] = []
    stack: list[str] = []
    for ch in text:
        if ch in _OPEN_BRACKETS:
            stack.append(_OPEN_BRACKETS[ch])
            buf.append(ch)
        elif ch in _CLOSE_BRACKETS:
            if stack and stack[-1] == ch:
                stack.pop()
            buf.append(ch)
        elif not stack and ch in _SPLIT_DELIMS:
            seg = "".join(buf).strip()
            if seg:
                parts.append(seg)
            buf.clear()
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _split_adjacent_book_titles(segment: str) -> list[str]:
    """Split segments containing multiple ``《...》...`` entries without commas."""
    if segment.count("《") <= 1:
        return [segment]
    # Split right before each subsequent '《' that follows non-empty text
    # e.g. "《标准A》GB50023-2009 《标准B》DB11/637-2015"
    pieces = re.split(r"(?<=[^\s])(?=\s*《)", segment)
    cleaned = [p.strip() for p in pieces if p.strip()]
    return cleaned if cleaned else [segment]


def split_standard_segments(
    raw: str | None,
    *,
    expand_dict_codes: bool = False,
) -> list[str]:
    """Split a standard basis string into verbatim raw segments.

    Preserves original spelling, brackets, spacing, and presence/absence of
    ``/T`` in every returned segment. Never auto-adds ``/T``.
    """
    cleaned = _clean_text(raw)
    if cleaned is None:
        return []

    first_pass = _split_outside_brackets(cleaned)
    segments: list[str] = []
    for seg in first_pass:
        for sub in _split_adjacent_book_titles(seg):
            if expand_dict_codes and sub in BASIS_CODE_MAP:
                segments.append(BASIS_CODE_MAP[sub])
            else:
                segments.append(sub)
    return segments


def _extract_code_and_match(seg: str) -> StandardSegment:
    stripped = seg.strip()
    if stripped in _NOISE_SEGMENTS or stripped.rstrip("。.") in _NOISE_SEGMENTS:
        return StandardSegment(raw_segment=seg, is_other_or_noise=True)

    # Legacy numeric dict code (e.g. "999999" -> DB11/T 637-2024)
    if stripped in BASIS_CODE_MAP:
        if stripped == "9999991":
            return StandardSegment(raw_segment=seg, code_candidate=stripped, is_other_or_noise=True)
        mapped_text = BASIS_CODE_MAP[stripped]
        sub = _extract_code_and_match(mapped_text)
        return StandardSegment(
            raw_segment=seg,  # keep verbatim raw_segment!
            code_candidate=stripped,
            standard_id=sub.standard_id,
            edition_id=sub.edition_id,
            year=sub.year,
            alias_matched=stripped,
        )

    # 1) Try explicit standard code token in the segment (raw token kept verbatim)
    code_match = _CODE_TOKEN_RE.search(stripped)
    code_candidate = code_match.group(0).strip() if code_match else None
    if code_candidate:
        key = _canonical_lookup_key(code_candidate)
        if key in _ALIAS_LOOKUP:
            std_id, ed_id = _ALIAS_LOOKUP[key]
            year = _extract_year(ed_id or code_candidate)
            return StandardSegment(
                raw_segment=seg,
                code_candidate=code_candidate,
                standard_id=std_id,
                edition_id=ed_id,
                year=year,
                alias_matched=code_candidate,
            )
        # Special case: 272号 / 930号 shorthand
        if "272" in code_candidate and "京建发" in code_candidate:
            return StandardSegment(
                raw_segment=seg,
                code_candidate=code_candidate,
                standard_id="JJF_2010_272",
                edition_id="京建发〔2010〕272号",
                year=2010,
                alias_matched=code_candidate,
            )

    # 2) Try matching full title inside 《...》 or segment text
    titles = _BOOK_TITLE_RE.findall(stripped)
    candidates_to_try = titles + [re.sub(r"[《》()（）【】\[\]〔〕等。.\s]", "", stripped)]
    for cand in candidates_to_try:
        key = _canonical_lookup_key(cand)
        if key in _ALIAS_LOOKUP:
            std_id, ed_id = _ALIAS_LOOKUP[key]
            # If segment had an unseeded year code, don't falsely fabricate edition_id
            if code_candidate and ed_id is None:
                ed_id = None
            year = _extract_year(ed_id or code_candidate or "")
            return StandardSegment(
                raw_segment=seg,
                code_candidate=code_candidate,
                standard_id=std_id,
                edition_id=ed_id,
                year=year,
                alias_matched=cand,
            )

    # 3) Fallback substring checks for 272号 / 930号 without full code formatting
    if "272号" in stripped or "北京市住宅专项维修资金使用审核标准" in stripped:
        return StandardSegment(
            raw_segment=seg,
            code_candidate=code_candidate or ("272号" if "272号" in stripped else None),
            standard_id="JJF_2010_272",
            edition_id="京建发〔2010〕272号",
            year=2010,
            alias_matched="272号",
        )
    if "930号" in stripped or "北京市城镇住宅楼房大、中修定案标准" in stripped:
        return StandardSegment(
            raw_segment=seg,
            code_candidate=code_candidate,
            standard_id="JFDXZ_1999_930",
            edition_id="京房地修字〔1999〕第930号",
            year=1999,
            alias_matched="930号",
        )

    return StandardSegment(
        raw_segment=seg,
        code_candidate=code_candidate,
        year=_extract_year(code_candidate or ""),
    )


def _extract_year(text: str) -> int | None:
    m = re.search(r"(19\d{2}|20\d{2})", text)
    if m:
        return int(m.group(1))
    if re.search(r"-99(?!\d)", text):
        return 1999
    if re.search(r"〔84〕", text):
        return 1984
    return None


def _derive_edition_era(editions: list[str], track: str | None) -> str | None:
    """Derive concise edition era label like ``637-2024``, ``637-2015``, ``272-2010``."""
    if not editions:
        return None
    if track == "repair_fund":
        for ed in editions:
            if "272" in ed:
                return "272-2010"
    if track == "safety":
        for ed in editions:
            if "637-2024" in ed:
                return "637-2024"
            if "637-2015" in ed:
                return "637-2015"
            if "637-2009" in ed:
                return "637-2009"
            if "50292-2015" in ed:
                return "50292-2015"
            if "55021-2021" in ed:
                return "55021-2021"
    first = editions[0]
    if "272" in first:
        return "272-2010"
    m = re.search(r"(\d{3,5})-(\d{2,4})", first)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    return first


def resolve_edition_matches_matrix(
    editions: Sequence[str],
    detection_date: date | None,
    track: str | None = None,
    rules: Sequence[TrackStandardRuleSeed] | None = None,
) -> tuple[bool | None, str]:
    """Check whether resolved editions match the verified ``track_standard_rule`` matrix.

    Returns ``None`` whenever:
    - ``detection_date`` is missing (``None``),
    - ``editions`` is empty (no concrete edition could be identified), or
    - no ``review_status == 'verified'`` rule exists for the track/edition
      (missing verifiable basis).
    """
    if detection_date is None:
        return None, "missing_detection_date"
    if not editions:
        return None, "missing_edition"

    active_rules = list(rules) if rules is not None else TRACK_STANDARD_RULE_SEEDS
    track_rules = [r for r in active_rules if track is None or r.track == track]
    verified_rules = [r for r in track_rules if r.review_status == "verified"]

    if not verified_rules:
        return None, "unverified_rule_matrix"

    edition_set = set(editions)
    # Check if any verified rule matches one of the inspection's editions
    matching_ed_rules = [r for r in verified_rules if r.edition_id in edition_set]
    if matching_ed_rules:
        for r in matching_ed_rules:
            end = r.valid_to or date.max
            if r.valid_from <= detection_date <= end:
                return True, f"matched_verified_rule:{r.edition_id}"
        return False, "edition_outside_valid_date_window"

    # Verified rules exist for this track on detection_date, but none match cited editions
    date_rules = [
        r for r in verified_rules if r.valid_from <= detection_date <= (r.valid_to or date.max)
    ]
    if date_rules:
        return False, "edition_not_in_verified_track_matrix"
    return None, "no_verified_rule_covering_detection_date"


def extract_standard_candidates(
    raw: str | None,
    *,
    detection_date: date | None = None,
    track: str | None = None,
    rules: Sequence[TrackStandardRuleSeed] | None = None,
    extra_raw: str | None = None,
) -> StandardMatchResult:
    """Split standard basis text(s), preserve ``editions_raw`` verbatim, and match editions.

    ``extra_raw`` can optionally pass column T (房屋抗震鉴定依据) when merging
    additional basis references; raw segments stay verbatim without ``/T`` rewrite.
    """
    raw_segments = split_standard_segments(raw)
    if extra_raw:
        for seg in split_standard_segments(extra_raw):
            if seg not in raw_segments:
                raw_segments.append(seg)

    parsed_segments = [_extract_code_and_match(seg) for seg in raw_segments]
    editions: list[str] = []
    for seg in parsed_segments:
        if seg.edition_id and seg.edition_id not in editions:
            editions.append(seg.edition_id)

    matches_matrix, reason = resolve_edition_matches_matrix(
        editions=editions,
        detection_date=detection_date,
        track=track,
        rules=rules,
    )

    return StandardMatchResult(
        editions_raw=raw_segments,
        editions=editions,
        edition_era=_derive_edition_era(editions, track),
        segments=parsed_segments,
        edition_matches_matrix=matches_matrix,
        match_reason=reason,
    )

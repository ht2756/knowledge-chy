"""Pure-Python multi-standard clause, section, and table citation extractor.

Zero database, web-framework, or network dependencies. Designed to work both
standalone (defaulting to ``core.tracks.seeds``) and in bulk ingestion pipelines
via ``build_standard_matcher(aliases=..., editions=...)``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
import re
from typing import Any

from core.tracks.seeds import get_seed_bundle

# ---------------------------------------------------------------------------
# Public dataclasses
# ---------------------------------------------------------------------------

CITE_KINDS = ("clause", "section", "table")
ATTRIBUTION_STATUSES = ("resolved", "ambiguous", "edition_missing")


@dataclass(frozen=True)
class StandardAnchor:
    """A standard reference span detected in text."""

    start: int
    end: int
    matched_text: str
    standard_id: str | None
    edition_id: str | None
    is_known: bool


@dataclass(frozen=True)
class ClauseCitation:
    """Extracted citation to a standard clause, section, or table."""

    cite_kind: str
    clause_no: str | None
    table_no: str | None
    edition_id: str | None
    standard_id: str | None
    attribution_status: str
    raw_snippet: str
    matched_text: str = ""
    start: int = 0
    end: int = 0


# ---------------------------------------------------------------------------
# Key normalization & alias/edition lookup construction
# ---------------------------------------------------------------------------

# Fullwidth ASCII -> halfwidth + open brackets -> '[', close brackets -> ']'
_BRACKET_TRANS = str.maketrans(
    "ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ"
    "ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ"
    "０１２３４５６７８９／－：．【〔（(［】〕）)］",
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "abcdefghijklmnopqrstuvwxyz"
    "0123456789/-:.[[[[[]]]]]",
)
_NOISE_TITLES = frozenset({"其他", "其它", "无", "没有", "无鉴定内容", "见报告", "不涉及"})
_STANDARD_TITLE_SUFFIX_RE = re.compile(
    r"(?:标准|规范|规程|导则|通则|办法|规定|条例|要点|细则|指南)"
    r"(?:\s*[（(\[][^）)\]\n]{1,20}[）)\]])?$"
)
_YEAR_SUFFIX_RE = re.compile(r"-(?:19\d{2}|20\d{2}|\d{2})$")
_DOC_NO_DI_RE = re.compile(r"\]第(\d+号)$")


def normalize_standard_key(text: str) -> str:
    """Normalize a standard code, doc number, or title for dictionary lookup.

    Preserves ``/T`` presence/absence (never auto-adds ``/T``).
    """
    s = (text or "").strip().translate(_BRACKET_TRANS)
    s = re.sub(r"\s+", "", s)
    return s.upper()


def _extract_alias_tuple(rec: Any) -> tuple[str, str | None, str | None] | None:
    if rec is None:
        return None
    if isinstance(rec, Mapping):
        alias = rec.get("alias")
        std_id = rec.get("standard_id")
        ed_id = rec.get("edition_id")
    elif isinstance(rec, tuple) and len(rec) >= 3:
        alias, std_id, ed_id = rec[0], rec[1], rec[2]
    else:
        alias = getattr(rec, "alias", None)
        std_id = getattr(rec, "standard_id", None)
        ed_id = getattr(rec, "edition_id", None)
    if not alias:
        return None
    return str(alias).strip(), (str(std_id) if std_id else None), (str(ed_id) if ed_id else None)


def _extract_edition_tuple(rec: Any) -> tuple[str, str | None] | None:
    if rec is None:
        return None
    if isinstance(rec, str):
        return rec.strip(), None
    if isinstance(rec, Mapping):
        ed_id = rec.get("edition_id")
        std_id = rec.get("standard_id")
    elif isinstance(rec, tuple) and len(rec) >= 2:
        ed_id, std_id = rec[0], rec[1]
    else:
        ed_id = getattr(rec, "edition_id", None)
        std_id = getattr(rec, "standard_id", None)
    if not ed_id:
        return None
    return str(ed_id).strip(), (str(std_id) if std_id else None)


def build_alias_lookup(
    aliases: Iterable[Any] | None = None,
    editions: Iterable[Any] | None = None,
) -> tuple[dict[str, tuple[str | None, str | None]], dict[str, str], dict[str, list[str]]]:
    """Build normalized alias lookup maps from caller-supplied records.

    Returns ``(exact_lookup, edition_to_standard, standard_to_editions)``.
    """
    exact_lookup: dict[str, tuple[str | None, str | None]] = {}
    edition_to_standard: dict[str, str] = {}
    standard_to_editions: dict[str, list[str]] = {}

    if editions is not None:
        for rec in editions:
            parsed = _extract_edition_tuple(rec)
            if not parsed:
                continue
            ed_id, std_id = parsed
            if std_id:
                edition_to_standard[ed_id] = std_id
                eds = standard_to_editions.setdefault(std_id, [])
                if ed_id not in eds:
                    eds.append(ed_id)
            key = normalize_standard_key(ed_id)
            if key:
                exact_lookup.setdefault(key, (std_id, ed_id))

    if aliases is not None:
        for rec in aliases:
            parsed = _extract_alias_tuple(rec)
            if not parsed:
                continue
            alias_str, std_id, ed_id = parsed
            if not alias_str or alias_str in _NOISE_TITLES:
                continue
            if ed_id and std_id:
                edition_to_standard.setdefault(ed_id, std_id)
                eds = standard_to_editions.setdefault(std_id, [])
                if ed_id not in eds:
                    eds.append(ed_id)
            key = normalize_standard_key(alias_str)
            if not key:
                continue
            # Prefer edition-specific mapping over edition_id=None
            prev = exact_lookup.get(key)
            if prev is None or (prev[1] is None and ed_id is not None):
                exact_lookup[key] = (std_id, ed_id)
            # Also register doc-number without '第' (e.g. 京房地修字[1999]930号)
            key_no_di = _DOC_NO_DI_RE.sub(r"]\1", key)
            if key_no_di != key:
                prev2 = exact_lookup.get(key_no_di)
                if prev2 is None or (prev2[1] is None and ed_id is not None):
                    exact_lookup[key_no_di] = (std_id, ed_id)

    return exact_lookup, edition_to_standard, standard_to_editions


# ---------------------------------------------------------------------------
# Regexes for standard anchors and masking
# ---------------------------------------------------------------------------

_ENG_CODE_RE = re.compile(
    r"(?<![A-Za-z0-9])"
    r"(?:T\s*/\s*)?"
    r"(?:DB\s*\d{2}|GBJ|GB|JGJ|CECS|JG|CJJ|DL|SL|YB|JC|SH|SY|NB|TB|MH|QB|GA)"
    r"(?:\s*/\s*[TＴ]?)?"
    r"\s*\d+(?:\.\d+)?"
    r"(?:\s*-\s*(?:19\d{2}|20\d{2}|\d{2}))?"
    r"(?![A-Za-z0-9.\-])",
    re.I,
)

# Generic unseeded/foreign standard codes to protect against misparsing e.g. ISO 9001.1-2015
_GENERIC_STD_CODE_RE = re.compile(
    r"(?<![A-Za-z0-9])"
    r"(?:(?:T\s*/\s*)?(?:DB\s*\d{2}|GBJ|GB|JGJ|CECS|JG|CJJ|DL|SL|YB|JC|SH|SY|NB|TB|MH|QB|GA|ISO|ASTM|EN)"
    r"(?:\s*/\s*[TＴ]?)?\s*\d+(?:\.\d+)*(?:\s*-\s*(?:19\d{2}|20\d{2}|\d{2}))?)"
    r"(?![A-Za-z0-9.\-])",
    re.I,
)

_DOC_CODE_RE = re.compile(
    r"京建发\s*[〔\[【（(]\s*\d{4}\s*[〕\]】）)]\s*\d+\s*号"
    r"|京房地?修字\s*[〔\[【（(]\s*\d{4}\s*[〕\]】）)]\s*第?\s*\d+\s*号"
    r"|城住字\s*[〔\[【（(]\s*\d{2,4}\s*[〕\]】）)]\s*第?\s*\d+\s*号"
    r"|建(?:村|质质?)函\s*[〔\[【（(]\s*\d{4}\s*[〕\]】）)]\s*\d+\s*号"
    r"|(?:中华人民共和国)?(?:建设部|北京市人民政府)令第\s*\d+\s*号"
    r"|[〔\[【]\s*(?:1999|2010|2011|1994|2015|2019|84)\s*[〕\]】]\s*第?\s*(?:272|930|316|495|678|200|70)\s*号"
    r"|(?<![\d路街巷里区村])(?:272|930)\s*号(?!(?:楼|院|门|室|单元|幢|栋|住宅|房屋|公寓))",
)

_BOOK_TITLE_RE = re.compile(r"《([^》\n]{2,60})》|<<([^>\n]{2,60})>>")

_REPORT_REF_RE = re.compile(
    r"(?:(?:本|原|检测|鉴定|上述)?报告(?:\s*正文)?|(?:见|详见)\s*正文)"
    r"(?:\s*(?:中|的)?\s*(?:第?\s*\d+(?:\.\d+)*\s*[章节]|第\s*[一二三四五六七八九十]+\s*[章节]))?"
    r"(?:\s*(?:中|的|和|及|、|，|\s)*"
    r"表\s*[A-Za-z]?\d+(?:[.\-]\d+)*"
    r"(?:\s*[~～\-—至]\s*表?\s*[A-Za-z]?\d+(?:[.\-]\d+)*)?"
    r"(?:\s*[、和及与]\s*表\s*[A-Za-z]?\d+(?:[.\-]\d+)*)*)?",
)

_DATE_RE = re.compile(
    r"(?<!\d)(?:19|20)\d{2}(?:\s*[./-]\s*\d{1,2}(?:\s*[./-]\s*\d{1,2})?|\s*年\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?)"
)
_VERSION_RE = re.compile(r"(?<![A-Za-z0-9])[Vv]\d+(?:\.\d+)+")
_DIM_MULT_RE = re.compile(r"\d+(?:\.\d+)?\s*[×*]\s*\d+(?:\.\d+)?")
_SENTENCE_SPLIT_RE = re.compile(r"[。；;！？!?\r\n]+")


class StandardMatcher:
    """Compiled multi-standard anchor detector and edition resolver."""

    def __init__(
        self,
        exact_lookup: dict[str, tuple[str | None, str | None]],
        edition_to_standard: dict[str, str],
        standard_to_editions: dict[str, list[str]],
    ) -> None:
        self.exact_lookup = exact_lookup
        self.edition_to_standard = edition_to_standard
        self.standard_to_editions = standard_to_editions

        # Build yearless code map (e.g. 'GB50023' -> 'GB50023', 'DB11/T637' -> 'DB11_637')
        self.yearless_code_to_std: dict[str, str] = {}
        yearless_conflicts: set[str] = set()
        for ed_id, std_id in edition_to_standard.items():
            key = normalize_standard_key(ed_id)
            stripped = _YEAR_SUFFIX_RE.sub("", key)
            if stripped != key:
                prev = self.yearless_code_to_std.get(stripped)
                if prev is None and stripped not in yearless_conflicts:
                    self.yearless_code_to_std[stripped] = std_id
                elif prev != std_id:
                    yearless_conflicts.add(stripped)
                    self.yearless_code_to_std.pop(stripped, None)

        # Build regex for unbracketed plain-text standard titles (without 《》).
        # Guard against short/generic nouns in excel_names (e.g. "建筑幕墙", "民用可标", "住宅设计"):
        # require len >= 7 and an explicit standard document suffix.
        plain_titles: list[str] = []
        for key in exact_lookup:
            if len(key) < 7 or key.isdigit():
                continue
            if (
                re.search(r"[\u4e00-\u9fff]", key)
                and _STANDARD_TITLE_SUFFIX_RE.search(key)
                and not re.search(r"(?:号|令)$", key)
            ):
                plain_titles.append(key)
        plain_titles = sorted(set(plain_titles), key=len, reverse=True)
        self._plain_title_re: re.Pattern[str] | None = (
            re.compile("|".join(re.escape(t) for t in plain_titles)) if plain_titles else None
        )

    def lookup_code(self, code_text: str) -> tuple[str | None, str | None, bool, bool]:
        """Look up an explicit code/doc token.

        Returns ``(standard_id, edition_id, is_known, has_explicit_year)``.
        """
        key = normalize_standard_key(code_text)
        has_year = bool(_YEAR_SUFFIX_RE.search(key))
        hit = self.exact_lookup.get(key)
        if hit is not None:
            return hit[0], hit[1], True, has_year

        # Safe T/CECS <-> CECS fallback (never touches GB/DB/JGJ /T!)
        if key.startswith("T/CECS"):
            alt = self.exact_lookup.get(key[2:])
            if alt is not None:
                return alt[0], alt[1], True, has_year
        elif key.startswith("CECS"):
            alt = self.exact_lookup.get("T/" + key)
            if alt is not None:
                return alt[0], alt[1], True, has_year

        # Yearless engineering code (e.g. GB50023, DB11/T637)
        if not has_year and key in self.yearless_code_to_std:
            return self.yearless_code_to_std[key], None, True, False

        # Doc number shorthand like [1999]第930号 -> look for unique suffix match
        m_doc = re.fullmatch(r"\[(\d{2,4})\](?:第)?(\d+号)", key)
        if m_doc:
            yr, num = m_doc.groups()
            matches: list[tuple[str | None, str | None]] = []
            for k, v in self.exact_lookup.items():
                if f"[{yr}]" in k and (k.endswith(f"]{num}") or k.endswith(f"]第{num}")):
                    matches.append(v)
            unique = set(matches)
            if len(unique) == 1:
                std_id, ed_id = next(iter(unique))
                return std_id, ed_id, True, True

        return None, None, False, has_year

    def lookup_title(self, title_text: str) -> tuple[str | None, str | None, bool]:
        """Look up a standard title (inside 《》 or plain text)."""
        cleaned = re.sub(r"[《》()（）【】\[\]〔〕。.\s]", "", title_text)
        key = normalize_standard_key(cleaned)
        hit = self.exact_lookup.get(key)
        if hit is not None:
            return hit[0], hit[1], True
        # Handle common minor typo: 定案标准 <-> 修订案标准 / 修定案标准
        alt_key = key.replace("修订案", "定案").replace("修定案", "定案")
        if alt_key != key and alt_key in self.exact_lookup:
            hit = self.exact_lookup[alt_key]
            return hit[0], hit[1], True
        return None, None, False

    def find_anchors(self, text: str) -> list[StandardAnchor]:
        """Detect and resolve all standard anchors in ``text``."""
        code_anchors: list[StandardAnchor] = []
        occupied: list[tuple[int, int]] = []

        # 1. Explicit doc numbers (higher specificity than bare numbers)
        for m in _DOC_CODE_RE.finditer(text):
            std_id, ed_id, known, _ = self.lookup_code(m.group(0))
            code_anchors.append(
                StandardAnchor(m.start(), m.end(), m.group(0), std_id, ed_id, known)
            )
            occupied.append((m.start(), m.end()))

        # 2. Engineering standard codes (DB11/T 637-2024, GB 50023-2009, GB50023, etc.)
        for m in _ENG_CODE_RE.finditer(text):
            if _overlaps_any(m.start(), m.end(), occupied):
                continue
            std_id, ed_id, known, _ = self.lookup_code(m.group(0))
            code_anchors.append(
                StandardAnchor(m.start(), m.end(), m.group(0), std_id, ed_id, known)
            )
            occupied.append((m.start(), m.end()))

        # 3. Book titles 《...》 / <<...>>
        title_anchors: list[StandardAnchor] = []
        for m in _BOOK_TITLE_RE.finditer(text):
            if _overlaps_any(m.start(), m.end(), occupied):
                continue
            inner = m.group(1) if m.group(1) is not None else m.group(2)
            std_id, ed_id, known = self.lookup_title(inner)
            if not known:
                # Only treat unknown 《...》 as a missing standard if it looks like a standard
                # or is immediately followed by an explicit standard code.
                after = text[m.end():m.end() + 25]
                has_following_code = bool(
                    re.match(r"\s*[（(\[【]?\s*(?:[A-Z]{2,5}|京|城|建)", after)
                )
                if not _STANDARD_TITLE_SUFFIX_RE.search(inner.strip()) and not has_following_code:
                    continue
            title_anchors.append(
                StandardAnchor(m.start(), m.end(), m.group(0), std_id, ed_id, known)
            )
            occupied.append((m.start(), m.end()))

        # 4. Merge adjacent 《title》 + code OR code + 《title》
        code_anchors.sort(key=lambda a: a.start)
        title_anchors.sort(key=lambda a: a.start)
        used_codes: set[int] = set()
        merged: list[StandardAnchor] = []

        def _combine_title_code(ta: StandardAnchor, ca: StandardAnchor, start_pos: int, end_pos: int) -> StandardAnchor:
            _, _, _, code_has_year = self.lookup_code(ca.matched_text)
            if ca.is_known:
                std_id = ca.standard_id or ta.standard_id
                ed_id = ca.edition_id or ta.edition_id
                known = True
            elif code_has_year:
                # Explicit year/edition code that does not exist in DB -> edition_missing
                std_id, ed_id, known = None, None, False
            else:
                std_id, ed_id, known = ta.standard_id, ta.edition_id, ta.is_known
            return StandardAnchor(start_pos, end_pos, text[start_pos:end_pos], std_id, ed_id, known)

        for ta in title_anchors:
            # Case A: 《title》（code）
            best_ci: int | None = None
            for ci, ca in enumerate(code_anchors):
                if ci in used_codes or ca.start < ta.end:
                    continue
                gap = text[ta.end:ca.start]
                if re.fullmatch(r"\s*[（(\[【]?\s*", gap):
                    best_ci = ci
                break
            if best_ci is not None:
                ca = code_anchors[best_ci]
                used_codes.add(best_ci)
                end_pos = ca.end
                gap = text[ta.end:ca.start]
                if any(ch in gap for ch in "（([【"):
                    m_close = re.match(r"\s*[）)\]】]", text[end_pos:])
                    if m_close:
                        end_pos += m_close.end()
                merged.append(_combine_title_code(ta, ca, ta.start, end_pos))
                continue

            # Case B: code《title》 (e.g. JGJ 102-2003《玻璃幕墙工程技术规范》)
            rev_ci: int | None = None
            for ci, ca in enumerate(code_anchors):
                if ci in used_codes or ca.end > ta.start:
                    continue
                gap = text[ca.end:ta.start]
                if re.fullmatch(r"\s*[（(\[【]?\s*", gap):
                    rev_ci = ci
            if rev_ci is not None:
                ca = code_anchors[rev_ci]
                used_codes.add(rev_ci)
                merged.append(_combine_title_code(ta, ca, ca.start, ta.end))
                continue

            merged.append(ta)

        for ci, ca in enumerate(code_anchors):
            if ci not in used_codes:
                merged.append(ca)

        # 5. Plain-text known Chinese standard names without 《》
        if self._plain_title_re is not None:
            merged_spans = [(a.start, a.end) for a in merged]
            # Normalize uppercase ASCII while keeping identical character positions
            for m in self._plain_title_re.finditer(text.upper()):
                if _overlaps_any(m.start(), m.end(), merged_spans):
                    continue
                std_id, ed_id, known = self.lookup_title(text[m.start():m.end()])
                if known:
                    merged.append(
                        StandardAnchor(
                            m.start(), m.end(), text[m.start():m.end()], std_id, ed_id, True
                        )
                    )
                    merged_spans.append((m.start(), m.end()))

        merged.sort(key=lambda a: a.start)
        return merged


@lru_cache(maxsize=1)
def get_default_standard_matcher() -> StandardMatcher:
    """Cached ``StandardMatcher`` built from ``core.tracks.seeds``."""
    bundle = get_seed_bundle()
    return build_standard_matcher(
        aliases=bundle["standard_aliases"],
        editions=bundle["standard_edition"],
    )


def build_standard_matcher(
    aliases: Iterable[Any] | None = None,
    editions: Iterable[Any] | None = None,
) -> StandardMatcher:
    """Build a ``StandardMatcher`` from passed ``standard_aliases`` & ``standard_edition`` rows.

    When both ``aliases`` and ``editions`` are ``None``, returns the cached matcher
    built from ``core.tracks.seeds``.
    """
    if aliases is None and editions is None:
        return get_default_standard_matcher()
    exact_lookup, ed_to_std, std_to_eds = build_alias_lookup(aliases=aliases, editions=editions)
    return StandardMatcher(exact_lookup, ed_to_std, std_to_eds)


# ---------------------------------------------------------------------------
# Span helpers & anti-false-positive masking
# ---------------------------------------------------------------------------

def _overlaps_any(start: int, end: int, spans: Sequence[tuple[int, int]]) -> bool:
    for s, e in spans:
        if start < e and end > s:
            return True
    return False


def _merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not spans:
        return []
    ordered = sorted(spans)
    merged = [ordered[0]]
    for s, e in ordered[1:]:
        ps, pe = merged[-1]
        if s <= pe:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return merged


def _compute_masked_spans(text: str, anchors: Sequence[StandardAnchor]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = [(a.start, a.end) for a in anchors]
    for pat in (_GENERIC_STD_CODE_RE, _REPORT_REF_RE, _DATE_RE, _VERSION_RE, _DIM_MULT_RE):
        for m in pat.finditer(text):
            spans.append((m.start(), m.end()))
    return _merge_spans(spans)


# ---------------------------------------------------------------------------
# Citation extraction regexes & enumeration expansion
# ---------------------------------------------------------------------------

_UNIT_AFTER_RE = re.compile(
    r"^\s*(?:mm|cm|km|m|kN|MPa|kPa|Pa|kg|g|t|㎡|m²|%|‰|°|度|倍|层|年|月|日|米|毫米|厘米|千牛|兆帕|版|级|轴)"
    r"(?![A-Za-z])",
    re.I,
)
_UNIT_BEFORE_RE = re.compile(r"[±×*+=/<>≤≥Vv]\s*$")

_TABLE_RE = re.compile(
    r"表\s*([A-Za-z]\.\d+(?:[.\-]\d+)*|\d+(?:[.\-]\d+)+)"
)
_SECTION_RE = re.compile(
    r"(?<![A-Za-z0-9.\-])"
    r"(?:第\s*)?(\d{1,2}(?:\.\d{1,3})+(?:\s*[、,，和及与~～\-—至]\s*(?:第\s*)?\d{1,2}(?:\.\d{1,3})+)*)\s*节"
)
_APPENDIX_WITH_NUM_RE = re.compile(
    r"附录\s*[A-Z]\s*(?:的\s*)?(?:第\s*)?"
    r"([A-Z]\.\d+(?:\.\d+)*(?:\s*[、,，和及与~～\-—至]\s*(?:第\s*)?[A-Z]\.\d+(?:\.\d+)*)*)"
    r"\s*(?:[条款])?"
    r"|附录\s*([A-Z]\.\d+(?:\.\d+)*(?:\s*[、,，和及与~～\-—至]\s*[A-Z]\.\d+(?:\.\d+)*)*)\s*(?:[条款])?"
    r"|(?<![A-Za-z0-9.\-])(?:第\s*)?([A-Z]\.\d+(?:\.\d+)+(?:\s*[、,，和及与~～\-—至]\s*(?:第\s*)?[A-Z]\.\d+(?:\.\d+)+)*)\s*[条款]"
)
_APPENDIX_ONLY_RE = re.compile(
    r"附录\s*([A-Z])(?![.\dA-Za-z])"
)
_CLAUSE_TIAO_LIST_RE = re.compile(
    r"(?<![A-Za-z0-9.\-])"
    r"(?:(?:第\s*)?\d{1,2}(?:\.\d{1,3})+(?:\s*(?:条(?:\s*第\s*\d+\s*款|\s*之\s*\d+)?|款))?)"
    r"(?:\s*[、,，和及与~～\-—至]\s*(?:第\s*)?\d{1,2}(?:\.\d{1,3})+(?:\s*(?:条(?:\s*第\s*\d+\s*款|\s*之\s*\d+)?|款))?)*"
    r"\s*(?:条(?:\s*第\s*\d+\s*款|\s*之\s*\d+)?|款)"
)
_CLAUSE_DI_ONLY_RE = re.compile(
    r"(?<![A-Za-z0-9.\-表])"
    r"第\s*\d{1,2}(?:\.\d{1,3})+(?:\s*[、,，和及与~～\-—至]\s*(?:第\s*)?\d{1,2}(?:\.\d{1,3})+)*"
    r"(?!\s*[.\d节年月日条款])"
)
_CLAUSE_CN_RE = re.compile(
    r"第\s*([一二三四五六七八九十百零〇]+)\s*条"
    r"(?:\s*[、,，和及与]\s*(?:第\s*)?([一二三四五六七八九十百零〇]+)\s*条)*"
)
_BARE_DOTTED_RE = re.compile(
    r"(?<![A-Za-z0-9.\-/±×*+])"
    r"(\d{1,2}(?:\.\d{1,3}){1,3}(?:\s*[、和及与~～\-至]\s*\d{1,2}(?:\.\d{1,3}){1,3})*)"
    r"(?![A-Za-z0-9.\-/×*%‰])"
)
_ITEM_TOKEN_RE = re.compile(
    r"([~～\-—至]|[、,，和及与])?\s*(?:第\s*)?([A-Za-z]?\d{1,2}(?:\.\d{1,3})+|[A-Za-z]\.\d+(?:\.\d+)*)"
    r"(\s*(?:条(?:\s*第\s*\d+\s*款|\s*之\s*\d+)?|款))?"
)


def _expand_range(start_no: str, end_no: str) -> list[str]:
    """Expand ``3.2.1``..``3.2.3`` when sharing parent prefix (capped at 20 items)."""
    if "." not in start_no or "." not in end_no:
        return [start_no, end_no]
    sp_prefix, sp_last = start_no.rsplit(".", 1)
    ep_prefix, ep_last = end_no.rsplit(".", 1)
    if sp_prefix == ep_prefix and sp_last.isdigit() and ep_last.isdigit():
        lo, hi = int(sp_last), int(ep_last)
        if 0 <= hi - lo <= 20:
            return [f"{sp_prefix}.{i}" for i in range(lo, hi + 1)]
    return [start_no, end_no]


def _parse_dotted_enumeration(phrase: str, *, require_coherent_di: bool = False) -> list[str]:
    """Extract ordered clause/section numbers from an enumeration or range phrase."""
    tokens = list(_ITEM_TOKEN_RE.finditer(phrase))
    if not tokens:
        return []

    if require_coherent_di:
        # Guard against "1.2，第4.5.1条": if the final item starts with 第 while an
        # earlier item has neither 第 nor 条/款, trim earlier unrelated numbers.
        kept_from = 0
        for idx, tm in enumerate(tokens):
            seg_text = phrase[tm.start():tm.end()]
            has_di = "第" in seg_text
            has_unit = bool(tm.group(3))
            if idx > 0 and has_di and not tokens[idx - 1].group(3) and "第" not in phrase[tokens[idx - 1].start():tokens[idx - 1].end()]:
                kept_from = idx
            elif idx == 0 and not has_di and not has_unit and len(tokens) > 1:
                # Allowed if second token has NO '第' (e.g. "4.5.1、4.5.2条")
                pass
        tokens = tokens[kept_from:]

    result: list[str] = []
    for tm in tokens:
        sep = tm.group(1)
        num = tm.group(2)
        first_seg = num.split(".", 1)[0]
        if first_seg.isdigit() and int(first_seg) == 0:
            continue
        if sep and sep in "~～-—至" and result:
            expanded = _expand_range(result[-1], num)
            for item in expanded[1:]:
                if item not in result:
                    result.append(item)
        else:
            if num not in result:
                result.append(num)
    return result


def _sentence_bounds(text: str) -> list[tuple[int, int]]:
    bounds: list[tuple[int, int]] = []
    pos = 0
    for m in _SENTENCE_SPLIT_RE.finditer(text):
        if m.start() > pos:
            bounds.append((pos, m.start()))
        pos = m.end()
    if pos < len(text):
        bounds.append((pos, len(text)))
    return bounds or [(0, len(text))]


def _find_sentence(pos: int, bounds: Sequence[tuple[int, int]]) -> tuple[int, int]:
    for s, e in bounds:
        if s <= pos <= e:
            return s, e
    return 0, pos


def _make_snippet(text: str, start: int, end: int, sent_start: int, sent_end: int) -> str:
    """Build a concise, deterministic context snippet within the containing sentence."""
    win_start = max(sent_start, start - 24)
    win_end = min(sent_end, end + 16)
    snippet = re.sub(r"\s+", " ", text[win_start:win_end]).strip()
    if not snippet:
        snippet = text[start:end].strip()
    return snippet


def _resolve_anchor_edition(
    anchor: StandardAnchor,
    matcher: StandardMatcher,
    bound_list: list[str],
) -> tuple[str | None, str | None, str]:
    if not anchor.is_known:
        return None, None, "edition_missing"
    if anchor.edition_id is not None:
        std_id = anchor.standard_id or matcher.edition_to_standard.get(anchor.edition_id)
        return anchor.edition_id, std_id, "resolved"
    if anchor.standard_id is not None:
        matching_bound = [
            ed for ed in bound_list if matcher.edition_to_standard.get(ed) == anchor.standard_id
        ]
        if len(matching_bound) == 1:
            return matching_bound[0], anchor.standard_id, "resolved"
        if len(matching_bound) >= 2:
            return None, anchor.standard_id, "ambiguous"
        known_eds = matcher.standard_to_editions.get(anchor.standard_id, [])
        if len(known_eds) == 1:
            return known_eds[0], anchor.standard_id, "resolved"
        if len(known_eds) >= 2:
            return None, anchor.standard_id, "ambiguous"
        return None, anchor.standard_id, "edition_missing"
    return None, None, "edition_missing"


def _attribute_citation(
    cite_start: int,
    cite_end: int,
    sent_anchors: Sequence[StandardAnchor],
    matcher: StandardMatcher,
    bound_list: list[str],
) -> tuple[str | None, str | None, str]:
    """Deterministic edition attribution: same-sentence anchor first, then bound fallback."""
    preceding = [a for a in sent_anchors if a.start < cite_start]
    if preceding:
        nearest = max(preceding, key=lambda a: a.start)
        return _resolve_anchor_edition(nearest, matcher, bound_list)

    trailing = [a for a in sent_anchors if a.start >= cite_end]
    if trailing:
        resolved_trailing = {
            _resolve_anchor_edition(a, matcher, bound_list) for a in trailing
        }
        if len(resolved_trailing) == 1:
            return next(iter(resolved_trailing))

    if len(bound_list) == 1:
        ed = bound_list[0]
        return ed, matcher.edition_to_standard.get(ed), "resolved"
    if len(bound_list) >= 2:
        return None, None, "ambiguous"
    return None, None, "edition_missing"


def extract_clause_citations(
    text: str,
    *,
    matcher: StandardMatcher | None = None,
    aliases: Iterable[Any] | None = None,
    editions: Iterable[Any] | None = None,
    bound_edition_ids: Iterable[str] | None = None,
    deduplicate: bool = True,
) -> list[ClauseCitation]:
    """Extract and attribute standard clause, section, and table citations from text.

    Args:
        text: Input business text cell (or multi-sentence paragraph).
        matcher: Pre-built ``StandardMatcher`` (recommended for batch processing).
        aliases: Optional ``standard_aliases`` rows when ``matcher`` is omitted.
        editions: Optional ``standard_edition`` rows when ``matcher`` is omitted.
        bound_edition_ids: ``edition_id`` values bound to the inspection row.
        deduplicate: When ``True`` (default), deduplicate identical
            ``(edition_id, cite_kind, clause_no, table_no, attribution_status)`` tuples
            within this call, preserving first occurrence order.
    """
    if not text or not str(text).strip():
        return []
    src = str(text)

    if matcher is None:
        matcher = build_standard_matcher(aliases=aliases, editions=editions)

    bound_list: list[str] = []
    if bound_edition_ids:
        for ed in bound_edition_ids:
            if ed and ed not in bound_list:
                bound_list.append(str(ed))

    anchors = matcher.find_anchors(src)
    masked_spans = _compute_masked_spans(src, anchors)
    sentences = _sentence_bounds(src)

    # Raw extracted items: (start, end, cite_kind, clause_no, table_no, matched_text)
    raw_hits: list[tuple[int, int, str, str | None, str | None, str]] = []
    consumed: list[tuple[int, int]] = []

    def _finditer_unblocked(pat: re.Pattern[str]) -> list[re.Match[str]]:
        matches: list[re.Match[str]] = []
        pos = 0
        all_blocked = masked_spans + consumed
        while pos <= len(src):
            m = pat.search(src, pos)
            if m is None:
                break
            overlapping_ends = [ce for cs, ce in all_blocked if m.start() < ce and m.end() > cs]
            if overlapping_ends:
                next_pos = max(max(overlapping_ends), m.start() + 1)
                pos = next_pos
                continue
            matches.append(m)
            pos = max(m.end(), m.start() + 1)
        return matches

    # 1. Tables: 表X.X.X, 表X.X-1, 表A.0.1
    for m in _finditer_unblocked(_TABLE_RE):
        tno = m.group(1).upper() if m.group(1)[0].isalpha() else m.group(1)
        raw_hits.append((m.start(), m.end(), "table", None, tno, m.group(0)))
        consumed.append((m.start(), m.end()))

    # 2. Sections: 第4.5节, 4.5节
    for m in _finditer_unblocked(_SECTION_RE):
        nums = _parse_dotted_enumeration(m.group(1))
        if not nums:
            continue
        for num in nums:
            raw_hits.append((m.start(), m.end(), "section", num, None, m.group(0)))
        consumed.append((m.start(), m.end()))

    # 3. Appendix with clause numbers: 附录A.1.2, 附录A第A.1.2条, A.1.2条
    for m in _finditer_unblocked(_APPENDIX_WITH_NUM_RE):
        group_str = m.group(1) or m.group(2) or m.group(3) or ""
        nums = _parse_dotted_enumeration(group_str)
        if not nums:
            continue
        for num in nums:
            norm = num[0].upper() + num[1:] if num and num[0].isalpha() else num
            raw_hits.append((m.start(), m.end(), "clause", norm, None, m.group(0)))
        consumed.append((m.start(), m.end()))

    # 4. Standalone appendix: 附录A, 附录F (skip if immediately followed by 表A.0.1)
    for m in _finditer_unblocked(_APPENDIX_ONLY_RE):
        after = src[m.end():m.end() + 8]
        if re.match(r"\s*表\s*[A-Za-z]", after):
            continue
        app_name = f"附录{m.group(1).upper()}"
        raw_hits.append((m.start(), m.end(), "clause", app_name, None, m.group(0)))
        consumed.append((m.start(), m.end()))

    # 5. Explicit numeric clauses ending in 条/款 (incl. enumerations & ranges)
    for m in _finditer_unblocked(_CLAUSE_TIAO_LIST_RE):
        nums = _parse_dotted_enumeration(m.group(0), require_coherent_di=True)
        if not nums:
            continue
        for num in nums:
            raw_hits.append((m.start(), m.end(), "clause", num, None, m.group(0)))
        consumed.append((m.start(), m.end()))

    # 6. 第X.X.X without 条 (e.g. 第9.2.5的规定, DB11/T 637-2024第11.2.1)
    for m in _finditer_unblocked(_CLAUSE_DI_ONLY_RE):
        if _UNIT_AFTER_RE.match(src[m.end():m.end() + 8]):
            continue
        nums = _parse_dotted_enumeration(m.group(0))
        if not nums:
            continue
        for num in nums:
            raw_hits.append((m.start(), m.end(), "clause", num, None, m.group(0)))
        consumed.append((m.start(), m.end()))

    # 7. Chinese numeral clauses (e.g. 第四条, 第十七条, 第十五条、十六条)
    for m in _finditer_unblocked(_CLAUSE_CN_RE):
        if re.match(r"\s*(?:裂缝|裂纹|钢筋)", src[m.end():m.end() + 6]):
            continue
        items = re.findall(r"(?:第\s*)?([一二三四五六七八九十百零〇]+)\s*条", m.group(0))
        for item in items:
            raw_hits.append((m.start(), m.end(), "clause", f"第{item}条", None, m.group(0)))
        if items:
            consumed.append((m.start(), m.end()))

    # 8. Standard-anchored bare dotted clause numbers (e.g. 依据京建发〔2010〕272号4.5.1)
    for m in _finditer_unblocked(_BARE_DOTTED_RE):
        if _UNIT_BEFORE_RE.search(src[max(0, m.start() - 4):m.start()]):
            continue
        if _UNIT_AFTER_RE.match(src[m.end():m.end() + 8]):
            continue
        # Reject interval notation like [15.8，16.5]
        if m.start() > 0 and src[m.start() - 1] in "[【(":
            if re.match(r"\s*[，,]\s*\d", src[m.end():m.end() + 8]):
                continue

        s_start, s_end = _find_sentence(m.start(), sentences)
        preceding = [a for a in anchors if s_start <= a.start and a.end <= m.start()]
        if not preceding:
            continue
        nearest = max(preceding, key=lambda a: a.end)
        gap = src[nearest.end:m.start()]
        is_adjacent = len(gap) <= 15 and bool(re.fullmatch(r"[\s中第的（）()【】\[\]:：，,、]*", gap))

        nums = _parse_dotted_enumeration(m.group(0))
        valid_nums = [
            n for n in nums
            if (is_adjacent or n.count(".") >= 2)
        ]
        if not valid_nums:
            continue
        for num in valid_nums:
            raw_hits.append((m.start(), m.end(), "clause", num, None, m.group(0)))
        consumed.append((m.start(), m.end()))

    # Sort hits by source position and attribute each to an edition
    raw_hits.sort(key=lambda h: (h[0], h[1]))

    results: list[ClauseCitation] = []
    seen_keys: set[tuple[str | None, str, str | None, str | None, str]] = set()

    for start, end, cite_kind, clause_no, table_no, matched_text in raw_hits:
        s_start, s_end = _find_sentence(start, sentences)
        sent_anchors = [a for a in anchors if s_start <= a.start < s_end]
        edition_id, standard_id, attr_status = _attribute_citation(
            start, end, sent_anchors, matcher, bound_list
        )
        dedupe_key = (edition_id, cite_kind, clause_no, table_no, attr_status)
        if deduplicate and dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)
        snippet = _make_snippet(src, start, end, s_start, s_end)
        results.append(
            ClauseCitation(
                cite_kind=cite_kind,
                clause_no=clause_no,
                table_no=table_no,
                edition_id=edition_id,
                standard_id=standard_id,
                attribution_status=attr_status,
                raw_snippet=snippet,
                matched_text=matched_text,
                start=start,
                end=end,
            )
        )

    return results

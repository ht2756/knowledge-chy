"""Strictly isolated eight-axis conclusion mapping for historical inspections.

The same ``AF`` cell can carry grades for three different axes
(``Csu级、Dse级、Deu级``).  Each axis therefore has its own token grammar:

===========  ========================================  ==================
axis         accepted grade family                      never accepts
===========  ========================================  ==================
safety       ``Asu..Dsu``, ``Au..Du``/``au..du``         ``Ase``/``Aeu``
seismic      ``Ase..Dse`` plus 满足/不满足 statement     ``Asu``/``Aeu``
comprehensive ``Aeu..Deu``                              ``Asu``/``Ase``
dangerous    ``A/B/C/D级`` only in a JGJ 125 context     safety labels
repair_fund  eligible / ineligible                         grades
repair_scope 大修 / 中修 / 小修                           grades
safety_assessment 符合/基本符合/不符合安全使用要求         grades
condition_grade 完好房..危险房                            grades
===========  ========================================  ==================

Two outcomes are deliberately *not* softened:

* two different labels for the same axis in one cell (or across ``BH``/``AF``)
  become ``status='conflict'`` and never enter the vote;
* an axis with no conclusion columns at all is ``missing``, not ``unmapped``.

Edition freshness is resolved from the same seed catalogue as
``core.tracks``.  The seismic axis parses ``H ∪ T`` (安全依据名称 ∪ 抗震依据);
all other axes parse the safety-basis column.  Missing evidence yields
``edition_freshness='unknown'`` instead of silently counting as legacy.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Iterable, Sequence

from core.tracks.grades import (
    REPAIR_FUND_CODE_MAP,
    SAFETY_AE_CODE_MAP,
    SAFETY_BH_BL_CODE_MAP,
)
from core.tracks.normalize import extract_standard_candidates
from core.tracks.seeds import STANDARD_EDITION_SEEDS

# ---------------------------------------------------------------------------
# Contract constants
# ---------------------------------------------------------------------------

AXES: tuple[str, ...] = (
    "safety",
    "seismic",
    "comprehensive",
    "dangerous",
    "repair_fund",
    "repair_scope",
    "safety_assessment",
    "condition_grade",
)

CONCLUSION_STATUSES: tuple[str, ...] = ("mapped", "unmapped", "missing", "conflict")
FRESHNESS_VALUES: tuple[str, ...] = ("current", "legacy", "unknown")

CURRENT = "current"
LEGACY = "legacy"
UNKNOWN = "unknown"

# Retrieval-time sufficiency threshold and full-library thickness warning line.
# They are intentionally different numbers: 5 answers "can this edition support a
# probabilistic main call for this query?"; 30 answers "is the whole library thick
# enough that the distribution is not noise?".
MIN_NEW_EVIDENCE = 5
LIBRARY_THICKNESS_WARNING = 30

DEFAULT_CASE_MAPPING_VERSION = "case-5d-v1"

# Workbook headers used as ``source_column`` provenance.
COL_SAFETY_NAME = "房屋安全鉴定结论名称"          # BH
COL_SAFETY_CODE = "房屋安全鉴定结论"              # BL
COL_CONCLUSION_NAME = "鉴定结论-鉴定结论名称"     # AF
COL_CONCLUSION_CODE = "鉴定结论-鉴定结论"         # AE
COL_COMPREHENSIVE_NAME = "房屋综合安全鉴定名称(BK)"
COL_COMPREHENSIVE_CODE = "房屋综合安全鉴定名称(BM)"
COL_DANGEROUS_NAME = "危房鉴定结论名称"           # BR
COL_DANGEROUS_CODE = "危房鉴定结论"               # BP
COL_EXPLAIN = "鉴定结论-鉴定结论解释"             # AG
COL_CHECK_RATING = "鉴定结论-验算评级结果"         # AH

# ---------------------------------------------------------------------------
# Edition catalogue (single source of truth: core.tracks.seeds)
# ---------------------------------------------------------------------------

_EDITION_BY_ID = {seed.edition_id: seed for seed in STANDARD_EDITION_SEEDS}
CURRENT_EDITION_IDS: frozenset[str] = frozenset(
    seed.edition_id for seed in STANDARD_EDITION_SEEDS if seed.status == "现行"
)
LEGACY_EDITION_IDS: frozenset[str] = frozenset(
    seed.edition_id for seed in STANDARD_EDITION_SEEDS if seed.status == "废止"
)

# Explicit "current edition" shortlist for the axes we report.  Every entry is
# present in ``STANDARD_EDITION_SEEDS``; the set is derived from the seed status
# rather than maintained twice.
CURRENT_AXIS_EDITIONS: dict[str, frozenset[str]] = {
    "safety": frozenset({"DB11/T 637-2024", "GB 50292-2015", "GB 55021-2021"}),
    "seismic": frozenset({"GB 50023-2009", "DB11/T 689-2009"}),
    "comprehensive": frozenset({"DB11/T 637-2024"}),
    "dangerous": frozenset({"JGJ 125-2016"}),
    "repair_fund": frozenset({"京建发〔2010〕272号"}),
    "repair_scope": frozenset({"DB11/T 509-2025", "京房地修字〔1999〕第930号"}),
    "safety_assessment": frozenset({"DB11/T 882-2023"}),
    "condition_grade": frozenset({"城住字〔84〕第678号"}),
}


def _version_key(edition_id: str) -> int:
    seed = _EDITION_BY_ID.get(edition_id)
    if seed is not None and str(seed.version).isdigit():
        return int(seed.version)
    match = re.search(r"(19|20)\d{2}", edition_id)
    return int(match.group(0)) if match else 0


@dataclass(frozen=True)
class EditionResolution:
    edition_id: str | None
    freshness: str
    edition_ids: tuple[str, ...] = ()


def resolve_editions(edition_ids: Sequence[str]) -> EditionResolution:
    """Pick the governing edition and classify it as current/legacy/unknown.

    A row may cite both an old and a new edition.  A current edition wins; when
    only legacy editions are present, the newest legacy edition is reported;
    when nothing can be matched, freshness stays ``unknown``.
    """
    unique: list[str] = []
    for edition_id in edition_ids:
        if edition_id and edition_id not in unique:
            unique.append(edition_id)
    known = [edition_id for edition_id in unique if edition_id in _EDITION_BY_ID]
    current = [edition_id for edition_id in known if edition_id in CURRENT_EDITION_IDS]
    legacy = [edition_id for edition_id in known if edition_id in LEGACY_EDITION_IDS]
    if current:
        chosen = max(current, key=_version_key)
        return EditionResolution(chosen, CURRENT, tuple(unique))
    if legacy:
        chosen = max(legacy, key=_version_key)
        return EditionResolution(chosen, LEGACY, tuple(unique))
    return EditionResolution(unique[0] if unique else None, UNKNOWN, tuple(unique))


def extract_edition_ids(raw: str | None, extra_raw: str | None = None) -> list[str]:
    """Split basis text and return matched edition ids, preserving order."""
    if not _clean(raw) and not _clean(extra_raw):
        return []
    match = extract_standard_candidates(raw or "", extra_raw=extra_raw or None)
    return list(match.editions)


def _basis_extra(inputs: "ConclusionInput", *, include_seismic: bool) -> str | None:
    parts = [inputs.basis_code]
    if include_seismic:
        parts.append(inputs.seismic_basis)
    text = ",".join(part for part in parts if _clean(part))
    return text or None


@dataclass(frozen=True)
class RowEditionSummary:
    edition_ids: tuple[str, ...]
    edition_id: str | None
    freshness: str
    edition_era: str | None


def summarize_row_editions(
    basis_name: str | None,
    basis_code: str | None = None,
    seismic_basis: str | None = None,
    *,
    detection_date: date | None = None,
) -> RowEditionSummary:
    """Row-level `H ∪ T` edition set used for ``inspections.standard_edition_ids``."""
    extra = ",".join(
        part for part in (basis_code, seismic_basis) if _clean(part)
    ) or None
    if not _clean(basis_name) and not extra:
        return RowEditionSummary((), None, UNKNOWN, None)
    match = extract_standard_candidates(
        basis_name or "", extra_raw=extra, detection_date=detection_date
    )
    resolution = resolve_editions(match.editions)
    return RowEditionSummary(
        edition_ids=tuple(match.editions),
        edition_id=resolution.edition_id,
        freshness=resolution.freshness,
        edition_era=match.edition_era,
    )


# ---------------------------------------------------------------------------
# Small text helpers
# ---------------------------------------------------------------------------

_TITLE_RE = re.compile(r"《[^》]*》")
_DEFINITION_SUFFIX_RE = re.compile(
    r"(?:对|对于|低于|高于|符合|达到|满足|不符合|不满足|略低于|略高于|要求)\s*[:：]?\s*$"
)
_PLACEHOLDER_RE = re.compile(
    r"^(?:详见.*|见报告.*|无鉴定结论|无结论|无。?|不涉及|不适用|只做(?:结构)?检测[，,]?不评级。?|"
    r"该项目只做检测.*|本报告.*|/+\s*)$"
)
_PUNCT_RE = re.compile(
    r"[\s。；，,.：:;、（）()【】\[\]《》\"'“”‘’!?！？/\\|_\-—–~·]+"
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。；;！？!?])|\n+")
_SAFETY_637_2009: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"A级\s*[（(]\s*安全\s*[）)]"), "Asu"),
    (re.compile(r"B级\s*[（(]\s*有缺陷\s*[）)]"), "Bsu"),
    (re.compile(r"C级\s*[（(]\s*局部危险\s*[）)]"), "Csu"),
    (re.compile(r"D级\s*[（(]\s*整体危险\s*[）)]"), "Dsu"),
)
_COMPREHENSIVE_CODE_MAP: dict[str, str] = {
    "10910074": "Aeu",
    "10910073": "Beu",
    "10910072": "Ceu",
    "10910071": "Deu",
}
_DANGEROUS_CODE_MAP: dict[str, str | None] = {
    "108100104100": "A",
    "108100104101": "B",
    "108100104102": "C",
    "108100104103": "D",
    "108100104104": None,
}
_DANGEROUS_AF_CODE_MAP: dict[str, str] = {
    "108100100100": "A",
    "108100100101": "B",
    "108100100102": "C",
    "108100100103": "D",
    "108100100104": "A",
    "108100100105": "B",
    "108100100106": "C",
    "108100100107": "D",
}
_SCOPE_RE = re.compile(r"(大修|中修|小修)")
_CONDITION_GRADE_RE = re.compile(
    r"(基本完好房|严重损坏房|一般损坏房|完好房|危险房(?!屋))"
)
_SEISMIC_NEG_RE = re.compile(
    r"(?:不满足|不符合|未满足|不能满足)[^。；;\n]{0,24}抗震"
    r"|抗震[^。；;\n]{0,12}(?:不满足|不符合|未满足|不能满足)"
)
_SEISMIC_POS_RE = re.compile(
    r"(?<!不)(?<!未)(?<!不能)(?:满足|符合)[^。；;\n]{0,24}抗震"
    r"|抗震[^。；;\n]{0,12}(?<!不)(?<!未)(?<!不能)(?:满足|符合)"
)


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).replace("﻿", "").strip()
    if not text or text.lower() in {"nan", "none", "null", "<none>"}:
        return None
    return text


def _strip_titles(text: str | None) -> str:
    return _TITLE_RE.sub("", text or "")


def _effective_len(text: str | None) -> int:
    return len(_PUNCT_RE.sub("", text or ""))


def _is_definitional_prefix(prefix: str) -> bool:
    return bool(_DEFINITION_SUFFIX_RE.search(prefix))


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE_SPLIT_RE.split(text) if part.strip()]


_EXPLANATION_PAREN_RE = re.compile(
    r"[（(][^（）()]*(?:高于|低于|符合|规定|标准|要求)[^（）()]*[）)]"
)


def _strip_safety_explanations(text: str) -> str:
    cleaned = text
    for _ in range(3):
        updated = _EXPLANATION_PAREN_RE.sub("", cleaned)
        if updated == cleaned:
            break
        cleaned = updated
    return cleaned


def _has_any(text: str | None, *needles: str) -> bool:
    return bool(text and any(needle in text for needle in needles))


# ---------------------------------------------------------------------------
# Input / output models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConclusionInput:
    """Raw conclusion/basis columns for one inspection row."""

    appraisal_name: str | None = None
    appraisal_slug: str | None = None
    project_type_name: str | None = None
    basis_name: str | None = None
    basis_code: str | None = None
    seismic_basis: str | None = None
    conclusion_code: str | None = None
    conclusion_name: str | None = None
    conclusion_explain: str | None = None
    check_rating: str | None = None
    safety_conclusion_name: str | None = None
    safety_conclusion_code: str | None = None
    comprehensive_name: str | None = None
    comprehensive_code: str | None = None
    dangerous_name: str | None = None
    dangerous_code: str | None = None
    detection_date: date | None = None


@dataclass(frozen=True)
class AxisConclusion:
    """One axis' mapping result, shaped like ``inspection_conclusions``."""

    axis: str
    status: str
    grade_code: str | None = None
    grade_level: str | None = None
    grade_raw: str | None = None
    source_column: str | None = None
    edition_id: str | None = None
    edition_freshness: str = UNKNOWN
    in_scope: bool = True
    reasons: tuple[str, ...] = field(default_factory=tuple)

    @property
    def vote_eligible(self) -> bool:
        """Only a single, mapped, non-conflicting grade may vote."""
        return self.status == "mapped" and self.grade_code is not None

    def as_record(self, mapping_version: str) -> dict[str, Any]:
        return {
            "axis": self.axis,
            "status": self.status,
            "grade_code": self.grade_code,
            "grade_level": self.grade_level,
            "grade_raw": self.grade_raw,
            "source_column": self.source_column,
            "edition_id": self.edition_id,
            "edition_freshness": self.edition_freshness,
            "vote_eligible": self.vote_eligible,
            "conflict_group_id": None,
            "mapping_version": mapping_version,
        }


# ---------------------------------------------------------------------------
# Axis extractors
# ---------------------------------------------------------------------------


def _safety_candidates(text: str | None) -> list[str]:
    """Extract safety-axis grades from one cell, ignoring definitions/titles."""
    if not _clean(text):
        return []
    cleaned = _strip_safety_explanations(_strip_titles(text or ""))
    found: list[str] = []
    for sentence in _sentences(cleaned):
        for match in re.finditer(r"([ABCD])\s*su(?![a-zA-Z])", sentence, re.I):
            prefix = sentence[max(0, match.start() - 12):match.start()]
            if _is_definitional_prefix(prefix):
                continue
            found.append(f"{match.group(1).upper()}su")
        for match in re.finditer(
            r"(?<![A-Za-z])([ABCDabcd])\s*[uU](?![A-Za-z])", sentence
        ):
            tail = sentence[match.end():match.end() + 2]
            if not re.match(r"\s*(?:级|或|、|；|。|，|,|$)", tail):
                continue
            prefix = sentence[max(0, match.start() - 12):match.start()]
            if _is_definitional_prefix(prefix):
                continue
            found.append(f"{match.group(1)}u")
    for pattern, code in _SAFETY_637_2009:
        if pattern.search(cleaned):
            found.append(code)
    return found


def _labeled_grades(
    text: str | None, suffix: str, anchors: Sequence[str]
) -> list[str]:
    """Port of the exploratory extractor with definitional-mention filtering."""
    if not _clean(text):
        return []
    cleaned = _strip_titles(text)
    found: list[str] = []
    for sentence in _sentences(cleaned):
        for match in re.finditer(rf"([ABCD])\s*{suffix}(?![a-zA-Z])", sentence, re.I):
            prefix = sentence[max(0, match.start() - 12):match.start()]
            if _is_definitional_prefix(prefix):
                continue
            found.append(f"{match.group(1).upper()}{suffix}")
        for anchor in anchors:
            for match in re.finditer(
                rf"{anchor}[^。；;\n]{{0,30}}?([ABCD])\s*{suffix}(?![a-zA-Z])",
                sentence,
                re.I,
            ):
                prefix = sentence[max(0, match.start(1) - 12):match.start(1)]
                if _is_definitional_prefix(prefix):
                    continue
                found.append(f"{match.group(1).upper()}{suffix}")
        leading = re.match(
            rf"^\s*[（(]?\s*(?:[0-9一二三四五六七八九十]+[）)、.]\s*)?"
            rf"([ABCD])\s*{suffix}(?![a-zA-Z])",
            sentence,
            re.I,
        )
        if leading:
            found.append(f"{leading.group(1).upper()}{suffix}")
    return found


def _unique(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        if value and value not in result:
            result.append(value)
    return result


def _seismic_statement(texts: Sequence[str | None]) -> str | None:
    combined = " ".join(text for text in texts if _clean(text))
    if not combined:
        return None
    has_neg = bool(_SEISMIC_NEG_RE.search(combined))
    has_pos = bool(_SEISMIC_POS_RE.search(combined))
    if has_neg and has_pos:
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
    if re.search(r"存在[^；;。\n]{0,8}安全隐患", text):
        return "存在安全隐患"
    return None


def _dangerous_context(inputs: ConclusionInput) -> bool:
    return (
        _has_any(inputs.basis_name, "125", "危险房屋")
        or _has_any(inputs.basis_code, "125")
        or bool(_clean(inputs.dangerous_name))
        or bool(_clean(inputs.dangerous_code))
        or bool(_clean(inputs.conclusion_code)
                 and str(inputs.conclusion_code).startswith("1081001001"))
    )


def _dangerous_conclusion_grades(inputs: ConclusionInput) -> list[str]:
    """AF/AE dangerous grades, only in an explicit dangerous context."""
    if not _dangerous_context(inputs):
        return []
    labels: list[str] = []
    for match in re.finditer(
        r"(?<![A-Za-z])([ABCD])\s*级", inputs.conclusion_name or ""
    ):
        labels.append(match.group(1).upper())
    code_grade = _DANGEROUS_AF_CODE_MAP.get(inputs.conclusion_code or "")
    if code_grade:
        labels.append(code_grade)
    return _unique(labels)


def _safety_std_present(inputs: ConclusionInput) -> bool:
    basis = inputs.basis_name or ""
    return _has_any(
        basis,
        "637",
        "50292",
        "55021",
        "房屋结构综合安全性鉴定",
        "房屋结构安全鉴定",
        "民用建筑可靠性鉴定",
        "既有建筑鉴定与加固通用规范",
    )


def _dangerous_only_basis(inputs: ConclusionInput) -> bool:
    basis = inputs.basis_name or ""
    dangerous = _has_any(basis, "125", "危险房屋")
    return dangerous and not _safety_std_present(inputs)


def _axis_safety(inputs: ConclusionInput) -> AxisConclusion | None:
    bh = _clean(inputs.safety_conclusion_name)
    bl = _clean(inputs.safety_conclusion_code)
    af = _clean(inputs.conclusion_name)
    ae = _clean(inputs.conclusion_code)
    bh_has_other_axis = bool(
        bh and re.search(r"[ABCD](?:se|eu)(?![a-zA-Z])|结论[12]|二级|三级", bh, re.I)
    )
    bh_candidates = _safety_candidates(bh)
    dangerous_namespace = bool(ae and ae.startswith("1081001001"))
    dangerous_only = _dangerous_only_basis(inputs)
    # DB11/T 243 (outdoor signboards) is not a building-safety basis; its
    # ``Au``-style labels must not enter the safety vote.  JGJ 125-only rows
    # likewise keep AF/AE out of the safety axis unless BH/BL is explicit.
    signboard_only = _has_any(inputs.basis_name, "243") and not _has_any(
        inputs.basis_name, "637", "50292"
    )
    af_candidates = (
        _safety_candidates(af)
        if af and not dangerous_only and not signboard_only
        else []
    )

    sources: list[tuple[str, list[str], str]] = []
    if bh:
        sources.append((COL_SAFETY_NAME, bh_candidates, bh))
    if bl and bl in SAFETY_BH_BL_CODE_MAP:
        sources.append((COL_SAFETY_CODE, [SAFETY_BH_BL_CODE_MAP[bl]], bl))
    if af_candidates:
        sources.append((COL_CONCLUSION_NAME, af_candidates, af or ""))
    if (
        ae
        and not dangerous_namespace
        and not dangerous_only
        and not signboard_only
        and ae in SAFETY_AE_CODE_MAP
    ):
        sources.append((COL_CONCLUSION_CODE, [SAFETY_AE_CODE_MAP[ae]], ae))

    graded = [
        (column, grade)
        for column, grades, _raw in sources
        for grade in grades
    ]
    grade_set = _unique(grade for _column, grade in graded)
    raw_parts = [raw for _column, _grades, raw in sources if _clean(raw)]
    source_column = "/".join(_unique(column for column, _grade in graded)) or None
    grade_raw = " | ".join(raw_parts) or None

    if bh_has_other_axis and not bh_candidates and bl and bl in SAFETY_BH_BL_CODE_MAP:
        # BH only carries seismic/comprehensive labels while BL carries a safety
        # code: that is a real cross-column misplacement.  When BH also has a
        # safety grade (e.g. "安全性Bsu；抗震Dse；综合Deu"), those other-axis
        # labels are legitimate and are handled by their own axes.
        return AxisConclusion(
            "safety",
            "conflict",
            grade_raw=grade_raw,
            source_column=COL_SAFETY_NAME,
            reasons=("safety code column conflicts with a non-safety BH label",),
        )
    if len(grade_set) > 1:
        return AxisConclusion(
            "safety",
            "conflict",
            grade_raw=grade_raw,
            source_column=source_column,
            reasons=(f"multiple safety grades: {grade_set}",),
        )
    if grade_set:
        grade = grade_set[0]
        first = graded[0][1]
        level = (
            "unit"
            if grade.lower().endswith("su") or grade[0].isupper()
            else "component"
        )
        if not grade.lower().endswith("su") and grade[0].isupper():
            level = "subunit"
        return AxisConclusion(
            "safety",
            "mapped",
            grade_code=grade,
            grade_level=level,
            grade_raw=grade_raw,
            source_column=source_column,
            reasons=(f"primary={first}",),
        )

    in_scope = (
        _safety_std_present(inputs)
        or bool(bh or bl)
        or bool(af_candidates)
        # Guarded rows (243 signboard / JGJ-only) still carry a safety-looking
        # label; keep them as explicit `unmapped` so the denominator and the
        # reason they did not vote remain auditable.
        or bool(_safety_candidates(af) and (dangerous_only or signboard_only))
        or bool(
            ae
            and ae in SAFETY_AE_CODE_MAP
            and (dangerous_only or signboard_only)
        )
    )
    if not in_scope:
        return None
    if not (bh or bl or af or ae):
        return AxisConclusion(
            "safety", "missing", reasons=("safety context but BH/BL/AF/AE blank",)
        )
    return AxisConclusion(
        "safety",
        "unmapped",
        grade_raw=grade_raw,
        source_column=source_column or COL_CONCLUSION_NAME,
        reasons=("safety context without Asu..Dsu/Au..Du label",),
    )


def _axis_seismic(inputs: ConclusionInput) -> AxisConclusion | None:
    sources = [
        (COL_CONCLUSION_NAME, inputs.conclusion_name),
        (COL_SAFETY_NAME, inputs.safety_conclusion_name),
        (COL_COMPREHENSIVE_NAME, inputs.comprehensive_name),
        (COL_CHECK_RATING, inputs.check_rating),
        (COL_EXPLAIN, inputs.conclusion_explain),
    ]
    graded: list[tuple[str, str]] = []
    for column, text in sources:
        for grade in _labeled_grades(text, "se", ("抗震", "抗震能力")):
            graded.append((column, grade))
    grade_set = _unique(grade for _column, grade in graded)
    source_column = "/".join(_unique(column for column, _grade in graded)) or None
    statement = _seismic_statement([text for _column, text in sources])

    if len(grade_set) > 1:
        return AxisConclusion(
            "seismic",
            "conflict",
            grade_raw=" | ".join(text for _c, text in sources if _clean(text)),
            source_column=source_column,
            reasons=(f"multiple seismic grades: {grade_set}",),
        )
    if grade_set:
        # A labelled grade is authoritative.  The explanatory prose often says
        # "局部不符合/略低于要求" even for Bse (which by definition is slightly
        # below the requirement), so a coarse textual statement must not turn a
        # determinate grade into a false conflict.  Text is only used as a
        # fallback when no grade token exists.
        return AxisConclusion(
            "seismic",
            "mapped",
            grade_code=grade_set[0],
            grade_level="unit",
            grade_raw=" | ".join(text for _c, text in sources if _clean(text)),
            source_column=source_column,
        )
    in_scope = bool(_clean(inputs.seismic_basis)) or bool(statement)
    if not in_scope:
        return None
    if statement == "conflict":
        return AxisConclusion(
            "seismic",
            "conflict",
            source_column=source_column,
            reasons=("positive and negative seismic statements",),
        )
    if statement:
        return AxisConclusion(
            "seismic",
            "mapped",
            grade_code=statement,
            grade_level="statement",
            grade_raw=statement,
            source_column=COL_CONCLUSION_NAME,
        )
    return AxisConclusion(
        "seismic",
        "unmapped",
        source_column=COL_CONCLUSION_NAME,
        reasons=("seismic basis but no seismic label/statement",),
    )


def _axis_comprehensive(inputs: ConclusionInput) -> AxisConclusion | None:
    graded: list[tuple[str, str]] = []
    for column, text, anchors in (
        (COL_COMPREHENSIVE_NAME, inputs.comprehensive_name, ("综合安全性", "综合安全")),
        (COL_SAFETY_NAME, inputs.safety_conclusion_name, ("综合安全性", "综合安全")),
        (COL_CONCLUSION_NAME, inputs.conclusion_name, ("综合安全性", "综合安全")),
        (COL_CHECK_RATING, inputs.check_rating, ("综合安全性", "综合安全")),
        (COL_EXPLAIN, inputs.conclusion_explain, ("综合安全性", "综合安全")),
    ):
        for grade in _labeled_grades(text, "eu", anchors):
            graded.append((column, grade))
    code_grade = _COMPREHENSIVE_CODE_MAP.get(inputs.comprehensive_code or "")
    if code_grade:
        graded.append((COL_COMPREHENSIVE_CODE, code_grade))

    grade_set = _unique(grade for _column, grade in graded)
    source_column = "/".join(_unique(column for column, _grade in graded)) or None
    if len(grade_set) > 1:
        return AxisConclusion(
            "comprehensive",
            "conflict",
            grade_raw=" | ".join(
                text for text in (
                    inputs.comprehensive_name,
                    inputs.conclusion_name,
                    inputs.check_rating,
                    inputs.conclusion_explain,
                ) if _clean(text)
            ),
            source_column=source_column,
            reasons=(f"multiple comprehensive grades: {grade_set}",),
        )
    if grade_set:
        return AxisConclusion(
            "comprehensive",
            "mapped",
            grade_code=grade_set[0],
            grade_level="unit",
            grade_raw=inputs.comprehensive_name or inputs.conclusion_name,
            source_column=source_column,
        )
    in_scope = (
        _has_any(inputs.basis_name, "637")
        or bool(_clean(inputs.comprehensive_name))
        or bool(_clean(inputs.comprehensive_code))
    )
    if not in_scope:
        return None
    if not (
        inputs.comprehensive_name
        or inputs.comprehensive_code
        or inputs.conclusion_name
        or inputs.check_rating
        or inputs.conclusion_explain
    ):
        return AxisConclusion(
            "comprehensive",
            "missing",
            reasons=("637/comprehensive context but all conclusion columns blank",),
        )
    return AxisConclusion(
        "comprehensive",
        "unmapped",
        reasons=("637/comprehensive context without Aeu..Deu",),
    )


def _axis_dangerous(inputs: ConclusionInput) -> AxisConclusion | None:
    if not _dangerous_context(inputs):
        return None
    br_raw = _clean(inputs.dangerous_name)
    br_normalized = _PUNCT_RE.sub("", br_raw or "")
    conclusion_grades = _dangerous_conclusion_grades(inputs)
    bp_code = _clean(inputs.dangerous_code)
    bp_grade = _DANGEROUS_CODE_MAP.get(bp_code or "", "missing") if bp_code else "missing"

    if br_normalized.startswith("不适用"):
        if conclusion_grades or (bp_grade not in {"missing", None}):
            return AxisConclusion(
                "dangerous",
                "conflict",
                grade_raw=br_raw,
                source_column=COL_DANGEROUS_NAME,
                reasons=("BR=不适用 but another source carries a dangerous grade",),
            )
        return None

    if not br_normalized:
        if bp_code:
            if bp_grade is None:
                if conclusion_grades:
                    return AxisConclusion(
                        "dangerous",
                        "conflict",
                        grade_raw=bp_code,
                        source_column=COL_DANGEROUS_CODE,
                        reasons=("BP=不适用 but AF/AE carries a dangerous grade",),
                    )
                return None
            if bp_grade != "missing":
                if conclusion_grades and bp_grade not in conclusion_grades:
                    return AxisConclusion(
                        "dangerous",
                        "conflict",
                        grade_raw=bp_code,
                        source_column=COL_DANGEROUS_CODE,
                        reasons=("BP code disagrees with AF/AE grade",),
                    )
                return AxisConclusion(
                    "dangerous",
                    "mapped",
                    grade_code=bp_grade,
                    grade_level="dangerous",
                    grade_raw=bp_code,
                    source_column=COL_DANGEROUS_CODE,
                )
        if conclusion_grades:
            if len(conclusion_grades) > 1:
                return AxisConclusion(
                    "dangerous",
                    "conflict",
                    grade_raw=inputs.conclusion_name,
                    source_column=COL_CONCLUSION_NAME,
                    reasons=(f"multiple dangerous grades: {conclusion_grades}",),
                )
            return AxisConclusion(
                "dangerous",
                "mapped",
                grade_code=conclusion_grades[0],
                grade_level="dangerous",
                grade_raw=inputs.conclusion_name,
                source_column=COL_CONCLUSION_NAME,
            )
        if _has_any(inputs.basis_name, "125", "危险房屋"):
            return AxisConclusion(
                "dangerous",
                "missing",
                reasons=("JGJ 125 basis but no BR/BP/AF/AE label",),
            )
        return None

    labels = _unique(
        match.upper()
        for match in re.findall(r"(?<![A-Za-z])([ABCD])\s*级", br_raw or "")
    )
    if len(labels) > 1:
        return AxisConclusion(
            "dangerous",
            "conflict",
            grade_raw=br_raw,
            source_column=COL_DANGEROUS_NAME,
            reasons=(f"multiple dangerous grades in BR: {labels}",),
        )
    if labels:
        expected = set(conclusion_grades)
        if bp_grade not in {"missing", None}:
            expected.add(bp_grade)
        if expected and expected != set(labels):
            return AxisConclusion(
                "dangerous",
                "conflict",
                grade_raw=br_raw,
                source_column=COL_DANGEROUS_NAME,
                reasons=("BR disagrees with BP/AF/AE dangerous grade",),
            )
        return AxisConclusion(
            "dangerous",
            "mapped",
            grade_code=labels[0],
            grade_level="dangerous",
            grade_raw=br_raw,
            source_column=COL_DANGEROUS_NAME,
        )
    if conclusion_grades:
        if len(conclusion_grades) > 1:
            return AxisConclusion(
                "dangerous",
                "conflict",
                reasons=(f"multiple dangerous grades: {conclusion_grades}",),
            )
        return AxisConclusion(
            "dangerous",
            "mapped",
            grade_code=conclusion_grades[0],
            grade_level="dangerous",
            grade_raw=inputs.conclusion_name,
            source_column=COL_CONCLUSION_NAME,
        )
    return AxisConclusion(
        "dangerous",
        "unmapped",
        grade_raw=br_raw,
        source_column=COL_DANGEROUS_NAME,
        reasons=("BR present but no A/B/C/D label",),
    )


def _repair_fund_grade(
    inputs: ConclusionInput,
) -> tuple[str | None, str | None, str | None, bool]:
    """Return ``(grade, source_column, grade_raw, conflict)`` for 272 eligibility.

    The Wave-01 parser only accepted the literal ``符合…维修条件``; historical
    reports also write ``符合维修资金使用条件``.  This parser keeps the same
    axis (repair-fund eligibility only) while accepting the observed phrasings.
    """
    af = _clean(inputs.conclusion_name)
    ae = _clean(inputs.conclusion_code)
    sources: list[tuple[str, str, str]] = []
    if ae and ae in REPAIR_FUND_CODE_MAP:
        sources.append((REPAIR_FUND_CODE_MAP[ae], COL_CONCLUSION_CODE, ae))
    if af and not _PLACEHOLDER_RE.match(af):
        has_ineligible = bool(
            re.search(r"不符合[^。；;\n]{0,12}维修", af) or "不适用" in af
        )
        has_eligible = bool(
            re.search(
                r"符合[^。；;\n]{0,12}(?:维修条件|维修资金|维修规定|维修条款|修缮条款)",
                af,
            )
        )
        if has_ineligible:
            sources.append(("ineligible", COL_CONCLUSION_NAME, af))
        elif has_eligible:
            sources.append(("eligible", COL_CONCLUSION_NAME, af))
    grades = _unique(grade for grade, _column, _raw in sources)
    raw = " | ".join(raw for _grade, _column, raw in sources) or (af or ae)
    column = "/".join(_unique(column for _grade, column, _raw in sources)) or None
    if len(grades) > 1:
        return None, column, raw, True
    if grades:
        return grades[0], column, raw, False
    return None, column, raw, False


def _axis_repair_fund(inputs: ConclusionInput) -> AxisConclusion | None:
    grade, source_column, grade_raw, conflict = _repair_fund_grade(inputs)
    af = _clean(inputs.conclusion_name)
    ae = _clean(inputs.conclusion_code)
    has_basis = _has_any(inputs.basis_name, "272号", "专项维修资金")
    has_text = _has_any(af, "维修条件", "维修资金")
    in_scope = has_basis or has_text or grade is not None or conflict
    if not in_scope:
        return None
    if conflict:
        return AxisConclusion(
            "repair_fund",
            "conflict",
            grade_raw=grade_raw,
            source_column=source_column,
            reasons=("eligibility text conflicts with code",),
        )
    if grade is not None:
        return AxisConclusion(
            "repair_fund",
            "mapped",
            grade_code=grade,
            grade_level="eligibility",
            grade_raw=grade_raw,
            source_column=source_column,
        )
    if not (af or ae):
        return AxisConclusion(
            "repair_fund",
            "missing",
            reasons=("272 basis but no conclusion columns",),
        )
    return AxisConclusion(
        "repair_fund",
        "unmapped",
        grade_raw=grade_raw,
        source_column=source_column,
        reasons=("repair-fund context without eligibility label",),
    )


def _axis_repair_scope(inputs: ConclusionInput) -> AxisConclusion | None:
    text = " ".join(
        part for part in (inputs.conclusion_name, inputs.conclusion_explain)
        if _clean(part)
    )
    labels = _unique(_SCOPE_RE.findall(text))
    has_basis = _has_any(inputs.basis_name, "930号", "509-", "509 ")
    in_scope = has_basis or bool(labels)
    if not in_scope:
        return None
    if len(labels) > 1:
        return AxisConclusion(
            "repair_scope",
            "conflict",
            grade_raw=text,
            source_column=COL_CONCLUSION_NAME,
            reasons=(f"multiple scope labels: {labels}",),
        )
    if labels:
        return AxisConclusion(
            "repair_scope",
            "mapped",
            grade_code=labels[0],
            grade_level="scope",
            grade_raw=text,
            source_column=COL_CONCLUSION_NAME,
        )
    if not text:
        return AxisConclusion(
            "repair_scope",
            "missing",
            reasons=("scope basis but no conclusion columns",),
        )
    return AxisConclusion(
        "repair_scope",
        "unmapped",
        grade_raw=text,
        source_column=COL_CONCLUSION_NAME,
        reasons=("scope basis without 大/中/小修 conclusion",),
    )


def _axis_safety_assessment(inputs: ConclusionInput) -> AxisConclusion | None:
    in_scope = (
        inputs.appraisal_name == "安全评估"
        or _has_any(inputs.basis_name, "安全评估技术规程")
        or _has_any(inputs.conclusion_name, "安全评估")
    )
    if not in_scope:
        return None
    text = " ".join(
        part for part in (inputs.conclusion_name, inputs.conclusion_explain)
        if _clean(part)
    )
    label = _assessment_label(text)
    if label:
        return AxisConclusion(
            "safety_assessment",
            "mapped",
            grade_code=label,
            grade_level="assessment",
            grade_raw=text,
            source_column=COL_CONCLUSION_NAME,
        )
    if not text:
        return AxisConclusion(
            "safety_assessment",
            "missing",
            reasons=("no conclusion columns",),
        )
    return AxisConclusion(
        "safety_assessment",
        "unmapped",
        grade_raw=text,
        source_column=COL_CONCLUSION_NAME,
        reasons=("安全评估 context without assessment label",),
    )


def _axis_condition_grade(inputs: ConclusionInput) -> AxisConclusion | None:
    in_scope = (
        inputs.appraisal_name == "完损等级"
        or _has_any(inputs.basis_name, "完损等级")
    )
    if not in_scope:
        return None
    text = " ".join(
        part for part in (
            inputs.conclusion_name,
            inputs.conclusion_explain,
            inputs.check_rating,
        )
        if _clean(part)
    )
    labels = _unique(_CONDITION_GRADE_RE.findall(text))
    if len(labels) > 1:
        return AxisConclusion(
            "condition_grade",
            "conflict",
            grade_raw=text,
            source_column=COL_CONCLUSION_NAME,
            reasons=(f"multiple condition grades: {labels}",),
        )
    if labels:
        return AxisConclusion(
            "condition_grade",
            "mapped",
            grade_code=labels[0],
            grade_level="condition",
            grade_raw=text,
            source_column=COL_CONCLUSION_NAME,
        )
    if not text:
        return AxisConclusion(
            "condition_grade",
            "missing",
            reasons=("no conclusion columns",),
        )
    return AxisConclusion(
        "condition_grade",
        "unmapped",
        grade_raw=text,
        source_column=COL_CONCLUSION_NAME,
        reasons=("完损等级 context without grade label",),
    )


_AXIS_EXTRACTORS = {
    "safety": _axis_safety,
    "seismic": _axis_seismic,
    "comprehensive": _axis_comprehensive,
    "dangerous": _axis_dangerous,
    "repair_fund": _axis_repair_fund,
    "repair_scope": _axis_repair_scope,
    "safety_assessment": _axis_safety_assessment,
    "condition_grade": _axis_condition_grade,
}


def _axis_edition(axis: str, inputs: ConclusionInput) -> EditionResolution:
    if axis == "seismic":
        # H ∪ T: the seismic axis must not lose a T-only seismic edition, and
        # when T names a known edition it governs this axis' freshness.
        h_ids = extract_edition_ids(
            inputs.basis_name, extra_raw=_basis_extra(inputs, include_seismic=False)
        )
        t_ids = extract_edition_ids(inputs.seismic_basis)
        union = list(dict.fromkeys([*h_ids, *t_ids]))
        if any(edition_id in _EDITION_BY_ID for edition_id in t_ids):
            resolved = resolve_editions(t_ids)
            return EditionResolution(
                resolved.edition_id, resolved.freshness, tuple(union)
            )
        resolved = resolve_editions(union)
        return EditionResolution(resolved.edition_id, resolved.freshness, tuple(union))
    edition_ids = extract_edition_ids(
        inputs.basis_name, extra_raw=_basis_extra(inputs, include_seismic=False)
    )
    return resolve_editions(edition_ids)


def extract_conclusions(inputs: ConclusionInput) -> dict[str, AxisConclusion]:
    """Run all eight isolated extractors and attach edition freshness.

    Only axes that are in scope for the row are returned; an out-of-scope axis
    is not stored as ``missing`` because that would inflate the denominator.
    Results are ordered by :data:`AXES`.
    """
    results: dict[str, AxisConclusion] = {}
    for axis in AXES:
        conclusion = _AXIS_EXTRACTORS[axis](inputs)
        if conclusion is None:
            continue
        edition = _axis_edition(axis, inputs)
        results[axis] = AxisConclusion(
            axis=conclusion.axis,
            status=conclusion.status,
            grade_code=conclusion.grade_code,
            grade_level=conclusion.grade_level,
            grade_raw=conclusion.grade_raw,
            source_column=conclusion.source_column,
            edition_id=edition.edition_id,
            edition_freshness=edition.freshness,
            in_scope=conclusion.in_scope,
            reasons=conclusion.reasons + (f"editions={edition.edition_ids}",)
            if edition.edition_ids
            else conclusion.reasons,
        )
    return results


def conclusion_records(
    inputs: ConclusionInput,
    *,
    mapping_version: str = DEFAULT_CASE_MAPPING_VERSION,
) -> list[dict[str, Any]]:
    """Shape results for an ``inspection_conclusions`` upsert."""
    return [
        conclusion.as_record(mapping_version)
        for conclusion in extract_conclusions(inputs).values()
    ]


# ---------------------------------------------------------------------------
# Dual-caliber reporting helpers
# ---------------------------------------------------------------------------


def freshness_distribution(
    conclusions: Iterable[AxisConclusion],
    *,
    include_statuses: Sequence[str] = ("mapped",),
) -> dict[str, dict[str, Any]]:
    """Explicitly report current/legacy/unknown shares per axis.

    ``unknown`` is never folded into ``legacy``: the seismic basis column is
    missing on most historical rows and pretending otherwise would overstate the
    amount of current-edition evidence.
    """
    allowed = set(include_statuses)
    per_axis: dict[str, dict[str, int]] = {
        axis: {value: 0 for value in FRESHNESS_VALUES} for axis in AXES
    }
    for conclusion in conclusions:
        if conclusion.status not in allowed:
            continue
        bucket = per_axis.setdefault(
            conclusion.axis, {value: 0 for value in FRESHNESS_VALUES}
        )
        if conclusion.edition_freshness not in bucket:
            bucket[UNKNOWN] += 1
        else:
            bucket[conclusion.edition_freshness] += 1

    result: dict[str, dict[str, Any]] = {}
    for axis, counts in per_axis.items():
        total = sum(counts.values())
        result[axis] = {
            **counts,
            "total": total,
            "shares": {
                value: (round(100.0 * counts[value] / total, 2) if total else 0.0)
                for value in FRESHNESS_VALUES
            },
        }
    return result


@dataclass(frozen=True)
class SampleSufficiency:
    n_new: int
    n_all: int
    has_min_new: bool
    library_thin: bool
    warning: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "n_new": self.n_new,
            "n_all": self.n_all,
            "min_new_evidence": MIN_NEW_EVIDENCE,
            "library_thickness_warning": LIBRARY_THICKNESS_WARNING,
            "has_min_new": self.has_min_new,
            "library_thin": self.library_thin,
            "warning": self.warning,
        }


def classify_sample_sufficiency(n_new: int, n_all: int) -> SampleSufficiency:
    """Apply the locked 5/30 rule.

    ``n_new >= 5`` is the retrieval-time threshold for making the current
    edition the main call.  ``n_all < 30`` is only a whole-library thickness
    warning; it does not by itself downgrade the main call.
    """
    if n_new < 0 or n_all < 0 or n_new > n_all:
        raise ValueError("require 0 <= n_new <= n_all")
    has_min_new = n_new >= MIN_NEW_EVIDENCE
    library_thin = n_all < LIBRARY_THICKNESS_WARNING
    warning = None
    if not has_min_new:
        warning = (
            f"current-edition samples {n_new} < {MIN_NEW_EVIDENCE}; "
            "report the all-history calibre as a reference only"
        )
    elif library_thin:
        warning = (
            f"whole-library samples {n_all} < {LIBRARY_THICKNESS_WARNING}; "
            "treat the distribution as thin"
        )
    return SampleSufficiency(n_new, n_all, has_min_new, library_thin, warning)

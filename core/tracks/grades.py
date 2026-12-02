"""Axis-isolated grade mapping for ``repair_fund`` and ``safety`` tracks.

Safety grades ONLY accept the ``安全性`` system (``Asu..Dsu``, ``Au..Du``,
``au..du``, and ``DB11/T 637-2009`` safety unit codes ``108100101100..103``).
Seismic (``Ase..Dse``), comprehensive (``Aeu..Deu``), dangerous-building
(``JGJ 125`` ``A..D`` / ``BR``), and repair-fund conclusions are strictly isolated
and never mixed into ``safety``.
"""

from __future__ import annotations

import re
from typing import Any

from .models import GradeMappingResult

DEFAULT_MAPPING_VERSION = "wave01-v1"

# --- Repair Fund (272号) code maps ---
REPAIR_FUND_CODE_MAP: dict[str, str] = {
    "114100100100": "eligible",
    "114100100101": "ineligible",
}

# --- Safety (安全性) code maps ---
SAFETY_BH_BL_CODE_MAP: dict[str, str] = {
    "10910164": "Asu",
    "10910163": "Bsu",
    "10910247": "Csu",
    "10910161": "Dsu",
}

SAFETY_AE_CODE_MAP: dict[str, str] = {
    # DB11/ 637-2015 & DB11/T 637-2009 unit safety
    "108100101100": "Asu",
    "108100101101": "Bsu",
    "108100101102": "Csu",
    "108100101103": "Dsu",
    # GB 50292-2015 unit safety
    "108100102100": "Asu",
    "108100102101": "Bsu",
    "108100102102": "Csu",
    "108100102103": "Dsu",
}

# Explicit non-grade placeholders (kept in denominator as 'unmapped')
_PLACEHOLDER_RE = re.compile(
    r"^(?:详见.*|见报告.*|无鉴定结论|无结论|无。?|不涉及|不适用|只做(?:结构)?检测[，,]?不评级。?|该项目只做检测.*|本报告.*|/+\s*)$"
)

# Parenthetical definition explanations such as:
# "（Bsu级：安全性略低于《民用建筑可靠性鉴定标准》（GB 50292-2015）对Asu级的规定...）"
# or "（房屋结构安全性略低于...对Asu级的安全性要求...）"
_PAREN_DEF_RE = re.compile(r"[（(][^）)]*(?:高于|低于|符合|规定|标准|要求)[^）)]*[）)]")
_INLINE_PAREN_RE = re.compile(r"[（(](?:[^（）()]*[（(][^（）()]*[）)][^（）()]*)*(?:高于|低于|符合|规定|标准|要求)[^（）()]*[）)]")

_SAFETY_637_2009_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"A级\s*[（(]\s*安全\s*[）)]"), "Asu"),
    (re.compile(r"B级\s*[（(]\s*有缺陷\s*[）)]"), "Bsu"),
    (re.compile(r"C级\s*[（(]\s*局部危险\s*[）)]"), "Csu"),
    (re.compile(r"D级\s*[（(]\s*整体危险\s*[）)]"), "Dsu"),
]


def _norm_str(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.lower() in {"nan", "none", "null", "<none>"}:
        return None
    return s


def _norm_code(val: Any) -> str | None:
    s = _norm_str(val)
    if s is None or s == "-1":
        return None
    return s


def _strip_safety_explanations(text: str) -> str:
    cleaned = _INLINE_PAREN_RE.sub("", text)
    cleaned = _PAREN_DEF_RE.sub("", cleaned)
    return cleaned


def _parse_safety_text(text: str) -> tuple[str | None, str | None, bool]:
    """Parse safety grade from free text.

    Returns ``(grade_code, grade_level, is_conflict)``.
    Strictly ignores ``Ase..Dse``, ``Aeu..Deu``, ``Css/cs``, and JGJ125 ``A..D``.
    """
    if _PLACEHOLDER_RE.match(text):
        return None, None, False

    cleaned = _strip_safety_explanations(text)

    # 1) Unit-level Asu..Dsu
    su_matches = {f"{m[0].upper()}su" for m in re.findall(r"([ABCD]su)", cleaned, re.I)}
    if len(su_matches) == 1:
        return next(iter(su_matches)), "unit", False
    if len(su_matches) > 1:
        return None, None, True

    # 2) DB11/T 637-2009 unit safety labels ("A级（安全）房屋" .. "D级（整体危险）房屋")
    found_2009 = {code for pat, code in _SAFETY_637_2009_PATTERNS if pat.search(text)}
    if len(found_2009) == 1:
        return next(iter(found_2009)), "unit", False
    if len(found_2009) > 1:
        return None, None, True

    # 3) Subunit / Component safety grades (Au..Du / au..du), never matching Ase/Aeu/etc.
    raw_u = re.findall(r"(?<![a-zA-Z])([ABCDabcd])[uU](?=\s*(?:级|或|、|；|。|，|$))", cleaned)
    if raw_u:
        # Preserve case distinction: uppercase Au..Du = subunit, lowercase au..du = component
        norm_u = {f"{ch}u" for ch in raw_u}
        # If mixed case for same letter (e.g. Au vs au), normalize to upper letter check
        letters = {ch.upper() for ch in raw_u}
        if len(letters) > 1:
            return None, None, True
        grade = next(iter(norm_u)) if len(norm_u) == 1 else f"{next(iter(letters))}u"
        level = "subunit" if grade[0].isupper() else "component"
        return grade, level, False

    return None, None, False


def map_safety_grade(
    *,
    safety_conclusion_name: Any = None,
    safety_conclusion_code: Any = None,
    conclusion_name: Any = None,
    conclusion_code: Any = None,
    basis_raw: Any = None,
    appraisal_name: Any = None,
    mapping_version: str = DEFAULT_MAPPING_VERSION,
) -> GradeMappingResult:
    """Map the ``safety`` (安全性) grade with strict axis isolation.

    Source priority:
    1. ``房屋安全鉴定结论名称`` (BH) / ``房屋安全鉴定结论`` (BL)
    2. ``鉴定结论-鉴定结论名称`` (AF) / ``鉴定结论-鉴定结论`` (AE) — only when
       the context is ``safety`` (not JGJ 125 dangerous-only).
    """
    bh_raw = _norm_str(safety_conclusion_name)
    bl_code = _norm_code(safety_conclusion_code)
    af_raw = _norm_str(conclusion_name)
    ae_code = _norm_code(conclusion_code)
    basis_s = _norm_str(basis_raw) or ""
    appraisal_s = _norm_str(appraisal_name) or ""

    # Priority 1: BH / BL (dedicated 房屋安全鉴定结论 columns)
    if bh_raw is not None or bl_code is not None:
        source_col = "房屋安全鉴定结论名称" if bh_raw is not None else "房屋安全鉴定结论"
        raw_display = bh_raw if bh_raw is not None else bl_code

        bl_grade = SAFETY_BH_BL_CODE_MAP.get(bl_code) if bl_code is not None else None
        bh_grade, bh_level, bh_conflict = (
            _parse_safety_text(bh_raw) if bh_raw is not None else (None, None, False)
        )

        # Detect cross-axis contamination typed into BH (e.g. "Bse级")
        bh_has_other_axis = bool(
            bh_raw and re.search(r"[ABCD](?:se|eu)(?![a-zA-Z])|结论[12]|二级|三级", bh_raw, re.I)
        )

        if bh_conflict:
            return GradeMappingResult(
                track="safety",
                grade_raw=raw_display,
                grade_code=None,
                grade_level=None,
                source_column=source_col,
                mapping_version=mapping_version,
                status="conflict",
            )
        if bl_grade is not None and bh_grade is not None:
            if bl_grade.upper() != bh_grade.upper():
                return GradeMappingResult(
                    track="safety",
                    grade_raw=raw_display,
                    grade_code=None,
                    grade_level=None,
                    source_column=source_col,
                    mapping_version=mapping_version,
                    status="conflict",
                )
            return GradeMappingResult(
                track="safety",
                grade_raw=raw_display,
                grade_code=bl_grade,
                grade_level="unit",
                source_column=source_col,
                mapping_version=mapping_version,
                status="mapped",
            )
        if bl_grade is not None and bh_has_other_axis:
            return GradeMappingResult(
                track="safety",
                grade_raw=raw_display,
                grade_code=None,
                grade_level=None,
                source_column=source_col,
                mapping_version=mapping_version,
                status="conflict",
            )
        if bl_grade is not None:
            return GradeMappingResult(
                track="safety",
                grade_raw=raw_display,
                grade_code=bl_grade,
                grade_level="unit",
                source_column=source_col,
                mapping_version=mapping_version,
                status="mapped",
            )
        if bh_grade is not None:
            return GradeMappingResult(
                track="safety",
                grade_raw=raw_display,
                grade_code=bh_grade,
                grade_level=bh_level,
                source_column=source_col,
                mapping_version=mapping_version,
                status="mapped",
            )
        # If BH only contained another axis (e.g. "Bse级") and BL is empty,
        # allow fallback to AF/AE ONLY when AF/AE carries an explicit safety grade.
        if bh_has_other_axis and bl_code is None and (af_raw is not None or ae_code is not None):
            fb_ae = SAFETY_AE_CODE_MAP.get(ae_code) if ae_code is not None else None
            fb_af, fb_level, fb_conflict = (
                _parse_safety_text(af_raw) if af_raw is not None else (None, None, False)
            )
            if fb_af is not None and not fb_conflict and (fb_ae is None or fb_ae[0].upper() == fb_af[0].upper()):
                return GradeMappingResult(
                    track="safety",
                    grade_raw=af_raw if af_raw is not None else ae_code,
                    grade_code=fb_af,
                    grade_level=fb_level,
                    source_column="鉴定结论-鉴定结论名称" if af_raw is not None else "鉴定结论-鉴定结论",
                    mapping_version=mapping_version,
                    status="mapped",
                )
        return GradeMappingResult(
            track="safety",
            grade_raw=raw_display,
            grade_code=None,
            grade_level=None,
            source_column=source_col,
            mapping_version=mapping_version,
            status="unmapped",
        )

    # Priority 2: AF / AE (general conclusion columns in safety context)
    if af_raw is None and ae_code is None:
        return GradeMappingResult(
            track="safety",
            grade_raw=None,
            grade_code=None,
            grade_level=None,
            source_column=None,
            mapping_version=mapping_version,
            status="missing",
        )

    source_col = "鉴定结论-鉴定结论名称" if af_raw is not None else "鉴定结论-鉴定结论"
    raw_display = af_raw if af_raw is not None else ae_code

    # Guard against JGJ 125 dangerous-house codes/text leaking into safety
    if ae_code and ae_code.startswith("108100100"):
        return GradeMappingResult(
            track="safety",
            grade_raw=raw_display,
            grade_code=None,
            grade_level=None,
            source_column=source_col,
            mapping_version=mapping_version,
            status="unmapped",
        )
    if ("125" in basis_s or "危险房屋" in basis_s) and not any(
        k in basis_s for k in ("637", "50292", "55021")
    ):
        return GradeMappingResult(
            track="safety",
            grade_raw=raw_display,
            grade_code=None,
            grade_level=None,
            source_column=source_col,
            mapping_version=mapping_version,
            status="unmapped",
        )

    ae_grade = SAFETY_AE_CODE_MAP.get(ae_code) if ae_code is not None else None
    af_grade, af_level, af_conflict = (
        _parse_safety_text(af_raw) if af_raw is not None else (None, None, False)
    )

    if af_conflict:
        return GradeMappingResult(
            track="safety",
            grade_raw=raw_display,
            grade_code=None,
            grade_level=None,
            source_column=source_col,
            mapping_version=mapping_version,
            status="conflict",
        )
    if ae_grade is not None and af_grade is not None:
        if ae_grade[0].upper() != af_grade[0].upper():
            return GradeMappingResult(
                track="safety",
                grade_raw=raw_display,
                grade_code=None,
                grade_level=None,
                source_column=source_col,
                mapping_version=mapping_version,
                status="conflict",
            )
        return GradeMappingResult(
            track="safety",
            grade_raw=raw_display,
            grade_code=ae_grade,
            grade_level="unit",
            source_column=source_col,
            mapping_version=mapping_version,
            status="mapped",
        )
    if ae_grade is not None:
        return GradeMappingResult(
            track="safety",
            grade_raw=raw_display,
            grade_code=ae_grade,
            grade_level="unit",
            source_column=source_col,
            mapping_version=mapping_version,
            status="mapped",
        )
    if af_grade is not None:
        # Ensure we are not accidentally matching 'Au' on an outdoor signboard (DB11/T 243)
        if "243" in basis_s and "637" not in basis_s and "50292" not in basis_s:
            return GradeMappingResult(
                track="safety",
                grade_raw=raw_display,
                grade_code=None,
                grade_level=None,
                source_column=source_col,
                mapping_version=mapping_version,
                status="unmapped",
            )
        return GradeMappingResult(
            track="safety",
            grade_raw=raw_display,
            grade_code=af_grade,
            grade_level=af_level,
            source_column=source_col,
            mapping_version=mapping_version,
            status="mapped",
        )

    # Note: if appraisal_name is something else and AF only has Ase/Deu, stay unmapped
    _ = appraisal_s
    return GradeMappingResult(
        track="safety",
        grade_raw=raw_display,
        grade_code=None,
        grade_level=None,
        source_column=source_col,
        mapping_version=mapping_version,
        status="unmapped",
    )


def _parse_repair_fund_text(text: str) -> tuple[str | None, bool]:
    if _PLACEHOLDER_RE.match(text):
        return None, False
    has_ineligible = bool(re.search(r"不符合.*维修|不适用", text))
    has_eligible = (
        bool(re.search(r"符合.*(?:维修条件|维修规定|维修条款|修缮条款)", text))
        and not has_ineligible
    )
    if has_eligible and has_ineligible:
        return None, True
    if has_ineligible:
        return "ineligible", False
    if has_eligible:
        return "eligible", False
    return None, False


def map_repair_fund_grade(
    *,
    conclusion_name: Any = None,
    conclusion_code: Any = None,
    mapping_version: str = DEFAULT_MAPPING_VERSION,
) -> GradeMappingResult:
    """Map the ``repair_fund`` (272号) eligibility grade."""
    af_raw = _norm_str(conclusion_name)
    ae_code = _norm_code(conclusion_code)

    if af_raw is None and ae_code is None:
        return GradeMappingResult(
            track="repair_fund",
            grade_raw=None,
            grade_code=None,
            grade_level=None,
            source_column=None,
            mapping_version=mapping_version,
            status="missing",
        )

    source_col = "鉴定结论-鉴定结论名称" if af_raw is not None else "鉴定结论-鉴定结论"
    raw_display = af_raw if af_raw is not None else ae_code

    ae_grade = REPAIR_FUND_CODE_MAP.get(ae_code) if ae_code is not None else None
    af_grade, af_conflict = (
        _parse_repair_fund_text(af_raw) if af_raw is not None else (None, False)
    )

    if af_conflict:
        return GradeMappingResult(
            track="repair_fund",
            grade_raw=raw_display,
            grade_code=None,
            grade_level=None,
            source_column=source_col,
            mapping_version=mapping_version,
            status="conflict",
        )
    if ae_grade is not None and af_grade is not None:
        if ae_grade != af_grade:
            return GradeMappingResult(
                track="repair_fund",
                grade_raw=raw_display,
                grade_code=None,
                grade_level=None,
                source_column=source_col,
                mapping_version=mapping_version,
                status="conflict",
            )
        return GradeMappingResult(
            track="repair_fund",
            grade_raw=raw_display,
            grade_code=ae_grade,
            grade_level="eligibility",
            source_column=source_col,
            mapping_version=mapping_version,
            status="mapped",
        )
    if ae_grade is not None:
        return GradeMappingResult(
            track="repair_fund",
            grade_raw=raw_display,
            grade_code=ae_grade,
            grade_level="eligibility",
            source_column=source_col,
            mapping_version=mapping_version,
            status="mapped",
        )
    if af_grade is not None:
        return GradeMappingResult(
            track="repair_fund",
            grade_raw=raw_display,
            grade_code=af_grade,
            grade_level="eligibility",
            source_column=source_col,
            mapping_version=mapping_version,
            status="mapped",
        )
    return GradeMappingResult(
        track="repair_fund",
        grade_raw=raw_display,
        grade_code=None,
        grade_level=None,
        source_column=source_col,
        mapping_version=mapping_version,
        status="unmapped",
    )


def map_grade_for_track(
    track: str,
    *,
    safety_conclusion_name: Any = None,
    safety_conclusion_code: Any = None,
    conclusion_name: Any = None,
    conclusion_code: Any = None,
    basis_raw: Any = None,
    appraisal_name: Any = None,
    mapping_version: str = DEFAULT_MAPPING_VERSION,
) -> GradeMappingResult:
    """Dispatch grade mapping by track while enforcing strict axis isolation."""
    if track == "safety":
        return map_safety_grade(
            safety_conclusion_name=safety_conclusion_name,
            safety_conclusion_code=safety_conclusion_code,
            conclusion_name=conclusion_name,
            conclusion_code=conclusion_code,
            basis_raw=basis_raw,
            appraisal_name=appraisal_name,
            mapping_version=mapping_version,
        )
    if track == "repair_fund":
        return map_repair_fund_grade(
            conclusion_name=conclusion_name,
            conclusion_code=conclusion_code,
            mapping_version=mapping_version,
        )
    return GradeMappingResult(
        track=track,
        grade_raw=_norm_str(conclusion_name) or _norm_str(conclusion_code),
        grade_code=None,
        grade_level=None,
        source_column=None,
        mapping_version=mapping_version,
        status="unmapped",
    )

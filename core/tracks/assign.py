"""Versioned track assignment for historical inspection records.

Keeps ``project_type``, ``appraisal_name``, ``historical_basis``, and
``assignment_reason`` strictly separated.
"""

from __future__ import annotations

import re
from typing import Any

from .grades import (
    DEFAULT_MAPPING_VERSION,
    REPAIR_FUND_CODE_MAP,
    SAFETY_AE_CODE_MAP,
    SAFETY_BH_BL_CODE_MAP,
    map_repair_fund_grade,
    map_safety_grade,
)
from .models import TrackAssignment
from .normalize import extract_standard_candidates

_SAFETY_STD_IDS = {"DB11_637", "GB50292", "GB55021"}
_DANGEROUS_STD_IDS = {"JGJ125"}


def _clean(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.lower() in {"nan", "none", "null", "<none>"}:
        return None
    return s


def assign_tracks(
    *,
    project_type: Any = None,
    appraisal_name: Any = None,
    historical_basis: Any = None,
    conclusion_name: Any = None,
    conclusion_code: Any = None,
    safety_conclusion_name: Any = None,
    safety_conclusion_code: Any = None,
    mapping_version: str = DEFAULT_MAPPING_VERSION,
) -> TrackAssignment:
    """Assign an inspection record to Wave-01 tracks (``repair_fund`` / ``safety``).

    Rules:
    - ``repair_fund`` requires explicit ``京建发〔2010〕272号`` basis or explicit
      repair-fund eligibility conclusion (``114100100100/101`` / ``符合/不符合维修条件``).
      ``project_type == "专项维修"`` alone is NEVER sufficient proof.
    - ``safety`` covers ``房屋鉴定类型名称 == '安全性'`` (excluding pure JGJ 125
      dangerous-building or non-safety testing/acceptance records without safety
      grading) AND records citing ``DB11/T 637`` / ``GB 50292`` / ``GB 55021``
      with a ``安全性`` (``Asu..Dsu`` / ``au..du``) conclusion.
    - Both tracks may apply simultaneously when independent evidence exists.
    """
    proj_s = _clean(project_type)
    appr_s = _clean(appraisal_name)
    basis_s = _clean(historical_basis)
    af_s = _clean(conclusion_name)
    ae_s = _clean(conclusion_code)
    bh_s = _clean(safety_conclusion_name)
    bl_s = _clean(safety_conclusion_code)
    if ae_s == "-1":
        ae_s = None
    if bl_s == "-1":
        bl_s = None

    std_match = extract_standard_candidates(basis_s)
    std_ids = {seg.standard_id for seg in std_match.segments if seg.standard_id}

    tracks: list[str] = []
    reasons: list[str] = []

    # 1) Evaluate repair_fund track
    has_272_basis = "JJF_2010_272" in std_ids or bool(
        basis_s and ("272号" in basis_s or "北京市住宅专项维修资金使用审核标准" in basis_s)
    )
    has_rf_code = bool(ae_s and ae_s in REPAIR_FUND_CODE_MAP)
    rf_grade_probe = map_repair_fund_grade(conclusion_name=af_s, conclusion_code=ae_s)
    has_rf_text = bool(af_s and ("符合维修条件" in af_s or "不符合维修条件" in af_s or "维修资金" in af_s))

    if has_272_basis or has_rf_code or has_rf_text or rf_grade_probe.status == "mapped":
        tracks.append("repair_fund")
        rf_parts = []
        if has_272_basis:
            rf_parts.append("basis:272号")
        if has_rf_code or has_rf_text:
            rf_parts.append("conclusion:repair_fund_eligibility")
        reasons.append(f"repair_fund({'+'.join(rf_parts)})")

    # 2) Evaluate safety track
    has_safety_std = bool(std_ids & _SAFETY_STD_IDS) or bool(
        basis_s
        and any(
            k in basis_s
            for k in (
                "637",
                "50292",
                "55021",
                "房屋结构综合安全性鉴定",
                "房屋结构安全鉴定",
                "民用建筑可靠性鉴定",
                "既有建筑鉴定与加固通用规范",
            )
        )
    )
    has_dangerous_only = (
        bool(std_ids & _DANGEROUS_STD_IDS)
        or bool(basis_s and ("125" in basis_s or "危险房屋" in basis_s))
    ) and not has_safety_std

    safety_probe = map_safety_grade(
        safety_conclusion_name=bh_s,
        safety_conclusion_code=bl_s,
        conclusion_name=af_s,
        conclusion_code=ae_s,
        basis_raw=basis_s,
        appraisal_name=appr_s,
    )
    has_bh_bl = bool(bh_s or (bl_s and bl_s in SAFETY_BH_BL_CODE_MAP))
    has_safety_conclusion = (
        has_bh_bl
        or safety_probe.status in {"mapped", "conflict"}
        or bool(ae_s and ae_s in SAFETY_AE_CODE_MAP)
        or bool(af_s and re.search(r"[ABCD]su", af_s, re.I))
    )

    is_safety = False
    if has_safety_std and (appr_s == "安全性" or has_safety_conclusion):
        is_safety = True
        reasons.append("safety(std_637_50292_55021)")
    elif appr_s == "安全性" and not has_dangerous_only:
        # Exclude pure non-safety testing/quality-acceptance/empty-content records
        # that lack any safety grade
        has_any_other_std = bool(basis_s and basis_s not in {"其他", "其它"})
        if not has_any_other_std or has_safety_conclusion:
            is_safety = True
            reasons.append("safety(appraisal_name=安全性)")
        else:
            reasons.append("excluded_from_safety(non_safety_testing_or_acceptance_basis)")
    elif has_bh_bl or bool(af_s and re.search(r"[ABCD]su", af_s, re.I)):
        is_safety = True
        reasons.append("safety(explicit_safety_conclusion)")

    if is_safety:
        tracks.append("safety")

    if not tracks:
        if has_dangerous_only:
            reasons.append("unmapped(dangerous_jgj125_excluded_from_wave01_safety)")
        elif proj_s == "专项维修":
            reasons.append("unmapped(project_type_zhuanxiang_without_272_or_eligibility_evidence)")
        elif not reasons:
            reasons.append("unmapped(insufficient_track_evidence)")

    return TrackAssignment(
        tracks=tracks,
        primary_track=tracks[0] if tracks else None,
        is_unmapped=len(tracks) == 0,
        project_type=proj_s,
        appraisal_name=appr_s,
        historical_basis=basis_s,
        assignment_reason="; ".join(reasons),
        mapping_version=mapping_version,
    )

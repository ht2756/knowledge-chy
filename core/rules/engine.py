"""Deterministic priority, reverse-exclusion, anti-recurrence, and AI-override rules."""

from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

from core.ontology.emergency import (
    DISCLAIMER_TEXT,
    EMERGENCY_WARNING_TEXT,
    EmergencyAssessment,
    assess_emergency_danger,
)
from core.ontology.vocab import is_unknown_value

from .models import (
    AICandidateClaim,
    CaseRuleEvaluation,
    EvidenceDescriptor,
    RejectedAIClaim,
    TrackRuleVerdict,
)

RULE_VERSION = "wave04-rules-v1"

_CAUSE_KEYWORDS: tuple[str, ...] = (
    "渗水",
    "渗漏",
    "漏水",
    "冻融",
    "沉降",
    "施工质量",
    "老化",
    "风化",
    "地震",
    "撞击",
    "超载",
    "人为破坏",
)
_POSITIVE_ELIGIBLE_RE = re.compile(r"(?<!不)(?<!未)(?<!非)(?:符合维修条件|适用维修资金|eligible)")
_POSITIVE_RECURRENCE_RE = re.compile(
    r"(?<!无法确认)(?<!无法判断)(?<!不能确认)(?<!未确认)(?<!并非)(?<!不是)"
    r"(?:属于修后复发|确认(?:属于)?(?:维修后|修后)复发|已经?完工验收)"
)


def extract_fact_map(
    facts: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    """Normalize either a dict of facts or DB fact rows into ``{fact_key: value}``."""
    if facts is None:
        return {}
    if isinstance(facts, Mapping):
        return dict(facts)

    out: dict[str, Any] = {}
    for row in facts:
        key = row.get("fact_key")
        if not key:
            continue
        status = row.get("verify_status")
        if status == "superseded":
            continue
        raw_val = row.get("fact_value")
        if isinstance(raw_val, dict):
            val = raw_val.get("value")
        elif "value" in row:
            val = row.get("value")
        else:
            val = raw_val
        if status == "unknown" and val is None:
            val = "不知道"
        out[str(key)] = val
    return out


def _as_bool_or_none(val: Any) -> bool | None:
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    s = str(val).strip()
    if is_unknown_value(s):
        return None
    low = s.lower()
    if s in {"是", "有", "true", "yes"} or low in {"true", "yes"}:
        return True
    if s in {"否", "无", "false", "no"} or low in {"false", "no"}:
        return False
    return None


def evaluate_emergency_priority(
    user_text: str | None = None,
    facts: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
    *,
    emergency_from_text: bool = False,
) -> EmergencyAssessment:
    """Evaluate active emergency status from text and confirmed facts."""
    fact_map = extract_fact_map(facts)
    assessment = assess_emergency_danger(user_text)
    fact_emergency = (
        _as_bool_or_none(fact_map.get("repair.active_falling_risk")) is True
        or _as_bool_or_none(fact_map.get("damage.obvious_danger_or_tilt")) is True
    )
    active = bool(assessment.active or emergency_from_text or fact_emergency)
    if active and not assessment.active:
        return EmergencyAssessment(
            active=True,
            matched_clauses=assessment.matched_clauses or ("confirmed_emergency_fact",),
            ignored_historical_or_cleared=assessment.ignored_historical_or_cleared,
            warning_text=EMERGENCY_WARNING_TEXT,
        )
    return assessment


def evaluate_repair_fund_exclusions(
    facts: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
) -> tuple[list[str], list[str], list[str]]:
    """Evaluate 272号 Tier-1 reverse exclusions; unknown is NEVER treated as 'no'.

    Returns ``(exclusion_hits, unknown_exclusions, missing_materials)``.
    """
    fact_map = extract_fact_map(facts)
    hits: list[str] = []
    unknowns: list[str] = []
    missing: list[str] = []

    within_warranty = _as_bool_or_none(fact_map.get("repair.within_warranty"))
    if within_warranty is True:
        hits.append("涉事部位仍在质量保修期内（京建发〔2010〕272号第 2.1/2.2 条）")
    elif within_warranty is None:
        unknowns.append("repair.within_warranty")
        missing.append("质量保修期核实材料（《住宅质量保证书》或竣工交付时间，对照第 2.1、4.5.1 条）")

    is_common = _as_bool_or_none(fact_map.get("repair.is_common_part"))
    if is_common is False:
        hits.append("涉事部位属于户内专有部分而非共用部位（第 2.2 条）")
    elif is_common is None:
        unknowns.append("repair.is_common_part")
        missing.append("共用部位权属/工程范围核实（对照第 2.2 条）")

    improper_use = _as_bool_or_none(fact_map.get("repair.improper_use_or_third_party"))
    if improper_use is True:
        hits.append("损坏系使用不当或人为破坏造成（第 1.2 条）")
    elif improper_use is None:
        unknowns.append("repair.improper_use_or_third_party")
        missing.append("损坏成因核实（排除使用不当或第三方人为破坏，对照第 1.2 条）")

    return hits, unknowns, missing


def evaluate_recurrence_without_completion(
    facts: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
    *,
    intent: str = "recurrence_check",
    has_historical_repair_suggestion: bool = False,
    completion_document_verified: bool = False,
) -> tuple[str, bool, list[str], list[str], list[str]]:
    """Enforce no-recurrence-without-completion-evidence rule.

    When historical records only show repair suggestions/partial repairs and
    there is no verified completion/acceptance/review record, conclusion MUST be
    ``cannot_confirm`` with missing materials listed.

    Returns ``(recurrence_status, has_unverified_self_claim, conclusions, missing_materials, boundary_notes)``.
    """
    fact_map = extract_fact_map(facts)
    comp_val = fact_map.get("repair.completion_or_review_record")
    same_part_val = fact_map.get("repair.same_part_confirmed")

    comp_str = str(comp_val).strip() if comp_val is not None else ""

    completion_claimed = comp_str in {
        "有（用户自述，系统未核验原件）", "有（用户自述，未核验原件）",
        "有", "是", "yes", "true", "True", "有记录", "已完工",
    }
    has_unverified_self_claim = completion_claimed and not completion_document_verified
    # A user's answer (including arbitrary legacy text) cannot verify an original.
    missing_completion = not (completion_document_verified and completion_claimed)
    same_part_confirmed = (
        True if same_part_val is True or str(same_part_val).strip().lower() in {"是", "yes", "true"}
        else False if same_part_val is False or str(same_part_val).strip().lower() in {"否", "no", "false"}
        else None
    )
    missing_same_part = same_part_confirmed is not True

    conclusions: list[str] = []
    missing: list[str] = []
    notes: list[str] = []

    if has_unverified_self_claim:
        notes.append(
            "用户自述有相关完工/复查材料，但不等于系统已核验材料原件，仍须线下核验验收及复查原件。"
        )

    if intent not in {"recurrence_check", "new_case", "emergency_report"} and not has_historical_repair_suggestion:
        return "not_applicable", has_unverified_self_claim, conclusions, missing, notes

    if same_part_confirmed is False:
        conclusions.append("本次已确认不是同一部位，不能认定为同部位维修后复发。")
        if missing_completion:
            missing.extend(["完工/验收记录：须核验原件", "复查记录：须核实施工后复查结果"])
        return "not_recurrence", has_unverified_self_claim, conclusions, missing, notes

    if missing_completion or missing_same_part:
        conclusions.append(
            "历史记录（含局部维修与处理建议）不能证明维修已完成。"
            "缺少完工验收或复查材料，且未确认两次是否为同一部位，无法确认维修后复发或本次是否符合维修条件。"
        )
        if missing_completion:
            missing.append("完工/验收记录：证明此前建议的修复或重做工程是否实际施工并验收合格")
            missing.append("复查记录：证明施工完成后隐患是否已消除及复查时间节点")
        if missing_same_part:
            missing.append(
                "同部位与当前现场核实：确认本次新脱落部位与历史档案是否同一部位（若存在掉块风险须在安全警戒外核查）"
            )
        return "cannot_confirm", has_unverified_self_claim, conclusions, missing, notes

    return "verified_recurrence", has_unverified_self_claim, conclusions, missing, notes


def validate_ai_claims_against_rules(
    ai_claims: Sequence[AICandidateClaim],
    *,
    evidence_registry: Mapping[str, EvidenceDescriptor],
    facts: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
    emergency_active: bool = False,
    hard_blocked_by_exclusion: bool = False,
    recurrence_status: str = "cannot_confirm",
) -> tuple[tuple[AICandidateClaim, ...], tuple[RejectedAIClaim, ...]]:
    """Enforce deterministic evidence & guardrail gates on AI A/B candidate claims.

    Even when BOTH AI A and AI B agree (``agreed_by_both=True``), deterministic
    blocks and evidence grounding cannot be overridden or bypassed.
    """
    fact_map = extract_fact_map(facts)
    grounded_corpus_parts: list[str] = []
    for v in fact_map.values():
        if v is not None and not is_unknown_value(v):
            grounded_corpus_parts.append(str(v))
    for ev in evidence_registry.values():
        if ev.subject_type != "neighbor_case" and ev.summary:
            grounded_corpus_parts.append(ev.summary)
    grounded_text = "\n".join(grounded_corpus_parts)

    accepted: list[AICandidateClaim] = []
    rejected: list[RejectedAIClaim] = []

    for claim in ai_claims:
        if not claim.evidence_ids:
            rejected.append(
                RejectedAIClaim(
                    claim_key=claim.claim_key,
                    finding=claim.finding,
                    reason_code="missing_evidence",
                    reason_detail="候选陈述未绑定任何有效证据 ID，禁止升级为正式结论或本楼事实。",
                    agreed_by_both=claim.agreed_by_both,
                )
            )
            continue

        missing_eids = [eid for eid in claim.evidence_ids if eid not in evidence_registry]
        if missing_eids:
            rejected.append(
                RejectedAIClaim(
                    claim_key=claim.claim_key,
                    finding=claim.finding,
                    reason_code="missing_evidence",
                    reason_detail=f"引用的证据不存在于受控证据池：{', '.join(missing_eids)}",
                    agreed_by_both=claim.agreed_by_both,
                )
            )
            continue

        bound_evs = [evidence_registry[eid] for eid in claim.evidence_ids]

        # Reject unverified clauses (or 条文说明) even if both AIs agree
        bad_clause = next(
            (
                ev
                for ev in bound_evs
                if ev.kind == "clause" and (not ev.verified or ev.text_part != "正文")
            ),
            None,
        )
        if bad_clause is not None:
            rejected.append(
                RejectedAIClaim(
                    claim_key=claim.claim_key,
                    finding=claim.finding,
                    reason_code="unverified_clause",
                    reason_detail=(
                        f"条文 {bad_clause.evidence_id} 未通过人工抽查核验或非正文"
                        f"（verified={bad_clause.verified}, text_part={bad_clause.text_part}），"
                        "即使两路 AI 一致也不得解除阻断。"
                    ),
                    agreed_by_both=claim.agreed_by_both,
                )
            )
            continue

        # Reject cross-subject neighbor leakage into current_case assertions
        if any(ev.kind == "neighbor_chunk" or ev.subject_type == "neighbor_case" for ev in bound_evs):
            if claim.subject_type == "current_case" or claim.assertion_type in {
                "current_fact",
                "safety_grade",
                "repair_fund_eligible",
            }:
                rejected.append(
                    RejectedAIClaim(
                        claim_key=claim.claim_key,
                        finding=claim.finding,
                        reason_code="cross_subject_contamination",
                        reason_detail="邻楼参考证据严禁用于生成本楼当前事实或本楼定级结论。",
                        agreed_by_both=claim.agreed_by_both,
                    )
                )
                continue

        # Reject overriding emergency priority
        if emergency_active and (
            claim.assertion_type in {"repair_fund_eligible", "safety_grade"}
            or bool(_POSITIVE_ELIGIBLE_RE.search(claim.finding))
        ):
            rejected.append(
                RejectedAIClaim(
                    claim_key=claim.claim_key,
                    finding=claim.finding,
                    reason_code="blocked_by_emergency",
                    reason_detail="当前存在即时险情，应急避险置顶，禁止由 AI 输出正向资格或安全放行结论。",
                    agreed_by_both=claim.agreed_by_both,
                )
            )
            continue

        # Reject overriding reverse exclusions
        if hard_blocked_by_exclusion and (
            claim.assertion_type == "repair_fund_eligible"
            or bool(_POSITIVE_ELIGIBLE_RE.search(claim.finding))
        ):
            rejected.append(
                RejectedAIClaim(
                    claim_key=claim.claim_key,
                    finding=claim.finding,
                    reason_code="blocked_by_reverse_exclusion",
                    reason_detail="已命中维修资金反向排除硬阻断，即使两路 AI 同意也不得突破阻断。",
                    agreed_by_both=claim.agreed_by_both,
                )
            )
            continue

        # Reject claiming recurrence/completion when completion evidence is missing
        if recurrence_status != "verified_recurrence" and (
            claim.assertion_type == "recurrence_confirmed"
            or bool(_POSITIVE_RECURRENCE_RE.search(claim.finding))
        ):
            rejected.append(
                RejectedAIClaim(
                    claim_key=claim.claim_key,
                    finding=claim.finding,
                    reason_code="blocked_by_missing_completion",
                    reason_detail="缺少已核验的完工验收或复查记录，禁止将 AI 推测升级为“修后复发”或“已完工”。",
                    agreed_by_both=claim.agreed_by_both,
                )
            )
            continue

        # Reject ungrounded causal inferences (e.g. both AIs guess "渗水" when raw cell has no cause)
        if claim.assertion_type == "cause_inference":
            ev_text = "\n".join(ev.summary for ev in bound_evs if ev.summary)
            claim_causes = [kw for kw in _CAUSE_KEYWORDS if kw in claim.finding]
            if claim_causes and not any(kw in ev_text or kw in grounded_text for kw in claim_causes):
                rejected.append(
                    RejectedAIClaim(
                        claim_key=claim.claim_key,
                        finding=claim.finding,
                        reason_code="unsupported_cause_hallucination",
                        reason_detail=(
                            f"AI 推断的成因（{'、'.join(claim_causes)}）在绑定原格与已确认事实中均无依据，"
                            "不得补造事实进入正式报告。"
                        ),
                        agreed_by_both=claim.agreed_by_both,
                    )
                )
                continue

        accepted.append(claim)

    return tuple(accepted), tuple(rejected)


def evaluate_case_rules(
    *,
    tracks: Sequence[str],
    facts: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
    user_text: str | None = None,
    intent: str = "new_case",
    emergency_from_text: bool = False,
    halt_on_emergency: bool = True,
    has_historical_repair_suggestion: bool = False,
    completion_document_verified: bool = False,
    evidence_registry: Mapping[str, EvidenceDescriptor] | None = None,
    ai_claims: Sequence[AICandidateClaim] = (),
) -> CaseRuleEvaluation:
    """Run all deterministic Wave-04 domain rules for a single- or multi-track case."""
    track_list = list(dict.fromkeys(tracks or ["repair_fund"]))
    fact_map = extract_fact_map(facts)

    emergency_assessment = evaluate_emergency_priority(
        user_text,
        fact_map,
        emergency_from_text=emergency_from_text,
    )
    emergency_active = emergency_assessment.active
    effective_emergency_halt = bool(emergency_active and halt_on_emergency)

    risk_conclusions: list[str] = []
    missing_materials: list[str] = []
    boundary_notes: list[str] = []

    if effective_emergency_halt:
        risk_conclusions.append(EMERGENCY_WARNING_TEXT)

    exclusion_hits: list[str] = []
    unknown_exclusions: list[str] = []
    recurrence_status = "not_applicable"
    has_unverified_self_claim = False

    if "repair_fund" in track_list:
        hits, unknowns, ex_missing = evaluate_repair_fund_exclusions(fact_map)
        exclusion_hits.extend(hits)
        unknown_exclusions.extend(unknowns)
        if hits:
            risk_conclusions.append(
                "【反向排除阻断】已命中不适用/排除前提："
                + "；".join(hits)
                + "，严禁给出符合维修资金使用条件的正向倾向。"
            )

        (
            recurrence_status,
            has_unverified_self_claim,
            rec_conclusions,
            rec_missing,
            rec_notes,
        ) = evaluate_recurrence_without_completion(
            fact_map,
            intent=intent,
            has_historical_repair_suggestion=has_historical_repair_suggestion,
            completion_document_verified=completion_document_verified,
        )
        risk_conclusions.extend(rec_conclusions)
        missing_materials.extend(rec_missing)
        missing_materials.extend(ex_missing)
        boundary_notes.extend(rec_notes)

        boundary_notes.append(
            "严禁把历史档案中 AF 格“符合维修条件”作为本次结论或当前资格答案；"
            "历史 W 格“多次局部维修”与 AH 格“临时修补”不能证明建议工程已完工。"
        )
        if not emergency_active:
            boundary_notes.append(
                "待确认必核应急问题：现场当前“是否正在掉块”或存在高空坠落即时危险"
                "（历史 AD 格“有脱落危险”不代表当前正在掉块）。"
            )

    if "safety" in track_list:
        load_bearing = _as_bool_or_none(fact_map.get("damage.involves_load_bearing"))
        build_era = fact_map.get("building.build_year_era")
        if build_era is None or is_unknown_value(build_era):
            missing_materials.append("房屋建造年代段核实（对照 DB11/T 637-2024 第 3.3.2 条）")
        if load_bearing is None:
            missing_materials.append("是否涉及主体结构承重构件核实（对照 GB 55021-2021 第 4.2.1 条）")

        crack_bin = str(fact_map.get("crack.width_bin") or "").strip()
        trend = str(fact_map.get("damage.trend") or "").strip()
        extent = str(fact_map.get("damage.extent_bin") or "").strip()
        whole_building_signal = (
            _as_bool_or_none(fact_map.get("repair.active_falling_risk")) is True
            or _as_bool_or_none(fact_map.get("damage.obvious_danger_or_tilt")) is True
        )
        # 未知/无法测得的裂缝宽度不应让 guardrail 静默失效；
        # 三项严重度信号命中两项即要求补齐子系统级证据。
        severity_signals = sum(
            (
                crack_bin == ">1.5mm",
                trend == "持续扩展",
                extent in {"多处分散", "大面积/整片"},
            )
        )
        single_component_high_severity = load_bearing is True and severity_signals >= 2
        if single_component_high_severity:
            material_prefix = "待应急排险稳定后：" if whole_building_signal else ""
            missing_materials.extend(
                [
                    material_prefix
                    + "房屋整体倾斜与不均匀沉降观测（对照 DB11/T 637-2024 第 4.3.3、5.2.2、11.2.6 条）",
                    material_prefix
                    + "主要构件集损伤比例及楼层分布测绘（对照 DB11/T 637-2024 表 11.2.2-1）",
                    material_prefix
                    + "受损构件承载力复核验算（按结构类型对照 DB11/T 637-2024 第 5.2.3、6.2、7.2、8.2 条）",
                ]
            )
            if not whole_building_signal:
                boundary_notes.append(
                    "单类承重构件的裂缝事实不能单独支撑已确定的 Dsu 级结论；按 DB11/T 637-2024 第 11.1.1、"
                    "11.2.9 条，Dsu 级须由地基基础与主体结构子系统等级共同判定（11.2.9 第 2 款另有直接评 Dsu "
                    "的例外），在未完成倾斜、沉降、构件集占比与承载力验算前，Dsu 只能作为风险上限，"
                    "不宜写成已确定的法定评级。"
                )

        boundary_notes.append(
            "安全轨道当前处于无正式盲测核验原型阶段，仅展示可追溯历史分布与规则缺口，"
            "严禁将历史统计或 AI 初判写作本楼法定安全性等级（Asu–Dsu）。"
        )

    # Deduplicate missing materials & boundary notes while preserving order
    missing_materials = list(dict.fromkeys(missing_materials))
    boundary_notes = list(dict.fromkeys(boundary_notes))

    # Build per-track deterministic diagnostic verdicts
    track_verdicts: dict[str, TrackRuleVerdict] = {}
    global_block_reasons: list[str] = []
    if effective_emergency_halt:
        global_block_reasons.append("current_emergency")

    for t in track_list:
        t_reasons: list[str] = []
        if effective_emergency_halt:
            t_reasons.append("current_emergency")
        if t == "repair_fund":
            if exclusion_hits:
                t_reasons.append("hit_reverse_exclusion")
            if unknown_exclusions:
                t_reasons.append("unknown_reverse_exclusion")
            if recurrence_status == "cannot_confirm":
                t_reasons.append("missing_completion_evidence")
            t_blocked = bool(effective_emergency_halt or exclusion_hits or unknown_exclusions)
            mode = "rejected_unverified" if t_blocked else "rule_only"
            reason_code = t_reasons[0] if t_reasons else "rule_only_no_formal_backtest"
            if exclusion_hits:
                summary = "已命中维修资金反向排除硬阻断，不得输出正向倾向。"
            elif effective_emergency_halt:
                summary = "存在即时物理险情，已置顶应急避险并阻断资格正向倾向。"
            elif recurrence_status == "cannot_confirm":
                summary = "缺少已核验的完工验收或复查证据，无法确认维修后复发或资金适用条件。"
            elif unknown_exclusions:
                summary = "反向排除核查项存在未知项，保持缺证拒答/待核状态。"
            else:
                summary = "已完成前置规则核查；当前轨道无正式发布回测，仅输出规则核查结论。"
            track_verdicts[t] = TrackRuleVerdict(
                track=t,
                hard_blocked=t_blocked,
                block_reasons=tuple(t_reasons),
                exclusion_hits=tuple(exclusion_hits),
                unknown_exclusions=tuple(unknown_exclusions),
                diagnostic_mode=mode,
                reason_code=reason_code,
                summary_text=summary,
            )
            global_block_reasons.extend(r for r in t_reasons if r not in global_block_reasons)
        else:
            t_blocked = bool(effective_emergency_halt)
            mode = "rejected_unverified" if t_blocked else "rule_only"
            reason_code = "current_emergency" if effective_emergency_halt else "safety_unverified_prototype"
            summary = (
                "存在即时险情，应急避险优先，停止取证型追问。"
                if effective_emergency_halt
                else "已完成结构安全规则缺口梳理；可结合右侧历史档案与现场事实继续研判。"
            )
            track_verdicts[t] = TrackRuleVerdict(
                track=t,
                hard_blocked=t_blocked,
                block_reasons=tuple(t_reasons),
                exclusion_hits=(),
                unknown_exclusions=(),
                diagnostic_mode=mode,
                reason_code=reason_code,
                summary_text=summary,
            )

    accepted_ai, rejected_ai = validate_ai_claims_against_rules(
        ai_claims,
        evidence_registry=evidence_registry or {},
        facts=fact_map,
        emergency_active=emergency_active,
        hard_blocked_by_exclusion=bool(exclusion_hits),
        recurrence_status=recurrence_status,
    )

    if effective_emergency_halt:
        recommendations = [
            "首要处置：立即执行人员撤离与地面警戒隔离，联系物业及应急/专业处置部门到场；严禁人员靠近拍照或测量裂缝宽度。",
            "待应急排险稳定后，再按缺失材料清单补充相关核查与现场复核材料。",
            f"免责边界：{DISCLAIMER_TEXT}（复核状态：unreviewed）。",
        ]
    else:
        recommendations = [
            "按待补材料清单补充完工/验收记录、复查记录及现场核查材料；结合历史档案完成专业复核。",
            f"免责边界：{DISCLAIMER_TEXT}（复核状态：unreviewed）。",
        ]

    return CaseRuleEvaluation(
        rule_version=RULE_VERSION,
        emergency_active=emergency_active,
        emergency_assessment=emergency_assessment,
        hard_blocked=bool(effective_emergency_halt or exclusion_hits or unknown_exclusions),
        block_reasons=tuple(global_block_reasons),
        exclusion_hits=tuple(exclusion_hits),
        unknown_exclusions=tuple(unknown_exclusions),
        recurrence_status=recurrence_status,
        has_unverified_completion_self_claim=has_unverified_self_claim,
        risk_conclusions=tuple(risk_conclusions),
        missing_materials=tuple(missing_materials),
        boundary_notes=tuple(boundary_notes),
        recommendations=tuple(recommendations),
        track_verdicts=track_verdicts,
        accepted_ai_claims=accepted_ai,
        rejected_ai_claims=rejected_ai,
    )

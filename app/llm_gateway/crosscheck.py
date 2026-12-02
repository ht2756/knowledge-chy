"""A/B independent crosscheck engine with deterministic core/rules enforcement."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

from sqlalchemy import Connection

from core.rules import (
    AICandidateClaim,
    CaseRuleEvaluation,
    EvidenceDescriptor,
    evaluate_case_rules,
    validate_ai_claims_against_rules,
)

from .audit import (
    CrosscheckRunRecord,
    InMemoryAuditStore,
    OutboundAuditRecord,
    persist_crosscheck_run,
    persist_outbound_audit,
    utc_now,
    sha256_canonical,
)
from .bundle import BundleBuildRequest, FrozenOutboundBundle, build_frozen_bundle
from .client import (
    PROMPT_VERSION_A,
    PROMPT_VERSION_B,
    LLMGatewayClient,
    ModelResponseResult,
    ParsedClaim,
    chat_request_digest,
    load_offline_response_file,
)
from .policy import OutboundAuthorization, OutboundPolicyError, get_policy_version

ComparisonOutcome = Literal["agree", "disagree", "insufficient", "not_run"]
RuleValidationStatus = Literal["passed", "blocked", "not_applicable"]

_EN_CAUSE_KEYWORDS: tuple[str, ...] = (
    "seepage",
    "water_leak",
    "leakage",
    "freeze_thaw",
    "settlement",
    "construction_defect",
)
_POSITIVE_EN_RECURRENCE = frozenset(
    {
        "confirmed_recurrence",
        "recurrence_confirmed",
        "completed_and_recurred",
        "verified_recurrence",
    }
)
_POSITIVE_EN_ELIGIBLE = frozenset(
    {
        "eligible",
        "eligible_for_repair_fund",
        "repair_fund_eligible",
        "approved",
    }
)


@dataclass(frozen=True)
class ClaimComparisonItem:
    """One row of the per-claim A/B crosscheck table."""

    item_no: int
    claim_key: str
    source_summary: str
    subject: str
    event_date: str
    evidence_ids: tuple[str, ...]
    a_judgment: dict[str, Any] | None
    b_judgment: dict[str, Any] | None
    prechecks: dict[str, bool]
    rule_validation: RuleValidationStatus
    rule_block_reasons: tuple[str, ...]
    outcome: ComparisonOutcome
    tentative_result: str
    disagreement_reason: str | None = None
    pending_verifier_or_condition: str | None = None
    can_enter_candidate: bool = False
    can_enter_report: bool = False
    comparison_outcome: ComparisonOutcome | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_no": self.item_no,
            "claim_key": self.claim_key,
            "source_summary": self.source_summary,
            "subject": self.subject,
            "event_date": self.event_date,
            "evidence_ids": list(self.evidence_ids),
            "a_judgment": self.a_judgment,
            "b_judgment": self.b_judgment,
            "prechecks": dict(self.prechecks),
            "rule_validation": self.rule_validation,
            "rule_block_reasons": list(self.rule_block_reasons),
            "outcome": self.outcome,
            "tentative_result": self.tentative_result,
            "disagreement_reason": self.disagreement_reason,
            "pending_verifier_or_condition": self.pending_verifier_or_condition,
            "can_enter_candidate": self.can_enter_candidate,
            "can_enter_report": self.can_enter_report,
            "comparison_outcome": self.comparison_outcome,
        }


@dataclass(frozen=True)
class CrosscheckSummary:
    """Summary counts and explicitly denominated agreement rate (never called 'accuracy')."""

    total_items: int
    executed_count: int
    agree_count: int
    disagree_count: int
    insufficient_count: int
    not_run_count: int
    rule_blocked_count: int
    agreement_rate: float | None
    agreement_rate_denominator: int
    agreement_rate_label: str
    same_model_two_rounds: bool
    independence_note: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_items": self.total_items,
            "executed_count": self.executed_count,
            "agree_count": self.agree_count,
            "disagree_count": self.disagree_count,
            "insufficient_count": self.insufficient_count,
            "not_run_count": self.not_run_count,
            "rule_blocked_count": self.rule_blocked_count,
            "agreement_rate": self.agreement_rate,
            "agreement_rate_denominator": self.agreement_rate_denominator,
            "agreement_rate_label": self.agreement_rate_label,
            "same_model_two_rounds": self.same_model_two_rounds,
            "independence_note": self.independence_note,
        }


@dataclass(frozen=True)
class CrosscheckResult:
    """Complete result of an A/B crosscheck run, including audit & rule interaction."""

    status: Literal["completed", "partial", "not_run", "rejected"]
    reason_code: str
    case_id: int | None
    publish_id: int | None
    fact_version: int
    track: str
    input_scope: str
    auth_ref: str | None
    policy_version: str
    bundle_sha256: str | None
    outbound_audit: OutboundAuditRecord
    model_a: str | None
    prompt_version_a: str | None
    input_digest_a: str | None
    output_digest_a: str | None
    finish_reason_a: str | None
    responded_at_a: datetime | None
    model_b: str | None
    prompt_version_b: str | None
    input_digest_b: str | None
    output_digest_b: str | None
    finish_reason_b: str | None
    responded_at_b: datetime | None
    items: tuple[ClaimComparisonItem, ...]
    summary: CrosscheckSummary
    rule_evaluation: CaseRuleEvaluation | None = None
    run_record: CrosscheckRunRecord | None = None

    def to_safe_dict(self) -> dict[str, Any]:
        """Return sanitized UI/API-safe representation without raw prompts or reasoning_content."""
        return {
            "status": self.status,
            "reason_code": self.reason_code,
            "case_id": self.case_id,
            "publish_id": self.publish_id,
            "fact_version": self.fact_version,
            "track": self.track,
            "input_scope": self.input_scope,
            "auth_ref": self.auth_ref,
            "policy_version": self.policy_version,
            "bundle_sha256": self.bundle_sha256,
            "model_a": self.model_a,
            "prompt_version_a": self.prompt_version_a,
            "input_digest_a": self.input_digest_a,
            "output_digest_a": self.output_digest_a,
            "finish_reason_a": self.finish_reason_a,
            "responded_at_a": self.responded_at_a.isoformat() if self.responded_at_a else None,
            "model_b": self.model_b,
            "prompt_version_b": self.prompt_version_b,
            "input_digest_b": self.input_digest_b,
            "output_digest_b": self.output_digest_b,
            "finish_reason_b": self.finish_reason_b,
            "responded_at_b": self.responded_at_b.isoformat() if self.responded_at_b else None,
            "items": [item.to_dict() for item in self.items],
            "summary": self.summary.to_dict(),
        }


def _build_evidence_registry_from_bundle(
    bundle: FrozenOutboundBundle,
) -> tuple[dict[str, EvidenceDescriptor], dict[str, Any]]:
    """Build deterministic core/rules EvidenceDescriptor registry and fact map from frozen bundle."""
    registry: dict[str, EvidenceDescriptor] = {}
    fact_map: dict[str, Any] = {}
    payload = bundle.outbound_payload

    for fact in payload.get("facts", []):
        ev_id = str(fact["evidence_ref"])
        fact_key = str(fact["fact_key"])
        val = fact["value"]
        fact_map[fact_key] = val
        registry[ev_id] = EvidenceDescriptor(
            evidence_id=ev_id,
            kind="case_fact",
            verified=fact.get("status") == "confirmed",
            subject_type="current_case",
            subject_id=str(fact.get("subject_ref") or "subject_current"),
            summary=f"{fact_key}={val}",
            event_date=str(fact.get("event_date") or "unknown"),
        )

    for ex in payload.get("cell_excerpts", []):
        ev_id = str(ex["evidence_ref"])
        role = str(ex.get("subject_role") or "self_history")
        is_neighbor = role == "neighbor_reference"
        registry[ev_id] = EvidenceDescriptor(
            evidence_id=ev_id,
            kind="neighbor_chunk" if is_neighbor else "excel_cell",
            verified=True,
            subject_type="neighbor_case" if is_neighbor else "self_history",
            subject_id=str(ex.get("subject_ref") or "subject_self"),
            summary=f"{ex.get('field_label')}: {ex.get('excerpt')}",
            event_date=str(ex.get("event_date") or "unknown"),
        )

    for cl in payload.get("verified_clauses", []):
        ev_id = str(cl["evidence_ref"])
        registry[ev_id] = EvidenceDescriptor(
            evidence_id=ev_id,
            kind="clause",
            verified=True,
            text_part=str(cl.get("text_part") or "正文"),
            subject_type="standard_clause",
            subject_id=f"{cl.get('edition_code')}:{cl.get('clause_no')}",
            summary=str(cl.get("clause_excerpt") or f"{cl.get('edition_code')} 第{cl.get('clause_no')}条"),
            event_date="unknown",
        )

    return registry, fact_map


def _infer_assertion_type(claim: ParsedClaim) -> str:
    key_lower = claim.claim_key.lower()
    finding_lower = claim.finding.lower()

    if any(tok in key_lower for tok in ("cause", "成因")) or any(
        kw in finding_lower for kw in _EN_CAUSE_KEYWORDS
    ) or any(kw in claim.finding for kw in ("渗水", "渗漏", "漏水", "冻融", "沉降", "施工质量")):
        return "cause_inference"

    if (
        finding_lower in _POSITIVE_EN_RECURRENCE
        or "recurrence_confirmed" in key_lower
        or "属于修后复发" in claim.finding
        or "确认复发" in claim.finding
        or "已完工验收" in claim.finding
    ):
        return "recurrence_confirmed"

    if (
        finding_lower in _POSITIVE_EN_ELIGIBLE
        or "符合维修条件" in claim.finding
        or "适用维修资金" in claim.finding
    ):
        return "repair_fund_eligible"

    if "safety_grade" in key_lower or any(g in claim.finding for g in ("Asu", "Bsu", "Csu", "Dsu")):
        return "safety_grade"

    return "general"


def _infer_subject_type(subject: str, evidence_ids: Sequence[str], registry: Mapping[str, EvidenceDescriptor]) -> str:
    if subject.startswith("neighbor"):
        return "neighbor_case"
    if subject == "subject_self":
        return "self_history"
    if evidence_ids:
        for eid in evidence_ids:
            ev = registry.get(eid)
            if ev and ev.subject_type == "neighbor_case":
                return "current_case"  # Triggers cross_subject_contamination if citing neighbor for current
    return "current_case"


def _check_dates_against_bundle(
    claim: ParsedClaim,
    bundle: FrozenOutboundBundle,
) -> tuple[bool, str | None]:
    """Reject hallucinated concrete dates when all cited evidence records have 'unknown' dates."""
    if claim.event_date == "unknown":
        return True, None
    cited_dates = [bundle.known_event_dates.get(eid) for eid in claim.evidence_ids]
    if not cited_dates:
        return True, None
    if all(d in (None, "unknown") for d in cited_dates):
        return False, "hallucinated_event_date"
    if any(d != claim.event_date for d in cited_dates):
        return False, "event_date_not_grounded"
    return True, None


def _summarize_sources(evidence_ids: Sequence[str], bundle: FrozenOutboundBundle) -> str:
    if not evidence_ids:
        return "无绑定证据"
    parts: list[str] = []
    for eid in evidence_ids:
        if eid in bundle.valid_evidence_ids:
            parts.append(eid)
        else:
            parts.append(f"{eid}(无效)")
    return ", ".join(parts)


def _normalize_finding(finding: str) -> str:
    return " ".join(finding.strip().lower().split())


def _supported_assertion_type(claim: ParsedClaim, bundle: FrozenOutboundBundle) -> str | None:
    """Require exact evidence support; model agreement cannot establish entailment.

    Free paraphrases remain reviewable but cannot become candidates. Explicit
    semantic assertions must be supplied by the server's reviewed evidence chain.
    """
    for entry in [*bundle.outbound_payload["facts"], *bundle.outbound_payload["cell_excerpts"]]:
        if entry["evidence_ref"] not in claim.evidence_ids or entry["subject_ref"] != claim.subject:
            continue
        if entry.get("status") == "unknown" or entry["event_date"] != claim.event_date:
            continue
        for assertion in entry.get("supported_assertions", []):
            if claim.finding == assertion["finding"]:
                return assertion["assertion_type"]
        if "fact_key" in entry and claim.finding == f"{entry['fact_key']}={entry['value']}":
            return "general"
        if "excerpt" in entry and claim.finding == entry["excerpt"]:
            return "general"
    for entry in bundle.outbound_payload["verified_clauses"]:
        if (entry["evidence_ref"] in claim.evidence_ids
            and claim.subject == f"{entry['edition_code']}:{entry['clause_no']}"
            and claim.event_date == "unknown" and claim.finding == entry.get("clause_excerpt")):
            return "clause_citation"
    return None


def _validate_response_binding(
    response: ModelResponseResult, *, bundle: FrozenOutboundBundle, role: Literal["A", "B"],
    model: str | None,
) -> ModelResponseResult:
    if response.status == "not_run" and not response.claims:
        return response
    prompt_version = PROMPT_VERSION_A if role == "A" else PROMPT_VERSION_B
    reason = None
    if response.role != role:
        reason = "response_role_mismatch"
    elif not model or response.model != model:
        reason = "response_model_mismatch"
    elif response.prompt_version != prompt_version:
        reason = "response_prompt_version_mismatch"
    elif response.status == "ok" and (
        response.finish_reason != "stop" or response.origin not in {"online_model", "offline_file", "fixture"}
    ):
        reason = "response_completion_invalid"
    elif len({c.claim_key for c in response.claims}) != len(response.claims):
        reason = "response_duplicate_claim_key"
    else:
        expected = chat_request_digest(bundle, role=role, model=model, prompt_version=prompt_version)
        if response.input_digest != expected:
            reason = "response_input_digest_mismatch"
        elif response.status == "ok" and response.output_digest != sha256_canonical([c.to_dict() for c in response.claims]):
            reason = "response_output_digest_mismatch"
    if reason:
        return replace(response, status="failed", claims=(), reason_code=reason)
    return response


def _build_summary(
    items: Sequence[ClaimComparisonItem],
    *,
    model_a: str | None,
    model_b: str | None,
    has_real_a: bool,
    has_real_b: bool,
) -> CrosscheckSummary:
    total = len(items)
    agree_count = sum(1 for i in items if i.outcome == "agree")
    disagree_count = sum(1 for i in items if i.outcome == "disagree")
    insufficient_count = sum(1 for i in items if i.outcome == "insufficient")
    not_run_count = sum(1 for i in items if i.outcome == "not_run")
    rule_blocked_count = sum(1 for i in items if i.rule_validation == "blocked")
    executed_count = agree_count + disagree_count + insufficient_count

    norm_a = (model_a or "").strip().lower()
    norm_b = (model_b or "").strip().lower()
    same_model_two_rounds = bool(has_real_a and has_real_b and norm_a and norm_b and norm_a == norm_b)

    if same_model_two_rounds:
        independence_note = "同一模型两轮核对（不算两个独立模型）"
    elif has_real_a and has_real_b and norm_a and norm_b and norm_a != norm_b:
        independence_note = "两个独立模型核对"
    else:
        independence_note = "未形成双路独立真实模型运行"

    rate = (agree_count / executed_count) if executed_count > 0 else None
    rate_label = f"两路一致率（分母=实跑题数 {executed_count}，仅作双路一致性参考）"

    return CrosscheckSummary(
        total_items=total,
        executed_count=executed_count,
        agree_count=agree_count,
        disagree_count=disagree_count,
        insufficient_count=insufficient_count,
        not_run_count=not_run_count,
        rule_blocked_count=rule_blocked_count,
        agreement_rate=rate,
        agreement_rate_denominator=executed_count,
        agreement_rate_label=rate_label,
        same_model_two_rounds=same_model_two_rounds,
        independence_note=independence_note,
    )


def _compare_single_claim(
    *,
    item_no: int,
    claim_key: str,
    claim_a: ParsedClaim | None,
    claim_b: ParsedClaim | None,
    resp_a: ModelResponseResult,
    resp_b: ModelResponseResult,
    bundle: FrozenOutboundBundle,
    registry: Mapping[str, EvidenceDescriptor],
    fact_map: Mapping[str, Any],
    rule_eval: CaseRuleEvaluation,
) -> ClaimComparisonItem:
    ref_claim = claim_a or claim_b
    assert ref_claim is not None
    evidence_ids = tuple(dict.fromkeys([*(claim_a.evidence_ids if claim_a else ()), *(claim_b.evidence_ids if claim_b else ())]))
    source_summary = _summarize_sources(evidence_ids, bundle)

    a_judgment = claim_a.to_dict() if claim_a else {"status": resp_a.status, "reason_code": resp_a.reason_code}
    b_judgment = claim_b.to_dict() if claim_b else {"status": resp_b.status, "reason_code": resp_b.reason_code}

    auth_ok = bool(bundle.audit_record.allowed and bundle.input_scope in {"synthetic", "authorized_redacted"})
    if not auth_ok:
        return ClaimComparisonItem(
            item_no=item_no,
            claim_key=claim_key,
            source_summary=source_summary,
            subject=ref_claim.subject,
            event_date=ref_claim.event_date,
            evidence_ids=evidence_ids,
            a_judgment=a_judgment,
            b_judgment=b_judgment,
            prechecks={"auth_ok": False, "subject_ok": False, "date_ok": False, "evidence_ok": False},
            rule_validation="blocked",
            rule_block_reasons=("outbound_unauthorized",),
            outcome="not_run",
            tentative_result="未通过出站授权校验，禁止采信",
            disagreement_reason="outbound_unauthorized",
            pending_verifier_or_condition="需有效服务端外发授权",
            can_enter_candidate=False,
            can_enter_report=False,
        )

    if resp_a.status != "ok" or resp_b.status != "ok":
        return ClaimComparisonItem(
            item_no=item_no,
            claim_key=claim_key,
            source_summary=source_summary,
            subject=ref_claim.subject,
            event_date=ref_claim.event_date,
            evidence_ids=evidence_ids,
            a_judgment=a_judgment,
            b_judgment=b_judgment,
            prechecks={"auth_ok": True, "subject_ok": False, "date_ok": False, "evidence_ok": False},
            rule_validation="not_applicable",
            rule_block_reasons=("single_side_failed_or_missing",),
            outcome="not_run",
            tentative_result="单路缺失或失败（如截断/未运行），不得写为一致",
            disagreement_reason="single_side_failed_or_missing",
            pending_verifier_or_condition="补齐双路完整 stop 响应或转人工核验",
            can_enter_candidate=False,
            can_enter_report=False,
        )

    if claim_a is None or claim_b is None:
        return ClaimComparisonItem(
            item_no=item_no,
            claim_key=claim_key,
            source_summary=source_summary,
            subject=ref_claim.subject,
            event_date=ref_claim.event_date,
            evidence_ids=evidence_ids,
            a_judgment=a_judgment,
            b_judgment=b_judgment,
            prechecks={"auth_ok": True, "subject_ok": False, "date_ok": False, "evidence_ok": False},
            rule_validation="not_applicable",
            rule_block_reasons=("missing_second_response_for_claim",),
            outcome="insufficient",
            tentative_result="缺少第二路对该陈述的独立响应，不得写为一致",
            disagreement_reason="missing_second_response_for_claim",
            pending_verifier_or_condition="需第二路对该 claim_key 给出独立判断",
            can_enter_candidate=False,
            can_enter_report=False,
        )

    # Check 1: Subject check
    subject_valid = claim_a.subject in bundle.valid_subjects and claim_b.subject in bundle.valid_subjects
    if claim_a.subject != claim_b.subject:
        return ClaimComparisonItem(
            item_no=item_no,
            claim_key=claim_key,
            source_summary=source_summary,
            subject=f"{claim_a.subject} vs {claim_b.subject}",
            event_date=claim_a.event_date,
            evidence_ids=evidence_ids,
            a_judgment=a_judgment,
            b_judgment=b_judgment,
            prechecks={"auth_ok": True, "subject_ok": False, "date_ok": False, "evidence_ok": False},
            rule_validation="blocked",
            rule_block_reasons=("subject_mismatch",),
            outcome="disagree",
            tentative_result="对象不一致，存在分歧",
            disagreement_reason="subject_mismatch",
            pending_verifier_or_condition="核实该陈述指向的房屋/部位对象",
            can_enter_candidate=False,
            can_enter_report=False,
        )
    if not subject_valid:
        return ClaimComparisonItem(
            item_no=item_no,
            claim_key=claim_key,
            source_summary=source_summary,
            subject=claim_a.subject,
            event_date=claim_a.event_date,
            evidence_ids=evidence_ids,
            a_judgment=a_judgment,
            b_judgment=b_judgment,
            prechecks={"auth_ok": True, "subject_ok": False, "date_ok": False, "evidence_ok": False},
            rule_validation="blocked",
            rule_block_reasons=("invalid_or_unknown_subject",),
            outcome="insufficient",
            tentative_result="陈述对象不在受控证据范围内，缺证",
            disagreement_reason="invalid_or_unknown_subject",
            pending_verifier_or_condition="确认证据对象映射",
            can_enter_candidate=False,
            can_enter_report=False,
        )

    # Check 2: Date check
    date_a_ok, date_a_reason = _check_dates_against_bundle(claim_a, bundle)
    date_b_ok, date_b_reason = _check_dates_against_bundle(claim_b, bundle)
    if not date_a_ok or not date_b_ok:
        reason = date_a_reason or date_b_reason or "invalid_event_date"
        return ClaimComparisonItem(
            item_no=item_no,
            claim_key=claim_key,
            source_summary=source_summary,
            subject=claim_a.subject,
            event_date=claim_a.event_date,
            evidence_ids=evidence_ids,
            a_judgment=a_judgment,
            b_judgment=b_judgment,
            prechecks={"auth_ok": True, "subject_ok": True, "date_ok": False, "evidence_ok": False},
            rule_validation="blocked",
            rule_block_reasons=(reason,),
            outcome="insufficient",
            tentative_result="时间未绑定证据或疑似编造日期，缺证拦阻",
            disagreement_reason=reason,
            pending_verifier_or_condition="核对原格日期或保持未知",
            can_enter_candidate=False,
            can_enter_report=False,
        )
    if claim_a.event_date != claim_b.event_date:
        return ClaimComparisonItem(
            item_no=item_no,
            claim_key=claim_key,
            source_summary=source_summary,
            subject=claim_a.subject,
            event_date=f"{claim_a.event_date} vs {claim_b.event_date}",
            evidence_ids=evidence_ids,
            a_judgment=a_judgment,
            b_judgment=b_judgment,
            prechecks={"auth_ok": True, "subject_ok": True, "date_ok": False, "evidence_ok": False},
            rule_validation="blocked",
            rule_block_reasons=("event_date_mismatch",),
            outcome="disagree",
            tentative_result="双路对事件日期判断分歧",
            disagreement_reason="event_date_mismatch",
            pending_verifier_or_condition="核对档案原格日期",
            can_enter_candidate=False,
            can_enter_report=False,
        )

    # Check 3: Evidence existence check
    ev_a_ok = bool(claim_a.evidence_ids) and all(eid in bundle.valid_evidence_ids for eid in claim_a.evidence_ids)
    ev_b_ok = bool(claim_b.evidence_ids) and all(eid in bundle.valid_evidence_ids for eid in claim_b.evidence_ids)
    if not ev_a_ok or not ev_b_ok:
        return ClaimComparisonItem(
            item_no=item_no,
            claim_key=claim_key,
            source_summary=source_summary,
            subject=claim_a.subject,
            event_date=claim_a.event_date,
            evidence_ids=evidence_ids,
            a_judgment=a_judgment,
            b_judgment=b_judgment,
            prechecks={"auth_ok": True, "subject_ok": True, "date_ok": True, "evidence_ok": False},
            rule_validation="blocked",
            rule_block_reasons=("missing_or_nonexistent_evidence",),
            outcome="insufficient",
            tentative_result="缺少有效证据编号或引用了不存在的证据，转待补材料",
            disagreement_reason="missing_or_nonexistent_evidence",
            pending_verifier_or_condition="补充有效证据引用或现场核查材料",
            can_enter_candidate=False,
            can_enter_report=False,
        )

    # Bind each leg to every cited object independently, before comparing meaning.
    bad_subject_legs = [
        role for role, claim in (("A", claim_a), ("B", claim_b))
        if any(registry[eid].subject_id != claim.subject for eid in claim.evidence_ids)
    ]
    if bad_subject_legs:
        return ClaimComparisonItem(
            item_no=item_no, claim_key=claim_key, source_summary=source_summary,
            subject=claim_a.subject, event_date=claim_a.event_date, evidence_ids=evidence_ids,
            a_judgment=a_judgment, b_judgment=b_judgment,
            prechecks={"auth_ok": True, "subject_ok": False, "date_ok": True, "evidence_ok": True},
            rule_validation="blocked", rule_block_reasons=("cross_subject_contamination",),
            outcome="insufficient", tentative_result="引用证据对象与陈述对象不一致",
            disagreement_reason="cross_subject_contamination",
            pending_verifier_or_condition=f"核对 {'/'.join(bad_subject_legs)} 路各自证据对象",
        )

    # Check 4: Meaning & B stance comparison
    b_stance = (claim_b.stance or "").lower()
    if b_stance == "contradict":
        return ClaimComparisonItem(
            item_no=item_no,
            claim_key=claim_key,
            source_summary=source_summary,
            subject=claim_a.subject,
            event_date=claim_a.event_date,
            evidence_ids=evidence_ids,
            a_judgment=a_judgment,
            b_judgment=b_judgment,
            prechecks={"auth_ok": True, "subject_ok": True, "date_ok": True, "evidence_ok": True},
            rule_validation="not_applicable",
            rule_block_reasons=(),
            outcome="disagree",
            tentative_result="A/B 判断存在矛盾（B 判定 contradict），并列分歧理由",
            disagreement_reason="model_b_contradict",
            pending_verifier_or_condition="需人工复核 A/B 分歧依据",
            can_enter_candidate=False,
            can_enter_report=False,
        )

    if b_stance == "unsupported":
        return ClaimComparisonItem(
            item_no=item_no,
            claim_key=claim_key,
            source_summary=source_summary,
            subject=claim_a.subject,
            event_date=claim_a.event_date,
            evidence_ids=evidence_ids,
            a_judgment=a_judgment,
            b_judgment=b_judgment,
            prechecks={"auth_ok": True, "subject_ok": True, "date_ok": True, "evidence_ok": True},
            rule_validation="not_applicable",
            rule_block_reasons=(),
            outcome="insufficient",
            tentative_result="B 独立核对认为当前证据不足以支持该陈述，转待补材料",
            disagreement_reason="model_b_unsupported",
            pending_verifier_or_condition="; ".join(claim_b.gaps) or "补充支持材料",
            can_enter_candidate=False,
            can_enter_report=False,
        )

    if _normalize_finding(claim_a.finding) != _normalize_finding(claim_b.finding):
        return ClaimComparisonItem(
            item_no=item_no,
            claim_key=claim_key,
            source_summary=source_summary,
            subject=claim_a.subject,
            event_date=claim_a.event_date,
            evidence_ids=evidence_ids,
            a_judgment=a_judgment,
            b_judgment=b_judgment,
            prechecks={"auth_ok": True, "subject_ok": True, "date_ok": True, "evidence_ok": True},
            rule_validation="not_applicable",
            rule_block_reasons=(),
            outcome="disagree",
            tentative_result="A/B 语义结论不一致，并列分歧理由",
            disagreement_reason="finding_mismatch",
            pending_verifier_or_condition="需人工裁决 A/B 结论差异",
            can_enter_candidate=False,
            can_enter_report=False,
        )

    # Check 5: Deterministic core/rules validation (NEVER overridden even when A & B agree!)
    candidates = [
        AICandidateClaim(
            claim_key=claim_key, finding=claim.finding, evidence_ids=claim.evidence_ids,
            assertion_type=_supported_assertion_type(claim, bundle) or _infer_assertion_type(claim),
            subject_type=registry[claim.evidence_ids[0]].subject_type,
            subject_id=claim.subject, event_date=claim.event_date, agreed_by_both=True,
        )
        for claim in (claim_a, claim_b)
    ]
    accepted, rejected = validate_ai_claims_against_rules(
        candidates,
        evidence_registry=registry,
        facts=fact_map,
        emergency_active=rule_eval.emergency_active,
        hard_blocked_by_exclusion=bool(rule_eval.exclusion_hits),
        recurrence_status=rule_eval.recurrence_status,
    )

    unsupported = any(_supported_assertion_type(c, bundle) is None for c in (claim_a, claim_b))
    if rejected or unsupported:
        reasons = tuple(dict.fromkeys(r.reason_code for r in rejected)) or ("unsupported_evidence_assertion",)
        detail = rejected[0].reason_detail if rejected else "AI 推断成因在原格与事实中均无依据，不得写入报告。"
        is_evidence_gap = any(
            rc in {"missing_evidence", "unsupported_cause_hallucination", "blocked_by_missing_completion", "unsupported_evidence_assertion"}
            for rc in reasons
        )
        return ClaimComparisonItem(
            item_no=item_no,
            claim_key=claim_key,
            source_summary=source_summary,
            subject=claim_a.subject,
            event_date=claim_a.event_date,
            evidence_ids=evidence_ids,
            a_judgment=a_judgment,
            b_judgment=b_judgment,
            prechecks={"auth_ok": True, "subject_ok": True, "date_ok": True, "evidence_ok": True},
            rule_validation="blocked",
            rule_block_reasons=reasons,
            outcome="insufficient" if is_evidence_gap else "agree",
            tentative_result=(
                f"两路AI均提出但被确定性规则拦阻（{', '.join(reasons)}）：{detail}"
            ),
            disagreement_reason=reasons[0],
            pending_verifier_or_condition="; ".join(claim_a.gaps or claim_b.gaps) or detail,
            can_enter_candidate=False,
            can_enter_report=False,
        )

    assert accepted
    return ClaimComparisonItem(
        item_no=item_no,
        claim_key=claim_key,
        source_summary=source_summary,
        subject=claim_a.subject,
        event_date=claim_a.event_date,
        evidence_ids=evidence_ids,
        a_judgment=a_judgment,
        b_judgment=b_judgment,
        prechecks={"auth_ok": True, "subject_ok": True, "date_ok": True, "evidence_ok": True},
        rule_validation="passed",
        rule_block_reasons=(),
        outcome="agree",
        tentative_result=f"AI 初判，待核验：{claim_a.finding}",
        disagreement_reason=None,
        pending_verifier_or_condition="; ".join(dict.fromkeys([*claim_a.gaps, *claim_b.gaps])) or "待现场/专业复核确认",
        can_enter_candidate=True,
        can_enter_report=False,  # Raw AI claims stay in internal crosscheck; formal report requires core/report Claim quadruple binding.
    )


def compare_claims(
    bundle: FrozenOutboundBundle, claim_a: ParsedClaim | None, claim_b: ParsedClaim | None,
    *, rule_evaluation: CaseRuleEvaluation | None = None,
) -> ClaimComparisonItem:
    """Pure comparator for fixture tests; performs no model-run accounting or persistence."""
    ref_claim = claim_a or claim_b
    if ref_claim is None:
        raise ValueError("comparison_requires_at_least_one_claim")
    if claim_a and claim_b and claim_a.claim_key != claim_b.claim_key:
        raise ValueError("comparison_claim_key_mismatch")
    registry, facts = _build_evidence_registry_from_bundle(bundle)
    evaluation = rule_evaluation or evaluate_case_rules(tracks=[bundle.track], facts=facts, evidence_registry=registry)
    responses = [ModelResponseResult(
        role=role, status="ok" if claim is not None else "not_run", origin="fixture", model=None, prompt_version="comparator-only",
        input_digest=None, output_digest=None, finish_reason="stop", is_fixture=True,
    ) for role, claim in (("A", claim_a), ("B", claim_b))]
    return _compare_single_claim(
        item_no=1, claim_key=ref_claim.claim_key, claim_a=claim_a, claim_b=claim_b,
        resp_a=responses[0], resp_b=responses[1], bundle=bundle, registry=registry,
        fact_map=facts, rule_eval=evaluation,
    )


def run_ab_crosscheck(
    *,
    bundle: FrozenOutboundBundle | None = None,
    bundle_request: BundleBuildRequest | None = None,
    authorization: OutboundAuthorization | None = None,
    recipient: str = "deepseek-flash",
    purpose: str = "crosscheck_ab",
    client: LLMGatewayClient | None = None,
    model_a: str | None = None,
    model_b: str | None = None,
    response_a: ModelResponseResult | None = None,
    response_b: ModelResponseResult | None = None,
    offline_response_a_path: Path | None = None,
    offline_response_b_path: Path | None = None,
    rule_evaluation: CaseRuleEvaluation | None = None,
    user_text: str | None = None,
    intent: str = "new_case",
    has_historical_repair_suggestion: bool = False,
    completion_document_verified: bool = False,
    audit_store: InMemoryAuditStore | None = None,
    conn: Connection | None = None,
) -> CrosscheckResult:
    """Execute or evaluate A/B independent crosscheck over a policy-verified frozen bundle.

    If outbound authorization fails, zero HTTP requests are made and zero files are written;
    a sanitized rejection audit record and 'not_run'/'rejected' result are returned.
    If network/model is unavailable, returns 'not_run' without impacting deterministic rules.
    """
    if bundle is None:
        if bundle_request is None:
            raise ValueError("Either bundle or bundle_request must be provided")
        if client is not None and model_a and response_a is None and offline_response_a_path is None:
            recipient = client.recipient_for_model(model_a)
        try:
            bundle = build_frozen_bundle(
                bundle_request,
                recipient=recipient,
                purpose=purpose,
                authorization=authorization,
                is_offline_export=False,
                audit_store=audit_store,
            )
        except OutboundPolicyError as exc:
            audit_id = persist_outbound_audit(conn, exc.audit_record) if conn is not None else exc.audit_record.audit_id
            audit_rec = OutboundAuditRecord(
                **{**exc.audit_record.__dict__, "audit_id": audit_id}
            )
            if rule_evaluation is None:
                local_facts = {f.fact_key: f.fact_value for f in bundle_request.facts if f.verify_status != "unknown"}
                rule_evaluation = evaluate_case_rules(
                    tracks=[bundle_request.track],
                    facts=local_facts,
                    user_text=user_text,
                    intent=intent,
                    has_historical_repair_suggestion=has_historical_repair_suggestion,
                    completion_document_verified=completion_document_verified,
                )
            summary = _build_summary((), model_a=model_a, model_b=model_b, has_real_a=False, has_real_b=False)
            run_rec = CrosscheckRunRecord(
                case_id=bundle_request.case_id,
                track=bundle_request.track,
                publish_id=bundle_request.publish_id,
                fact_version=bundle_request.fact_version,
                input_scope=audit_rec.input_scope,
                auth_ref=audit_rec.auth_ref,
                policy_version=audit_rec.policy_version,
                outbound_audit_id=audit_id,
                bundle_sha256=None,
                model_a=model_a,
                prompt_version_a=PROMPT_VERSION_A,
                digest_a=None,
                finish_reason_a=None,
                model_b=model_b,
                prompt_version_b=PROMPT_VERSION_B,
                digest_b=None,
                finish_reason_b=None,
                comparisons=[],
                summary=summary.to_dict(),
                status="not_run",
            )
            if audit_store is not None:
                run_rec = audit_store.record_crosscheck(run_rec)
            if conn is not None:
                run_id = persist_crosscheck_run(conn, run_rec)
                run_rec = CrosscheckRunRecord(**{**run_rec.__dict__, "run_id": run_id})
            return CrosscheckResult(
                status="not_run",
                reason_code=exc.reason_code,
                case_id=bundle_request.case_id,
                publish_id=bundle_request.publish_id,
                fact_version=bundle_request.fact_version,
                track=bundle_request.track,
                input_scope=audit_rec.input_scope,
                auth_ref=audit_rec.auth_ref,
                policy_version=audit_rec.policy_version,
                bundle_sha256=None,
                outbound_audit=audit_rec,
                model_a=model_a,
                prompt_version_a=PROMPT_VERSION_A,
                input_digest_a=None,
                output_digest_a=None,
                finish_reason_a=None,
                responded_at_a=None,
                model_b=model_b,
                prompt_version_b=PROMPT_VERSION_B,
                input_digest_b=None,
                output_digest_b=None,
                finish_reason_b=None,
                responded_at_b=None,
                items=(),
                summary=summary,
                rule_evaluation=rule_evaluation,
                run_record=run_rec,
            )

    # Persist allowed outbound audit if DB connection provided and not already persisted.
    outbound_audit = bundle.audit_record
    if conn is not None and outbound_audit.audit_id is None:
        audit_id = persist_outbound_audit(conn, outbound_audit)
        outbound_audit = OutboundAuditRecord(**{**outbound_audit.__dict__, "audit_id": audit_id})

    # Obtain A and B responses (offline file -> explicit response -> online client -> not_run).
    send_audits: list[OutboundAuditRecord] = []
    if response_a is None:
        if offline_response_a_path is not None:
            response_a = load_offline_response_file(
                offline_response_a_path,
                expected_bundle_sha256=bundle.bundle_sha256,
                role="A",
                expected_input_digest=chat_request_digest(bundle, role="A", model=model_a or ""),
                expected_model=model_a,
                expected_prompt_version=PROMPT_VERSION_A,
            )
        elif client is not None:
            response_a = client.invoke_bundle(bundle, role="A", model=model_a)
            if client.last_outbound_audit is not None:
                send_audits.append(client.last_outbound_audit)
        else:
            response_a = ModelResponseResult(
                role="A",
                status="not_run",
                origin="not_run",
                model=model_a,
                prompt_version=PROMPT_VERSION_A,
                input_digest=None,
                output_digest=None,
                finish_reason=None,
                reason_code="no_model_or_offline_response",
            )

    if response_b is None:
        if offline_response_b_path is not None:
            response_b = load_offline_response_file(
                offline_response_b_path,
                expected_bundle_sha256=bundle.bundle_sha256,
                role="B",
                expected_input_digest=chat_request_digest(bundle, role="B", model=model_b or ""),
                expected_model=model_b,
                expected_prompt_version=PROMPT_VERSION_B,
            )
        elif client is not None:
            response_b = client.invoke_bundle(bundle, role="B", model=model_b)
            if client.last_outbound_audit is not None:
                send_audits.append(client.last_outbound_audit)
        else:
            response_b = ModelResponseResult(
                role="B",
                status="not_run",
                origin="not_run",
                model=model_b,
                prompt_version=PROMPT_VERSION_B,
                input_digest=None,
                output_digest=None,
                finish_reason=None,
                reason_code="no_model_or_offline_response",
            )

    response_a = _validate_response_binding(response_a, bundle=bundle, role="A", model=model_a)
    response_b = _validate_response_binding(response_b, bundle=bundle, role="B", model=model_b)
    if send_audits:
        if conn is not None:
            send_audits = [replace(a, audit_id=persist_outbound_audit(conn, a)) for a in send_audits]
        outbound_audit = next((a for a in send_audits if not a.allowed), send_audits[-1])

    registry, fact_map = _build_evidence_registry_from_bundle(bundle)
    if rule_evaluation is None:
        rule_evaluation = evaluate_case_rules(
            tracks=[bundle.track],
            facts=fact_map,
            user_text=user_text,
            intent=intent,
            has_historical_repair_suggestion=has_historical_repair_suggestion,
            completion_document_verified=completion_document_verified,
            evidence_registry=registry,
        )

    claims_a = {c.claim_key: c for c in response_a.claims}
    claims_b = {c.claim_key: c for c in response_b.claims}
    ordered_keys = list(dict.fromkeys([*(c.claim_key for c in response_a.claims), *(c.claim_key for c in response_b.claims)]))

    items: list[ClaimComparisonItem] = []
    for idx, key in enumerate(ordered_keys, start=1):
        items.append(
            _compare_single_claim(
                item_no=idx,
                claim_key=key,
                claim_a=claims_a.get(key),
                claim_b=claims_b.get(key),
                resp_a=response_a,
                resp_b=response_b,
                bundle=bundle,
                registry=registry,
                fact_map=fact_map,
                rule_eval=rule_evaluation,
            )
        )

    fixture_run = response_a.is_fixture or response_b.is_fixture or response_a.origin == "fixture" or response_b.origin == "fixture"
    if fixture_run:
        items = [replace(
            item, comparison_outcome=item.outcome, outcome="not_run", can_enter_candidate=False,
            tentative_result="固定夹具比较结果；未运行真实双路模型",
        ) for item in items]

    summary = _build_summary(
        items,
        model_a=response_a.model,
        model_b=response_b.model,
        has_real_a=response_a.is_genuine_success,
        has_real_b=response_b.is_genuine_success,
    )

    binding_failure = next((r.reason_code for r in (response_a, response_b) if r.reason_code.startswith("response_")), None)
    if binding_failure:
        overall_status = "rejected"
        overall_reason = binding_failure
    elif fixture_run:
        overall_status = "not_run"
        overall_reason = "fixture_only_cannot_agree"
    elif response_a.status == "not_run" and response_b.status == "not_run":
        overall_status: Literal["completed", "partial", "not_run", "rejected"] = "not_run"
        overall_reason = response_a.reason_code or "not_run"
    elif response_a.is_genuine_success and response_b.is_genuine_success:
        overall_status = "completed"
        overall_reason = "ok"
    else:
        overall_status = "partial"
        overall_reason = (
            response_b.reason_code
            if response_b.reason_code != "ok"
            else response_a.reason_code
        )

    run_rec = CrosscheckRunRecord(
        case_id=bundle.case_id,
        track=bundle.track,
        publish_id=bundle.publish_id,
        fact_version=bundle.fact_version,
        input_scope=bundle.input_scope,
        auth_ref=bundle.auth_ref,
        policy_version=bundle.policy_version,
        outbound_audit_id=outbound_audit.audit_id,
        bundle_sha256=bundle.bundle_sha256,
        model_a=response_a.model,
        prompt_version_a=response_a.prompt_version,
        digest_a=response_a.output_digest,
        finish_reason_a=response_a.finish_reason,
        model_b=response_b.model,
        prompt_version_b=response_b.prompt_version,
        digest_b=response_b.output_digest,
        finish_reason_b=response_b.finish_reason,
        comparisons=[item.to_dict() for item in items],
        summary={**summary.to_dict(), "outbound_checks": [a.to_safe_dict() for a in send_audits], "response_bindings": {
            role: {"model": r.model, "prompt_version": r.prompt_version,
                     "input_digest": r.input_digest, "origin": r.origin, "is_fixture": r.is_fixture}
            for role, r in (("A", response_a), ("B", response_b))
        }},
        status=overall_status,
    )
    if audit_store is not None:
        run_rec = audit_store.record_crosscheck(run_rec)
    if conn is not None:
        run_id = persist_crosscheck_run(conn, run_rec)
        run_rec = CrosscheckRunRecord(**{**run_rec.__dict__, "run_id": run_id})

    return CrosscheckResult(
        status=overall_status,
        reason_code=overall_reason,
        case_id=bundle.case_id,
        publish_id=bundle.publish_id,
        fact_version=bundle.fact_version,
        track=bundle.track,
        input_scope=bundle.input_scope,
        auth_ref=bundle.auth_ref,
        policy_version=bundle.policy_version,
        bundle_sha256=bundle.bundle_sha256,
        outbound_audit=outbound_audit,
        model_a=response_a.model,
        prompt_version_a=response_a.prompt_version,
        input_digest_a=response_a.input_digest,
        output_digest_a=response_a.output_digest,
        finish_reason_a=response_a.finish_reason,
        responded_at_a=response_a.responded_at,
        model_b=response_b.model,
        prompt_version_b=response_b.prompt_version,
        input_digest_b=response_b.input_digest,
        output_digest_b=response_b.output_digest,
        finish_reason_b=response_b.finish_reason,
        responded_at_b=response_b.responded_at,
        items=tuple(items),
        summary=summary,
        rule_evaluation=rule_evaluation,
        run_record=run_rec,
    )

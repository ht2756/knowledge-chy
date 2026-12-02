"""Hard domain, subject, version, clause, and anti-hallucination validators for Claims."""

from __future__ import annotations

import json
import re
from typing import Any, Iterable, Mapping, Sequence

from pydantic import ValidationError

from .models import (
    TEMPLATE_REGISTRY,
    ClaimTuple,
    EvidenceRecord,
    ExportBlockedError,
)

ERROR_CODES: frozenset[str] = frozenset(
    {
        "subject_mismatch",
        "version_mismatch",
        "unverified_clause",
        "hallucinated_fact",
        "section_mismatch",
        "missing_evidence",
        "date_fabricated",
        "forbidden_identifier",
        "template_mismatch",
        "invalid_claim",
    }
)

_EXPECTED_KIND_BY_SUBJECT: dict[str, str] = {
    "current_case": "case_fact",
    "self_history": "excel_cell",
    "neighbor_case": "neighbor_chunk",
    "standard_clause": "clause",
}

_ALLOWED_SECTIONS_BY_SUBJECT: dict[str, frozenset[str]] = {
    "current_case": frozenset({"", "current_facts", "risk_and_gaps", "current_conclusion"}),
    "self_history": frozenset({"", "history_playback"}),
    "neighbor_case": frozenset({"", "neighbor_references"}),
    "standard_clause": frozenset({"", "clause_references", "standard_basis"}),
}

_UNKNOWN_DATE_MARKERS = frozenset({"", "日期未知", "日期未知（未伪造日期）", "未知"})
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_COMPLETION_HALLUCINATION_RE = re.compile(
    r"(?<!未)(?<!不能)(?<!无法)(?<!不等于)(?<!不是)(?<!是否)"
    r"(?:已完工|已经完工|已完成维修|施工已完成|完工验收合格|确认(?:属于)?修后复发|属于修后复发|本次已符合维修条件|今日仍符合|符合维修条件)"
)
_NEIGHBOR_LEAK_TEXT_RE = re.compile(r"本楼(?:也为|评为|定级为|属于)|因此本楼")
_HISTORY_UPGRADE_RE = re.compile(
    r"(?<!非)(?<!不代表)(?<!不等于)(?<!不是)"
    r"(?:本次已符合|今日仍符合|当前符合维修条件|已完工验收|证明已完工)"
)
_CAUSE_HALLUCINATION_TERMS: tuple[str, ...] = (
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
    "设计缺陷",
)


def validate_template_version(template_version: str) -> dict[str, Any]:
    """Validate template version against ``TEMPLATE_REGISTRY``; never silently falls back."""
    spec = TEMPLATE_REGISTRY.get(template_version)
    if spec is None:
        raise ExportBlockedError(
            "template_mismatch",
            f"未知的报告模板编号：{template_version}，拒绝渲染导出。",
            details={"template_version": template_version},
        )
    return spec


def _normalize_date_str(val: str | None) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    return None if s in _UNKNOWN_DATE_MARKERS else s


def validate_claim(
    raw_claim: ClaimTuple | Mapping[str, Any],
    *,
    evidence_registry: Mapping[str, EvidenceRecord],
    current_case_id: int | None = None,
    current_org_code: str | None = None,
    current_building_id: int | None = None,
    current_fact_version: int | None = None,
    claim_index: int | None = None,
) -> ClaimTuple:
    """Validate one Claim against server-resolved evidence, domain, and version rules."""
    if isinstance(raw_claim, ClaimTuple):
        claim = raw_claim
    else:
        try:
            claim = ClaimTuple.model_validate(raw_claim)
        except ValidationError as exc:
            raise ExportBlockedError(
                "invalid_claim",
                f"Claim 结构不合法：{exc}",
                claim_index=claim_index,
            ) from exc

    ev = evidence_registry.get(claim.evidence_id)
    if ev is None:
        raise ExportBlockedError(
            "missing_evidence",
            f"陈述绑定的证据 {claim.evidence_id} 不存在于受控证据池。",
            claim_index=claim_index,
            details={"evidence_id": claim.evidence_id},
        )

    # Organization isolation
    if ev.org_code is not None and current_org_code is not None and ev.org_code != current_org_code:
        raise ExportBlockedError(
            "subject_mismatch",
            f"证据 {claim.evidence_id} 所属机构与当前事项不一致，拒绝跨机构引用。",
            claim_index=claim_index,
            details={"evidence_id": claim.evidence_id},
        )

    # Case / building isolation
    if ev.subject_type in {"current_case", "self_history"}:
        if ev.case_id is not None and current_case_id is not None and ev.case_id != current_case_id:
            raise ExportBlockedError(
                "subject_mismatch",
                f"证据 {claim.evidence_id} 归属其他事项，禁止拼入当前事项报告。",
                claim_index=claim_index,
                details={"evidence_id": claim.evidence_id, "ev_case_id": ev.case_id},
            )
    if ev.subject_type == "neighbor_case":
        if (
            ev.building_id is not None
            and current_building_id is not None
            and ev.building_id == current_building_id
        ):
            raise ExportBlockedError(
                "subject_mismatch",
                f"邻楼参考证据 {claim.evidence_id} 指向本楼自身，对象关系矛盾。",
                claim_index=claim_index,
                details={"evidence_id": claim.evidence_id},
            )

    # Authoritative server-resolved subject_type & subject_id match
    if claim.subject_type != ev.subject_type or claim.subject_id != ev.subject_id:
        raise ExportBlockedError(
            "subject_mismatch",
            (
                f"陈述声明对象 ({claim.subject_type}:{claim.subject_id}) 与服务端证据真实对象 "
                f"({ev.subject_type}:{ev.subject_id}) 不一致。"
            ),
            claim_index=claim_index,
            details={
                "claimed_subject_type": claim.subject_type,
                "claimed_subject_id": claim.subject_id,
                "actual_subject_type": ev.subject_type,
                "actual_subject_id": ev.subject_id,
            },
        )

    # Kind vs subject_type check
    expected_kind = _EXPECTED_KIND_BY_SUBJECT[ev.subject_type]
    if ev.kind != expected_kind:
        raise ExportBlockedError(
            "subject_mismatch",
            f"证据 {claim.evidence_id} 类型 {ev.kind} 与对象域 {ev.subject_type} 不匹配。",
            claim_index=claim_index,
            details={"kind": ev.kind, "subject_type": ev.subject_type},
        )

    # Domain-to-target_section isolation
    allowed_sections = _ALLOWED_SECTIONS_BY_SUBJECT[ev.subject_type]
    if claim.target_section not in allowed_sections:
        # Putting neighbor_case into current_case/current_conclusion/history is a subject_mismatch
        code = "subject_mismatch" if ev.subject_type == "neighbor_case" else "section_mismatch"
        raise ExportBlockedError(
            code,
            f"对象域 {ev.subject_type} 不允许进入报告段 '{claim.target_section}'。",
            claim_index=claim_index,
            details={"subject_type": ev.subject_type, "target_section": claim.target_section},
        )

    # Domain-specific hard rules
    if ev.subject_type == "current_case":
        if (
            current_fact_version is not None
            and claim.fact_version is not None
            and claim.fact_version != current_fact_version
        ) or (
            current_fact_version is not None
            and ev.fact_version is not None
            and ev.fact_version != current_fact_version
        ):
            raise ExportBlockedError(
                "version_mismatch",
                (
                    f"事实版本不匹配：当前事项事实版本为 {current_fact_version}，"
                    f"陈述/证据版本为 {claim.fact_version or ev.fact_version}。"
                ),
                claim_index=claim_index,
                details={
                    "expected_fact_version": current_fact_version,
                    "claim_fact_version": claim.fact_version,
                    "evidence_fact_version": ev.fact_version,
                },
            )
        summary_str = str(ev.allowed_summary or "")
        if ev.is_unknown_fact or any(
            marker in summary_str for marker in ("未核验", "报修", "不知道", "无")
        ):
            if _COMPLETION_HALLUCINATION_RE.search(claim.text):
                raise ExportBlockedError(
                    "hallucinated_fact",
                    "禁止由“曾报修/未核验/未知/无”事实生成“已完工/修后复发/符合维修条件”结论。",
                    claim_index=claim_index,
                    details={"evidence_id": claim.evidence_id},
                )

    elif ev.subject_type == "self_history":
        ev_date = _normalize_date_str(ev.event_date)
        cl_date = _normalize_date_str(claim.event_date)
        if ev_date is None and cl_date is not None and _ISO_DATE_RE.match(cl_date):
            raise ExportBlockedError(
                "date_fabricated",
                f"历史证据 {claim.evidence_id} 日期未知，严禁伪造具体日期 {cl_date}。",
                claim_index=claim_index,
            )
        if ev_date is not None and cl_date is not None and cl_date != ev_date:
            raise ExportBlockedError(
                "date_fabricated",
                f"陈述日期 {cl_date} 与历史证据记录日期 {ev_date} 不一致。",
                claim_index=claim_index,
            )
        if _HISTORY_UPGRADE_RE.search(claim.text):
            raise ExportBlockedError(
                "hallucinated_fact",
                "历史记录不得直接升级为今日仍符合维修条件或已完工验收的当前结论。",
                claim_index=claim_index,
            )

    elif ev.subject_type == "neighbor_case":
        if claim.assertion_type in {
            "current_fact",
            "current_conclusion",
            "safety_grade",
            "repair_fund_eligible",
            "self_history",
        } or _NEIGHBOR_LEAK_TEXT_RE.search(claim.text):
            raise ExportBlockedError(
                "subject_mismatch",
                f"邻楼证据 {claim.evidence_id} 的断言类型 '{claim.assertion_type}' 非法，禁止混入本楼结论。",
                claim_index=claim_index,
            )
        ev_date = _normalize_date_str(ev.event_date)
        cl_date = _normalize_date_str(claim.event_date)
        if ev_date is None and cl_date is not None and _ISO_DATE_RE.match(cl_date):
            raise ExportBlockedError(
                "date_fabricated",
                f"邻楼证据 {claim.evidence_id} 日期未知，严禁伪造日期 {cl_date}。",
                claim_index=claim_index,
            )
        if ev_date is not None and cl_date is not None and cl_date != ev_date:
            raise ExportBlockedError(
                "date_fabricated",
                f"邻楼陈述日期 {cl_date} 与许可历史日期 {ev_date} 不一致。",
                claim_index=claim_index,
            )

    elif ev.subject_type == "standard_clause":
        if not ev.verified or ev.text_part != "正文":
            raise ExportBlockedError(
                "unverified_clause",
                (
                    f"标准条文 {claim.evidence_id} 未通过核验或属于条文说明"
                    f"（verified={ev.verified}, text_part={ev.text_part}），禁止作为依据写入报告。"
                ),
                claim_index=claim_index,
                details={
                    "evidence_id": claim.evidence_id,
                    "verified": ev.verified,
                    "text_part": ev.text_part,
                },
            )

    # Cross-domain anti-hallucination guard for ungrounded causal inferences
    if claim.assertion_type == "cause_inference":
        ev_summary = str(ev.allowed_summary or "")
        for term in _CAUSE_HALLUCINATION_TERMS:
            if term in claim.text and term not in ev_summary:
                raise ExportBlockedError(
                    "hallucinated_fact",
                    f"陈述中包含证据未记载的推测成因“{term}”，禁止补造事实进入报告。",
                    claim_index=claim_index,
                    details={
                        "term": term,
                        "evidence_id": claim.evidence_id,
                        "subject_type": ev.subject_type,
                    },
                )

    return claim


def validate_claims(
    claims: Sequence[ClaimTuple | Mapping[str, Any]],
    *,
    evidence_registry: Mapping[str, EvidenceRecord],
    current_case_id: int | None = None,
    current_org_code: str | None = None,
    current_building_id: int | None = None,
    current_fact_version: int | None = None,
) -> list[ClaimTuple]:
    """Validate every Claim in sequence; raises ``ExportBlockedError`` on first failure."""
    validated: list[ClaimTuple] = []
    for idx, raw in enumerate(claims):
        validated.append(
            validate_claim(
                raw,
                evidence_registry=evidence_registry,
                current_case_id=current_case_id,
                current_org_code=current_org_code,
                current_building_id=current_building_id,
                current_fact_version=current_fact_version,
                claim_index=idx,
            )
        )
    return validated


def assert_no_forbidden_tokens(
    payload: Mapping[str, Any],
    forbidden_tokens: Iterable[str],
) -> None:
    """Fail closed with ``ExportBlockedError('forbidden_identifier')`` if any secret leaks."""
    serialized = json.dumps(payload, ensure_ascii=False)
    for token in forbidden_tokens:
        if token and token in serialized:
            raise ExportBlockedError(
                "forbidden_identifier",
                "报告载荷检测到未脱敏禁止标识，已阻断导出。",
            )

"""Evidence-owned report wording, independent of client assertion names."""

from core.questions.slots import SLOT_BY_KEY

from .models import ClaimTuple, EvidenceRecord, ExportBlockedError


def render_evidence_claim(ev: EvidenceRecord) -> ClaimTuple:
    """Generate the sole export form from server-resolved evidence fields."""
    from .builder import (
        render_clause_line, render_current_fact_line,
        render_neighbor_reference_line, render_self_history_line,
    )

    if ev.allowed_summary is None or not ev.allowed_summary.strip():
        raise ExportBlockedError("missing_evidence", "证据未提供可引用正文。")
    summary = ev.allowed_summary
    if ev.subject_type == "current_case":
        slot = SLOT_BY_KEY.get(ev.fact_key or "")
        label = ev.fact_label or (slot.label if slot else ev.fact_key or "用户自述")
        value = ev.fact_value
        if value is None:
            # Compatibility with the existing authoritative resolver's label:value form.
            prefix, sep, remainder = summary.partition("：")
            if sep and prefix == label:
                value = remainder
            else:
                value = summary
        status = ev.fact_verify_status or ("unknown" if ev.is_unknown_fact else "confirmed")
        if not ev.verified or status not in {"confirmed", "unknown"}:
            raise ExportBlockedError("missing_evidence", "事实尚未确认，不得生成报告正文。")
        text = render_current_fact_line(label=label, value=value, verify_status=status)
        assertion, section = "current_fact", "current_facts"
    elif ev.subject_type == "self_history":
        text = render_self_history_line(
            alias=ev.subject_id, event_date=ev.event_date, cell_ref=ev.cell_ref or "",
            field_label=ev.field_label or "历史台账记录", content=summary,
            standard_raw=ev.historical_standard_raw,
        )
        assertion, section = "self_history", "history_playback"
    elif ev.subject_type == "neighbor_case":
        text = render_neighbor_reference_line(
            alias=ev.subject_id, event_date=ev.event_date, summary=summary,
        )
        assertion, section = "neighbor_reference", "neighbor_references"
    else:
        text = render_clause_line(
            edition_code=ev.edition_code or "", clause_no=ev.clause_no or "", summary=summary,
        )
        assertion, section = "clause_citation", "clause_references"
    return ClaimTuple(
        text=text, evidence_id=ev.evidence_id, subject_type=ev.subject_type,
        subject_id=ev.subject_id, event_date=ev.event_date,
        assertion_type=assertion, target_section=section, fact_version=ev.fact_version,
    )


def ground_claim_text(claim: ClaimTuple, ev: EvidenceRecord, *, claim_index: int | None) -> ClaimTuple:
    """Accept source text or exact supported templates, then emit server-owned text."""
    canonical = render_evidence_claim(ev)
    allowed = {canonical.text, ev.allowed_summary}
    if ev.subject_type == "standard_clause":
        from .builder import render_clause_line

        # The existing S3/S7 QA cards use this exact deterministic 140-character excerpt.
        allowed.add(render_clause_line(
            edition_code=ev.edition_code or "", clause_no=ev.clause_no or "",
            summary=(ev.allowed_summary or "").replace("\n", " ")[:140],
        ))
    elif ev.subject_type == "self_history":
        date_text = ev.event_date or "日期未知（未伪造日期）"
        allowed.add(f"[{date_text}｜{ev.cell_ref or ''}] {ev.field_label or '历史台账记录'}：{ev.allowed_summary}")
    if claim.text not in allowed:
        raise ExportBlockedError(
            "hallucinated_fact", "陈述正文不匹配服务端证据及受控模板，禁止导出。",
            claim_index=claim_index, details={"evidence_id": ev.evidence_id},
        )
    return canonical

"""Controlled template renderers and S3 / S7 multi-track report JSON assembly."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Sequence

from core.ontology.emergency import DISCLAIMER_TEXT, EMERGENCY_WARNING_TEXT
from core.tracks.seeds import STANDARD_EDITION_SEEDS

from .models import (
    DEFAULT_TEMPLATE_VERSION,
    S7_TEMPLATE_VERSION,
    AbolishedEditionNotice,
    ClaimTuple,
    EvidenceRecord,
    ExportBlockedError,
    TrackReportSection,
)
from .validator import (
    assert_no_forbidden_tokens,
    validate_claims,
    validate_template_version,
    validate_selected_editions,
)

TRACK_DISPLAY_LABELS: dict[str, str] = {
    "repair_fund": "住宅专项维修资金（repair_fund）",
    "safety": "房屋结构安全性鉴定（safety）",
}

# Sections that are preview-only. ``reference_clauses`` holds citable=false
# reference clauses for a QA turn; they may be shown in
# ``sections_preview`` but must never be frozen into a revision JSON or
# exported to DOCX/PDF.
_EXPORT_EXCLUDED_SECTIONS = frozenset({"reference_clauses"})


def _sections_for_export(report_sections: Mapping[str, Any]) -> dict[str, Any]:
    """Deep-copy report sections and drop preview-only, unverified sections."""
    sections = deepcopy(dict(report_sections))
    for key in _EXPORT_EXCLUDED_SECTIONS:
        sections.pop(key, None)
    return sections


def render_self_history_line(
    *,
    alias: str,
    event_date: str | None,
    cell_ref: str,
    field_label: str,
    content: str,
    standard_raw: str | None = None,
) -> str:
    """Controlled template for ``self_history`` statements (no free-form LLM text)."""
    date_txt = event_date or "日期未知（未伪造日期）"
    std_part = f"，依据：{standard_raw}" if standard_raw else ""
    return f"该次记录（对象：{alias}，日期：{date_txt}，坐标：{cell_ref}{std_part}）{field_label}记载：{content}"


def render_neighbor_reference_line(
    *,
    alias: str,
    event_date: str | None,
    summary: str,
) -> str:
    """Controlled template for ``neighbor_case`` statements (sanitized alias & date only)."""
    date_txt = event_date or "日期未知（未伪造日期）"
    return f"邻楼历史参考（对象：{alias}，日期：{date_txt}，仅作参考，不作本楼结论）：{summary}"


def render_current_fact_line(
    *,
    label: str,
    value: Any,
    verify_status: str,
) -> str:
    """Controlled template for ``current_case`` confirmed/unknown facts."""
    return f"本次确认事实（{label}）：{value}（状态：{verify_status}）"


def render_clause_line(
    *,
    edition_code: str,
    clause_no: str,
    summary: str,
) -> str:
    """Controlled template for verified ``standard_clause`` basis statements."""
    return f"{edition_code} 第 {clause_no} 条：{summary}"


def resolve_abolished_edition_notices(
    editions: Sequence[str],
) -> list[dict[str, str]]:
    """Identify any abolished standard editions and map them to current active editions.

    Abolished editions are always marked ``已废止，仅作历史说明`` and paired with
    their current active successor (or ``待核`` if unknown).
    """
    by_id = {ed.edition_id: ed for ed in STANDARD_EDITION_SEEDS}
    current_by_std: dict[str, str] = {
        ed.standard_id: ed.edition_id
        for ed in STANDARD_EDITION_SEEDS
        if ed.status == "现行"
    }

    notices: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw_ed in editions:
        ed_id = str(raw_ed).strip()
        if not ed_id or ed_id in seen:
            continue
        seed = by_id.get(ed_id)
        if seed is None or seed.status != "废止":
            continue
        seen.add(ed_id)
        current_ed = current_by_std.get(seed.standard_id) or "待核"
        notices.append(
            AbolishedEditionNotice(
                edition_id=seed.edition_id,
                status="废止",
                warning="已废止，仅作历史说明",
                current_edition_id=current_ed,
            ).to_dict()
        )
    return notices


def _clean_emergency_warning(emergency_active: bool, warning: str | None) -> str:
    if not emergency_active:
        return ""
    raw = str(warning or EMERGENCY_WARNING_TEXT)
    if raw.startswith("【紧急避险提示】"):
        raw = raw[len("【紧急避险提示】") :].strip()
    return raw


def build_s3_report_json(
    *,
    case_id: int,
    revision_no: int,
    building_alias: str,
    selected_editions: Sequence[str],
    facts_summary: Sequence[Mapping[str, Any]],
    report_sections: Mapping[str, Any],
    claims: Sequence[ClaimTuple | Mapping[str, Any]],
    emergency_active: bool = False,
    emergency_warning: str | None = None,
    evidence_registry: Mapping[str, EvidenceRecord] | None = None,
    current_org_code: str | None = None,
    current_building_id: int | None = None,
    current_fact_version: int | None = None,
    forbidden_tokens: Iterable[str] = (),
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Assemble and validate a Wave-02 S3 compatible ``s3_repair_fund_v1`` report_json."""
    validate_template_version(DEFAULT_TEMPLATE_VERSION)
    editions = list(selected_editions)
    validate_selected_editions(["repair_fund"], editions)
    if claims and evidence_registry is None:
        raise ExportBlockedError("missing_evidence", "报告陈述必须由服务端证据池校验。")

    validated_claims = (
        validate_claims(
            claims,
            evidence_registry=evidence_registry,
            current_case_id=case_id,
            current_org_code=current_org_code,
            current_building_id=current_building_id,
            current_fact_version=current_fact_version,
            selected_editions=editions,
            tracks=["repair_fund"],
        )
        if evidence_registry is not None
        else [ClaimTuple.model_validate(c) for c in claims]
    )

    payload: dict[str, Any] = {
        "schema_version": "s3-report-v1",
        "template_version": DEFAULT_TEMPLATE_VERSION,
        "case_id": case_id,
        "revision_no": revision_no,
        "generated_at": generated_at or datetime.now(timezone.utc).isoformat(),
        "building_alias": building_alias,
        "track": "repair_fund",
        "tracks": ["repair_fund"],
        "selected_editions": editions,
        "review_status": "unreviewed",
        "disclaimer": DISCLAIMER_TEXT,
        "emergency_active": bool(emergency_active),
        "emergency_warning": _clean_emergency_warning(bool(emergency_active), emergency_warning),
        "facts_summary": [dict(f) for f in facts_summary],
        "sections": _sections_for_export(report_sections),
        "claims": [c.to_public_dict() for c in validated_claims],
    }

    if forbidden_tokens:
        assert_no_forbidden_tokens(payload, forbidden_tokens)
    return payload


def build_s7_multitrack_report_json(
    *,
    case_id: int,
    revision_no: int,
    fact_version: int,
    building_alias: str,
    tracks: Sequence[str],
    selected_editions: Sequence[str],
    evidence_registry: Mapping[str, EvidenceRecord],
    claims: Sequence[ClaimTuple | Mapping[str, Any]],
    track_sections: Sequence[TrackReportSection | Mapping[str, Any]] = (),
    facts_summary: Sequence[Mapping[str, Any]] = (),
    risk_conclusions: Sequence[str] = (),
    missing_materials: Sequence[str] = (),
    boundary_notes: Sequence[str] = (),
    recommendations: Sequence[str] = (),
    historical_editions: Sequence[str] = (),
    emergency_active: bool = False,
    emergency_warning: str | None = None,
    template_version: str = S7_TEMPLATE_VERSION,
    current_org_code: str | None = None,
    current_building_id: int | None = None,
    forbidden_tokens: Iterable[str] = (),
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Assemble and hard-validate a Wave-04 S7 multi-track ``s7_multitrack_v1`` report_json.

    Guarantees:
    - Unknown ``template_version`` raises ``ExportBlockedError('template_mismatch')``.
    - Every claim is hard-validated against ``evidence_registry``; any unverified
      clause, cross-building leak, version mismatch, or hallucinated fact blocks export.
    - No free-form AI prose can bypass ``claims[]``.
    - Emergency warning is placed at top & first paragraph of risk conclusions.
    - Abolished editions carry ``已废止，仅作历史说明`` + current active edition.
    """
    spec = validate_template_version(template_version)
    if template_version == DEFAULT_TEMPLATE_VERSION:
        raise ExportBlockedError(
            "template_mismatch",
            "S7 多轨汇编器不接受旧模板 s3_repair_fund_v1，请使用 build_s3_report_json。",
        )

    track_list = list(tracks)
    supported = set(spec["supported_tracks"])
    unknown_tracks = [t for t in track_list if t not in supported]
    if unknown_tracks:
        raise ExportBlockedError(
            "template_mismatch",
            f"存在模板不支持的轨道：{', '.join(unknown_tracks)}",
            details={"unknown_tracks": unknown_tracks},
        )

    validate_selected_editions(track_list, selected_editions)

    validated_claims = validate_claims(
        claims,
        evidence_registry=evidence_registry,
        current_case_id=case_id,
        current_org_code=current_org_code,
        current_building_id=current_building_id,
        current_fact_version=fact_version,
        selected_editions=selected_editions,
        tracks=track_list,
    )

    # Partition validated claims strictly by domain (disallowing any ungrounded domain mixing)
    current_items: list[dict[str, Any]] = []
    history_items: list[dict[str, Any]] = []
    neighbor_items: list[dict[str, Any]] = []
    clause_items: list[dict[str, Any]] = []

    for c in validated_claims:
        ev = evidence_registry[c.evidence_id]
        if c.subject_type == "current_case":
            current_items.append(
                {
                    "text": c.text,
                    "evidence_id": c.evidence_id,
                    "fact_key": ev.fact_key,
                    "fact_version": fact_version,
                    "event_date": c.event_date,
                }
            )
        elif c.subject_type == "self_history":
            history_items.append(
                {
                    "date": c.event_date or ev.event_date or "日期未知（未伪造日期）",
                    "cell_ref": ev.cell_ref or "",
                    "field_label": ev.field_label or "历史台账记录（仅历史记录）",
                    "content": c.text,
                    "note": "仅历史记录，不作为本次现场结论或已完工证明。",
                    "evidence_id": c.evidence_id,
                }
            )
        elif c.subject_type == "neighbor_case":
            neighbor_items.append(
                {
                    "alias": ev.subject_id,
                    "date": c.event_date or ev.event_date or "日期未知（未伪造日期）",
                    "text": c.text,
                    "evidence_id": c.evidence_id,
                    "note": "邻楼历史参考（仅作参考，严禁写入本楼结论）。",
                }
            )
        elif c.subject_type == "standard_clause":
            page_txt = f"第 {ev.page_no} 页" if ev.page_no else "页码待核"
            clause_items.append(
                {
                    "evidence_id": c.evidence_id,
                    "edition_code": ev.edition_code or "",
                    "clause_no": ev.clause_no or "",
                    "text_part": ev.text_part or "正文",
                    "page_no": ev.page_no,
                    "summary": c.text,
                    "citation_note": f"已核对（{ev.text_part or '正文'}，{page_txt}）",
                }
            )

    abolished_notices = resolve_abolished_edition_notices(
        [*selected_editions, *historical_editions,
         *(evidence_registry[c.evidence_id].edition_code or "" for c in validated_claims)]
    )

    clean_warning = _clean_emergency_warning(bool(emergency_active), emergency_warning)
    conclusions_list = [str(x) for x in risk_conclusions if str(x).strip()]
    if emergency_active:
        emg_first = EMERGENCY_WARNING_TEXT
        conclusions_list = [emg_first] + [c for c in conclusions_list if c != emg_first]

    normalized_track_sections: list[dict[str, Any]] = []
    for ts in track_sections:
        section = ts.to_dict() if isinstance(ts, TrackReportSection) else dict(ts)
        if section.get("track") not in track_list:
            raise ExportBlockedError("template_mismatch", "报告分段轨道与事项不一致。")
        section_editions = section.get("selected_editions") or []
        validate_selected_editions([section["track"]], section_editions)
        if not set(section_editions).issubset(selected_editions):
            raise ExportBlockedError("edition_mismatch", "分轨报告引用了未选择的版次。")
        normalized_track_sections.append(section)

    sections: dict[str, Any] = {
        "current_facts": {
            "title": "本次确认事实与缺口",
            "items": current_items,
        },
        "history_playback": {
            "title": "本幢历史事实回放（仅历史记录）",
            "summary": (
                "以下陈述仅代表历史台账记录，不等于本次现场状态或已完工证明。"
                if history_items
                else "当前事项无已发布的历史检测记录。"
            ),
            "items": history_items,
        },
        "neighbor_references": {
            "title": "邻楼历史参考（仅作参考）",
            "summary": (
                "以下邻楼信息仅作脱敏参考，严禁作为本楼当前事实或法定结论依据。"
                if neighbor_items
                else "本次报告未引用邻楼参考案例。"
            ),
            "items": neighbor_items,
        },
        "risk_and_gaps": {
            "title": "风险与缺证判断",
            "conclusions": conclusions_list,
            "missing_materials": list(missing_materials),
            "boundary_notes": list(boundary_notes),
        },
        "clause_references": {
            "title": "依据条文定位",
            "intro": "以下条文定位来源于已核验入库的标准正文，标明物理页码用于溯源核对。",
            "items": clause_items,
        },
        "recommendations_and_disclaimer": {
            "title": "建议与免责边界",
            "recommendations": list(recommendations),
            "disclaimer": DISCLAIMER_TEXT,
            "review_status_note": "未复核，无现场专业复核人时严禁系统或模型代签",
        },
    }

    editions_out = [str(e).strip() for e in selected_editions if str(e).strip()]
    track_labels = [TRACK_DISPLAY_LABELS.get(t, t) for t in track_list]

    payload: dict[str, Any] = {
        "schema_version": spec["schema_version"],
        "template_version": template_version,
        "case_id": case_id,
        "revision_no": revision_no,
        "fact_version": fact_version,
        "generated_at": generated_at or datetime.now(timezone.utc).isoformat(),
        "building_alias": building_alias,
        "track": track_list[0],
        "tracks": track_list,
        "track_label": " + ".join(track_labels),
        "selected_editions": editions_out,
        "abolished_edition_warnings": abolished_notices,
        "review_status": "unreviewed",
        "disclaimer": DISCLAIMER_TEXT,
        "emergency_active": bool(emergency_active),
        "emergency_warning": clean_warning,
        "facts_summary": [dict(f) for f in facts_summary],
        "track_sections": normalized_track_sections,
        "sections": sections,
        "claims": [c.to_public_dict() for c in validated_claims],
    }

    if forbidden_tokens:
        assert_no_forbidden_tokens(payload, forbidden_tokens)
    return payload

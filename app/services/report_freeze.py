"""Frozen report_json assembly, Claim quadruple validation, and redaction checks for S3 & S7."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping, Sequence

from sqlalchemy import Connection, text

from app.config import get_settings
from app.repo.building_repo import assert_publish_snapshot_exists, get_building_summary
from app.repo.case_repo import get_active_editions_for_track, list_active_facts
from app.repo.evidence_repo import (
    ensure_case_fact_evidence_token,
    get_verified_clauses_for_edition,
    resolve_evidence_record_for_claim,
)
from app.repo.report_repo import get_forbidden_identifiers_for_case
from app.services.auth import is_all_org_access
from app.services.s3_qa import DISCLAIMER_TEXT, EMERGENCY_WARNING_TEXT, evaluate_s3_turn
from core.ontology import is_unknown_value
from core.questions import QUESTION_BY_ID, SLOT_BY_KEY
from core.report import (
    DEFAULT_TEMPLATE_VERSION,
    S7_TEMPLATE_VERSION,
    ClaimTuple,
    EvidenceRecord,
    ExportBlockedError,
    TrackReportSection,
    build_s3_report_json,
    build_s7_multitrack_report_json,
    render_clause_line,
    render_current_fact_line,
    render_neighbor_reference_line,
    render_self_history_line,
    validate_template_version,
)
from core.report.builder import TRACK_DISPLAY_LABELS
from core.report.grounding import render_evidence_claim
from core.report.validator import validate_selected_editions
from core.tracks.seeds import TRACK_STANDARD_RULE_SEEDS
from core.rules import evaluate_case_rules


def determine_case_template_version(case_row: Mapping[str, Any]) -> str:
    """Resolve immutable report template version from case workflow_version & tracks."""
    settings = get_settings()
    workflow_version = str(case_row.get("workflow_version") or "s3").strip().lower()
    tracks = [str(t).strip() for t in (case_row.get("tracks") or ["repair_fund"]) if str(t).strip()]
    if workflow_version != "s3" or tracks != ["repair_fund"]:
        tpl = settings.s7_template_version
    else:
        tpl = settings.template_version
    validate_template_version(tpl)
    return tpl


def _strip_preview_only_sections(report_sections: dict[str, Any]) -> dict[str, Any]:
    """Drop preview-only sections before freezing/exporting.

    ``reference_clauses`` (citable=false, unverified standard references) is
    intentionally kept in the QA turn preview (``sections_preview``) but must
    not enter a frozen revision JSON or DOCX/PDF. The input dict is not
    mutated.
    """
    sections = deepcopy(dict(report_sections))
    sections.pop("reference_clauses", None)
    return sections


def _refresh_clause_references_from_disk(
    conn: Connection,
    report_sections: dict[str, Any],
) -> None:
    """Re-verify clause PDF integrity from disk before freezing S3 report_json (P1-05)."""
    clause_sec = report_sections.get("clause_references")
    if not isinstance(clause_sec, dict):
        return
    items = clause_sec.get("items")
    if not isinstance(items, list):
        return
    verified = {
        c["clause_no"]: c
        for c in get_verified_clauses_for_edition(conn, edition_id="京建发〔2010〕272号")
    }
    refreshed = []
    for item in items:
        c = dict(item)
        cno = str(c.get("clause_no") or "")
        vc = verified.get(cno)
        pdf_ok = bool(vc and vc.get("pdf_available"))
        page_no = vc["page_from"] if (vc and pdf_ok) else None
        c["page_no"] = page_no
        old_note = str(c.get("citation_note") or "")
        base_label = old_note.split("（", 1)[0] if "（" in old_note else old_note
        text_part = str(c.get("text_part") or "正文")
        page_txt = f"第 {page_no} 页" if (pdf_ok and page_no) else "原件PDF不可用或指纹未核验"
        if base_label:
            c["citation_note"] = f"{base_label}（{text_part}，{page_txt}）"
        else:
            c["citation_note"] = f"{text_part}，{page_txt}"
        refreshed.append(c)
    clause_sec["items"] = refreshed


def _build_authoritative_evidence_registry(
    conn: Connection,
    *,
    claims: Sequence[Mapping[str, Any] | ClaimTuple],
    org_code: str,
    case_id: int,
    building_id: int | None,
    publish_id: int,
    short_alias: str,
    fact_version: int,
    strict_clause_pdf: bool,
) -> dict[str, EvidenceRecord]:
    """Resolve every Claim's evidence_id strictly from DB state (never trusting client claims)."""
    registry: dict[str, EvidenceRecord] = {}
    seen_eids: set[str] = set()
    for raw in claims:
        eid = raw.evidence_id if isinstance(raw, ClaimTuple) else str(raw.get("evidence_id") or "")
        if not eid or eid in seen_eids:
            continue
        seen_eids.add(eid)
        rec = resolve_evidence_record_for_claim(
            conn,
            evidence_id=eid,
            org_code=org_code,
            case_id=case_id,
            case_building_id=building_id,
            case_publish_id=publish_id,
            case_short_alias=short_alias,
            current_fact_version=fact_version,
            strict_clause_pdf=strict_clause_pdf,
        )
        if rec is not None:
            if rec.subject_type == "self_history" and (
                building_id is None or rec.building_id != int(building_id)
            ):
                raise ExportBlockedError(
                    "subject_mismatch",
                    f"历史台账证据 {eid} 所属楼幢与当前评估事项不匹配。",
                    details={"evidence_id": eid},
                )
            registry[eid] = rec
    return registry


def _collect_building_history_editions(
    conn: Connection,
    *,
    building_id: int | None,
    publish_id: int,
    org_code: str,
) -> tuple[list[str], bool]:
    """Fetch historical standard editions and repair suggestion presence for a building."""
    if building_id is None:
        return [], False
    params: dict[str, Any] = {"publish_id": publish_id, "building_id": building_id}
    org_sql = ""
    if not is_all_org_access(org_code):
        org_sql = " AND org_scope = 'assigned' AND org_code = :org_code"
        params["org_code"] = org_code
    rows = conn.execute(
        text(
            f"""
            SELECT editions, editions_raw, suggestion
            FROM published_timeline_snapshot
            WHERE publish_id = :publish_id
              AND building_id = :building_id
              {org_sql}
            """
        ),
        params,
    ).mappings().all()
    editions: list[str] = []
    has_suggestion = False
    for r in rows:
        for ed in list(r.get("editions") or []) + list(r.get("editions_raw") or []):
            s = str(ed).strip()
            if s and s not in editions:
                editions.append(s)
        if r.get("suggestion") and str(r["suggestion"]).strip():
            has_suggestion = True
    return editions, has_suggestion


def _load_track_inference_snapshots(
    conn: Connection,
    *,
    case_id: int,
    fact_version: int,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Load current diagnostics only; the online formal retrieval adapter is not enabled."""
    diag_rows = conn.execute(
        text(
            """
            SELECT track, mode, reason_code, payload
            FROM case_inference_diagnostic
            WHERE case_id = :case_id
              AND fact_version = :fact_version
            """
        ),
        {"case_id": case_id, "fact_version": fact_version},
    ).mappings().all()
    diag_by_track = {str(r["track"]): dict(r) for r in diag_rows}

    return diag_by_track, {}


def _resolve_editions_by_track(
    conn: Connection,
    *,
    case_row: Mapping[str, Any],
    tracks: list[str],
) -> tuple[list[str], dict[str, tuple[str, ...]]]:
    """Validate pinned case selections without adding unselected current editions."""
    if case_row.get("edition_overrides"):
        raise ExportBlockedError("edition_mismatch", "本波未开放旧版覆写。")
    all_selected: list[str] = []
    by_track: dict[str, list[str]] = {t: [] for t in tracks}
    selections = case_row.get("selected_editions") or []
    if not selections and str(case_row.get("workflow_version") or "s3") == "s3":
        selections = get_active_editions_for_track(conn, "repair_fund")
    for ed in selections:
        if isinstance(ed, dict) and ed.get("edition_id"):
            eid = str(ed["edition_id"]).strip()
            ed_track = str(ed.get("track") or "").strip()
            if ed_track not in tracks or ed.get("status", "现行") != "现行":
                raise ExportBlockedError("edition_mismatch", "事项版次绑定的轨道或状态不合法。")
            validate_selected_editions([ed_track], [eid])
        elif isinstance(ed, str) and ed.strip():
            eid = ed.strip()
            matching = {r.track for r in TRACK_STANDARD_RULE_SEEDS
                        if r.edition_id == eid and r.valid_to is None and r.track in tracks}
            if len(matching) != 1:
                raise ExportBlockedError("edition_mismatch", "版次未能唯一匹配事项轨道。")
            ed_track = matching.pop()
        else:
            raise ExportBlockedError("edition_mismatch", "事项版次结构不合法。")
        all_selected.append(eid)
        by_track[ed_track].append(eid)
    validate_selected_editions(tracks, all_selected)
    return all_selected, {t: tuple(v) for t, v in by_track.items()}


def _collect_auto_s7_claims(
    conn: Connection,
    *,
    case_id: int,
    org_code: str,
    building_id: int | None,
    short_alias: str,
    fact_version: int,
    snap_json: Mapping[str, Any],
    facts: list[dict[str, Any]],
) -> tuple[list[ClaimTuple], list[dict[str, Any]]]:
    """Build controlled, evidence-bound Claims for S7 auto-freeze without unbound AI prose."""
    claims: list[ClaimTuple] = []
    seen_claim_keys: set[tuple[str, str]] = set()
    facts_summary: list[dict[str, Any]] = []

    for f in facts:
        qid = f.get("question_id")
        fkey = str(f["fact_key"])
        qdef = QUESTION_BY_ID.get(str(qid)) if qid else None
        slot = SLOT_BY_KEY.get(fkey)
        label = (
            str(qdef["label"])
            if qdef
            else (slot.label if slot is not None else fkey)
        )
        fv_raw = f.get("fact_value")
        val = fv_raw.get("value") if isinstance(fv_raw, dict) and "value" in fv_raw else fv_raw
        verify_status = str(f["verify_status"])
        facts_summary.append(
            {
                "question_id": qid,
                "fact_key": fkey,
                "label": label,
                "value_label": str(val),
                "verify_status": verify_status,
            }
        )
        if verify_status not in {"confirmed", "unknown"}:
            continue

        ev_id = f.get("evidence_id")
        if not ev_id:
            ev_id = ensure_case_fact_evidence_token(
                conn,
                org_code=org_code,
                case_id=case_id,
                building_id=building_id,
                fact_id=int(f["fact_id"]),
                fact_key=fkey,
                fact_version=int(f["fact_version"]),
            )
        claims.append(
            ClaimTuple(
                text=render_current_fact_line(
                    label=label,
                    value=val,
                    verify_status=verify_status,
                ),
                evidence_id=str(ev_id),
                subject_type="current_case",
                subject_id=f"case:{case_id}",
                event_date=None,
                assertion_type="current_fact",
                target_section="current_facts",
                fact_version=fact_version,
            )
        )
        seen_claim_keys.add(("current_case", str(ev_id)))

    # Reuse deterministic history / neighbor / verified clause claims from turn_snapshot
    for raw_c in list(snap_json.get("_claims") or snap_json.get("claims") or []):
        try:
            ct = ClaimTuple.model_validate(raw_c)
        except Exception:
            continue
        if ct.subject_type == "current_case":
            continue
        target_sec = ct.target_section
        if not target_sec:
            target_sec = {
                "self_history": "history_playback",
                "neighbor_case": "neighbor_references",
                "standard_clause": "clause_references",
            }.get(ct.subject_type, "")
        ct_norm = ct.model_copy(update={"target_section": target_sec})
        if (ct_norm.subject_type, ct_norm.evidence_id) not in seen_claim_keys:
            claims.append(ct_norm)
            seen_claim_keys.add((ct_norm.subject_type, ct_norm.evidence_id))

    # Add evidence items from turn_snapshot.evidence not already represented
    for ev_item in list(snap_json.get("evidence") or []):
        eid = str(ev_item.get("evidence_id") or "")
        kind = str(ev_item.get("kind") or "")
        if not eid:
            continue
        if kind == "excel_cell" and ("self_history", eid) not in seen_claim_keys:
            cell_ref = str(ev_item.get("cell") or "")
            field_label = str(ev_item.get("title") or "历史台账记录")
            summary = str(ev_item.get("summary") or "")
            ev_date = ev_item.get("detection_date")
            claims.append(
                ClaimTuple(
                    text=render_self_history_line(
                        alias=short_alias,
                        event_date=ev_date,
                        cell_ref=cell_ref,
                        field_label=field_label,
                        content=summary,
                    ),
                    evidence_id=eid,
                    subject_type="self_history",
                    subject_id=short_alias,
                    event_date=ev_date,
                    assertion_type="self_history",
                    target_section="history_playback",
                )
            )
            seen_claim_keys.add(("self_history", eid))
        elif kind == "neighbor_chunk" and ("neighbor_case", eid) not in seen_claim_keys:
            alias = str(ev_item.get("neighbor_alias") or ev_item.get("title") or f"邻楼参考-{eid[3:9].upper()}")
            ev_date = ev_item.get("detection_date")
            summary = str(ev_item.get("summary") or "")
            claims.append(
                ClaimTuple(
                    text=render_neighbor_reference_line(
                        alias=alias,
                        event_date=ev_date,
                        summary=summary,
                    ),
                    evidence_id=eid,
                    subject_type="neighbor_case",
                    subject_id=alias,
                    event_date=ev_date,
                    assertion_type="neighbor_reference",
                    target_section="neighbor_references",
                )
            )
            seen_claim_keys.add(("neighbor_case", eid))
        elif kind == "clause" and ("standard_clause", eid) not in seen_claim_keys:
            if not bool(ev_item.get("pdf_available") or ev_item.get("available")):
                continue
            ed_code = str(ev_item.get("edition_code") or "")
            cno = str(ev_item.get("clause_no") or "")
            if not ed_code or not cno:
                continue
            claims.append(
                ClaimTuple(
                    text=render_clause_line(
                        edition_code=ed_code,
                        clause_no=cno,
                        summary=str(ev_item.get("summary") or ""),
                    ),
                    evidence_id=eid,
                    subject_type="standard_clause",
                    subject_id=f"{ed_code}#{cno}",
                    event_date=None,
                    assertion_type="clause_citation",
                    target_section="clause_references",
                )
            )
            seen_claim_keys.add(("standard_clause", eid))

    return claims, facts_summary


def _normalize_explicit_claims(explicit_claims: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Keep submitted text for exact grounding checks regardless of assertion_type."""
    return [dict(raw) for raw in explicit_claims]


def _render_auto_claims(
    claims: Sequence[Mapping[str, Any] | ClaimTuple], registry: Mapping[str, EvidenceRecord],
) -> list[ClaimTuple]:
    """Rebuild automatic snapshot prose from freshly resolved source fields."""
    out: list[ClaimTuple] = []
    for raw in claims:
        claim = raw if isinstance(raw, ClaimTuple) else ClaimTuple.model_validate(raw)
        ev = registry.get(claim.evidence_id)
        if ev is None:
            raise ExportBlockedError("missing_evidence", "自动模板缺少有效证据。")
        rendered = render_evidence_claim(ev)
        out.append(claim.model_copy(update={
            "text": rendered.text, "assertion_type": rendered.assertion_type,
            "target_section": rendered.target_section, "event_date": rendered.event_date,
        }))
    return out


def build_frozen_report_json(
    conn: Connection,
    *,
    case_row: dict[str, Any],
    turn_snapshot: dict[str, Any],
    revision_no: int,
    explicit_claims: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Assemble, hard-validate Claims, and sanitize immutable report_json for S3 or S7."""
    case_id = int(case_row["case_id"])
    org_code = str(case_row["org_code"])
    pinned_pid = assert_publish_snapshot_exists(conn, case_row.get("publish_id"))
    building_id = case_row.get("building_id")
    current_fv = int(case_row["fact_version"])
    snap_json = dict(turn_snapshot.get("response_json") or {})

    if building_id is not None:
        bs = get_building_summary(
            conn,
            building_id=int(building_id),
            org_code=org_code,
            publish_id=pinned_pid,
            strict_snapshot=True,
        )
        assert bs is not None
        verified_alias = str(bs["building_alias"])
        short_alias = str(bs["short_alias"])
    else:
        verified_alias = "未绑定台账楼幢（新建房屋试点）"
        short_alias = "新建评估房屋"

    from app.config import get_settings

    forbidden = (
        []
        if get_settings().internal_unmasked_mode
        else get_forbidden_identifiers_for_case(
            conn,
            case_id=case_id,
            building_id=int(building_id) if building_id is not None else None,
            org_code=org_code,
        )
    )

    if "workflow_version" not in case_row:
        wf_val = conn.execute(
            text("SELECT workflow_version FROM assessment_case WHERE case_id = :case_id LIMIT 1"),
            {"case_id": case_id},
        ).scalar_one_or_none()
        case_row = {**case_row, "workflow_version": str(wf_val or "s3")}

    template_version = determine_case_template_version(case_row)
    raw_tracks = case_row.get("tracks", ["repair_fund"])
    if not isinstance(raw_tracks, (list, tuple)) or not all(isinstance(t, str) for t in raw_tracks):
        raise ExportBlockedError("template_mismatch", "事项轨道结构不合法。")
    tracks = list(raw_tracks)
    all_selected_editions, editions_by_track = _resolve_editions_by_track(
        conn, case_row=case_row, tracks=tracks,
    )

    explicit_list = _normalize_explicit_claims(explicit_claims) if explicit_claims is not None else None

    # S3 compatibility path (single repair_fund track on workflow_version='s3')
    if template_version == DEFAULT_TEMPLATE_VERSION:
        if "_report_sections" in snap_json and "_facts_summary" in snap_json:
            building_alias = str(snap_json.get("_building_alias") or verified_alias)
            report_sections = _strip_preview_only_sections(snap_json["_report_sections"])
            _refresh_clause_references_from_disk(conn, report_sections)
            facts_summary = list(snap_json["_facts_summary"])
            claims_to_validate: Sequence[Any] = (
                explicit_list
                if explicit_list is not None
                else list(snap_json.get("_claims") or [])
            )
            emergency_active = bool(snap_json.get("emergency_active", False))
            emergency_warning = str(snap_json.get("warning") or "") if emergency_active else ""
        else:
            facts = list_active_facts(conn, case_id=case_id)
            qa = evaluate_s3_turn(
                conn,
                case_row=case_row,
                org_code=org_code,
                facts=facts,
                user_text=None,
                requested_intent=str(snap_json.get("intent") or "new_case"),
                emergency_from_text=bool(snap_json.get("emergency_active", False)),
            )
            building_alias = qa.building_alias
            report_sections = _strip_preview_only_sections(qa.report_sections)
            facts_summary = qa.facts_summary
            claims_to_validate = (
                explicit_list if explicit_list is not None else list(qa.claims)
            )
            emergency_active = qa.emergency_active
            emergency_warning = EMERGENCY_WARNING_TEXT if emergency_active else ""

        if tracks != ["repair_fund"]:
            raise ExportBlockedError("template_mismatch", "S3 模板只允许维修资金单轨。")

        evidence_registry = _build_authoritative_evidence_registry(
            conn,
            claims=claims_to_validate,
            org_code=org_code,
            case_id=case_id,
            building_id=int(building_id) if building_id is not None else None,
            publish_id=pinned_pid,
            short_alias=short_alias,
            fact_version=current_fv,
            strict_clause_pdf=(explicit_claims is not None),
        )
        if explicit_list is None:
            claims_to_validate = _render_auto_claims(claims_to_validate, evidence_registry)
        return build_s3_report_json(
            case_id=case_id,
            revision_no=revision_no,
            building_alias=building_alias,
            selected_editions=all_selected_editions,
            facts_summary=facts_summary,
            report_sections=report_sections,
            claims=claims_to_validate,
            emergency_active=emergency_active,
            emergency_warning=emergency_warning,
            evidence_registry=evidence_registry,
            current_org_code=org_code,
            current_building_id=int(building_id) if building_id is not None else None,
            current_fact_version=current_fv,
            forbidden_tokens=forbidden,
        )

    # S7 multi-track path (s7_multitrack_v1)
    facts = list_active_facts(conn, case_id=case_id)
    auto_claims, facts_summary = _collect_auto_s7_claims(
        conn,
        case_id=case_id,
        org_code=org_code,
        building_id=int(building_id) if building_id is not None else None,
        short_alias=short_alias,
        fact_version=current_fv,
        snap_json=snap_json,
        facts=facts,
    )
    claims_to_validate = explicit_list if explicit_list is not None else auto_claims

    evidence_registry = _build_authoritative_evidence_registry(
        conn,
        claims=claims_to_validate,
        org_code=org_code,
        case_id=case_id,
        building_id=int(building_id) if building_id is not None else None,
        publish_id=pinned_pid,
        short_alias=short_alias,
        fact_version=current_fv,
        strict_clause_pdf=True,
    )
    if explicit_list is None:
        claims_to_validate = _render_auto_claims(claims_to_validate, evidence_registry)

    historical_editions, has_hist_suggestion = _collect_building_history_editions(
        conn,
        building_id=int(building_id) if building_id is not None else None,
        publish_id=pinned_pid,
        org_code=org_code,
    )

    facts_map: dict[str, Any] = {}
    for f in facts:
        fv = f.get("fact_value")
        facts_map[str(f["fact_key"])] = (
            fv.get("value") if isinstance(fv, dict) and "value" in fv else fv
        )

    emergency_from_snap = bool(snap_json.get("emergency_active", False))
    if facts_map.get("repair.active_falling_risk") == "否":
        emergency_from_snap = False
    rule_eval = evaluate_case_rules(
        tracks=tracks,
        facts=facts_map,
        user_text=None,
        intent=str(snap_json.get("intent") or case_row.get("case_mode") or "new_case"),
        emergency_from_text=emergency_from_snap,
        has_historical_repair_suggestion=has_hist_suggestion,
    )
    emergency_active = bool(rule_eval.emergency_active)
    emergency_warning = EMERGENCY_WARNING_TEXT if emergency_active else ""

    diag_by_track, _ = _load_track_inference_snapshots(
        conn, case_id=case_id, fact_version=current_fv
    )

    track_sections: list[TrackReportSection] = []
    for t in tracks:
        t_verdict = rule_eval.track_verdicts.get(t)
        diag = diag_by_track.get(t)
        if diag is not None:
            payload_d = dict(diag.get("payload") or {})
            dist = payload_d.get("distribution") if isinstance(payload_d.get("distribution"), dict) else None
            # Catalog counts are not the calibrated retrieval's effective sample size.
            n_eff = None
            bt_status = "unverified"
            diag_mode = str(diag["mode"])
            if diag_mode not in {"rule_only", "rejected_unverified"}:
                diag_mode = "rule_only"
            reason_code = str(diag["reason_code"])
        else:
            dist = None
            n_eff = None
            bt_status = "unverified"
            diag_mode = t_verdict.diagnostic_mode if t_verdict else "rule_only"
            reason_code = "online_retrieval_not_bound"

        track_sections.append(
            TrackReportSection(
                track=t,
                track_label=TRACK_DISPLAY_LABELS.get(t, t),
                selected_editions=editions_by_track.get(t, ()),
                diagnostic_mode=diag_mode,
                reason_code=reason_code,
                hard_blocked=bool(t_verdict.hard_blocked) if t_verdict else False,
                conclusion_summary=(
                    t_verdict.summary_text
                    if t_verdict and t_verdict.summary_text
                    else "仅展示受控规则判断与历史分布参考，不作为本楼法定评级或批准结论。"
                ),
                distribution=dist,
                n_eff=n_eff,
                sample_count=int((diag.get("payload") or {}).get("sample_count") or 0) if diag else 0,
                backtest_status=bt_status,
                missing_materials=tuple(rule_eval.missing_materials),
                boundary_notes=(*rule_eval.boundary_notes,
                                "分布仅为同机构历史目录样本统计，不是经校准的相似度检索，"
                                "不代表本楼评级或资格；正式在线倾向功能尚未启用。"),
            )
        )

    recommendations = list(rule_eval.recommendations) if rule_eval.recommendations else (
        [
            "首要处置：立即执行人员撤离与地面警戒隔离，联系物业及应急/专业处置部门到场；严禁人员靠近拍照或测量裂缝宽度。",
            "待应急排险稳定后，按缺失材料清单补充完工/验收、复查及现场核实材料。",
            f"免责边界：{DISCLAIMER_TEXT}（复核状态：unreviewed）。",
        ]
        if emergency_active
        else [
            "优先确认现场是否存在即时掉块或结构失稳风险；如存在，先撤离并隔离现场。",
            "按缺失材料清单补充完工/验收、复查及现场核实材料；未核实前不输出法定评级或维修资金批准结论。",
            f"免责边界：{DISCLAIMER_TEXT}（复核状态：unreviewed）。",
        ]
    )

    return build_s7_multitrack_report_json(
        case_id=case_id,
        revision_no=revision_no,
        fact_version=current_fv,
        building_alias=str(snap_json.get("_building_alias") or verified_alias),
        tracks=tracks,
        selected_editions=all_selected_editions,
        evidence_registry=evidence_registry,
        claims=claims_to_validate,
        track_sections=track_sections,
        facts_summary=facts_summary,
        risk_conclusions=rule_eval.risk_conclusions,
        missing_materials=rule_eval.missing_materials,
        boundary_notes=rule_eval.boundary_notes,
        recommendations=recommendations,
        historical_editions=historical_editions,
        emergency_active=emergency_active,
        emergency_warning=emergency_warning,
        template_version=S7_TEMPLATE_VERSION,
        current_org_code=org_code,
        current_building_id=int(building_id) if building_id is not None else None,
        forbidden_tokens=forbidden,
    )


def assert_no_forbidden_identifiers(
    conn: Connection,
    *,
    payload: dict[str, Any],
    case_id: int,
    building_id: int | None,
    org_code: str,
) -> None:
    """Fail closed if any forbidden identifier (zhuang_id, unique_code, raw_id, org_code) leaks."""
    forbidden = get_forbidden_identifiers_for_case(
        conn,
        case_id=case_id,
        building_id=building_id,
        org_code=org_code,
    )
    serialized = json.dumps(payload, ensure_ascii=False)
    for token in forbidden:
        if token and token in serialized:
            raise ValueError("Report payload violated redaction boundary (forbidden identifier detected)")


def resolve_report_file(rel_path: str | None) -> Path | None:
    """Safely resolve a relative report artifact path under REPORT_OUTPUT_DIR."""
    if not rel_path:
        return None
    base = get_settings().report_output_dir.resolve()
    candidate = (base / rel_path).resolve()
    try:
        if not candidate.is_relative_to(base):
            return None
    except ValueError:
        return None
    if not candidate.is_file() or candidate.stat().st_size == 0:
        return None
    return candidate

"""Sanitized AI A/B crosscheck orchestration service (never holds DB locks during LLM I/O)."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping, Sequence

from sqlalchemy import Connection

from app.config import get_settings
from app.db import db_begin
from app.llm_gateway import (
    BundleBuildRequest,
    CellExcerptInput,
    ClauseLocatorInput,
    CrosscheckResult,
    FactInput,
    LLMGatewayClient,
    OutboundAuthorization,
    SourceProvenance,
    persist_crosscheck_run,
    persist_outbound_audit,
    run_ab_crosscheck,
)
from app.repo.case_repo import get_case_for_org, insert_case_event, list_active_facts
from app.repo.report_repo import get_forbidden_identifiers_for_case
from core.ontology import is_unknown_value


def build_bundle_request_for_case(
    conn: Connection,
    *,
    case_row: Mapping[str, Any],
    org_code: str,
    track: str,
    facts: Sequence[Mapping[str, Any]],
    evidence_items: Sequence[Mapping[str, Any]],
) -> BundleBuildRequest:
    """Construct an allowlist ``BundleBuildRequest`` with full server-side provenance."""
    case_id = int(case_row["case_id"])
    publish_id = int(case_row["publish_id"]) if case_row.get("publish_id") is not None else None
    fact_version = int(case_row["fact_version"])
    building_id = int(case_row["building_id"]) if case_row.get("building_id") is not None else None

    forbidden = get_forbidden_identifiers_for_case(
        conn,
        case_id=case_id,
        building_id=building_id,
        org_code=org_code,
    )

    fact_inputs: list[FactInput] = []
    unknown_items: list[str] = []
    for f in facts:
        if f.get("verify_status") == "superseded":
            continue
        fkey = str(f["fact_key"])
        vstat = str(f.get("verify_status") or "confirmed")
        fv = f.get("fact_value")
        val = fv.get("value") if isinstance(fv, dict) else fv
        if vstat == "unknown" or is_unknown_value(val):
            unknown_items.append(fkey)
            norm_stat = "unknown"
        else:
            norm_stat = "confirmed"
        ev_id = str(f.get("evidence_id") or f"fact:{f.get('fact_id')}")
        fact_inputs.append(
            FactInput(
                fact_key=fkey,
                fact_value=val if val is not None else "unknown",
                verify_status=norm_stat,
                internal_evidence_id=ev_id,
                provenance=SourceProvenance.real_record(
                    source_kind="case_fact",
                    source_id=ev_id,
                    fields=["fact_key", "fact_value"],
                    org_code=org_code,
                    derived=True,
                ),
            )
        )

    cell_excerpts: list[CellExcerptInput] = []
    clauses: list[ClauseLocatorInput] = []
    for ev in evidence_items:
        kind = str(ev.get("kind") or "")
        eid = str(ev.get("evidence_id") or "")
        if not eid:
            continue
        if kind == "excel_cell":
            cell_excerpts.append(
                CellExcerptInput(
                    subject_role="self_history",
                    subject_alias="当前评估楼幢",
                    field_label=str(ev.get("title") or ev.get("cell") or "历史记录"),
                    excerpt=str(ev.get("summary") or ""),
                    internal_evidence_id=eid,
                    provenance=SourceProvenance.real_record(
                        source_kind="building_excerpt",
                        source_id=eid,
                        fields=["field_label", "excerpt"],
                        org_code=org_code,
                    ),
                    event_date=ev.get("detection_date"),
                )
            )
        elif kind == "neighbor_chunk":
            cell_excerpts.append(
                CellExcerptInput(
                    subject_role="neighbor_reference",
                    subject_alias=str(ev.get("neighbor_alias") or "邻楼参考"),
                    field_label="邻楼参考摘要",
                    excerpt=str(ev.get("summary") or ""),
                    internal_evidence_id=eid,
                    provenance=SourceProvenance.real_record(
                        source_kind="neighbor_excerpt",
                        source_id=eid,
                        fields=["field_label", "excerpt"],
                        org_code=org_code,
                    ),
                    event_date=ev.get("detection_date"),
                )
            )
        elif kind == "clause" and bool(ev.get("pdf_available")):
            clauses.append(
                ClauseLocatorInput(
                    edition_code=str(ev.get("edition_code") or ""),
                    clause_no=str(ev.get("clause_no") or ""),
                    text_part=str(ev.get("text_part") or "正文"),
                    citable=True,
                    transcription_verified=True,
                    internal_evidence_id=eid,
                    provenance=SourceProvenance.real_record(
                        source_kind="standard_clause",
                        source_id=eid,
                        fields=["edition_code", "clause_no", "clause_excerpt"],
                        org_code=org_code,
                    ),
                    page_from=ev.get("page_from"),
                    page_to=ev.get("page_to"),
                    clause_excerpt=str(ev.get("summary") or ""),
                )
            )

    return BundleBuildRequest(
        case_id=case_id,
        publish_id=publish_id,
        fact_version=fact_version,
        track=track,
        facts=fact_inputs,
        unknown_items=unknown_items,
        cell_excerpts=cell_excerpts,
        clauses=clauses,
        forbidden_tokens=forbidden,
    )


def run_case_crosscheck_outside_lock(
    *,
    case_id: int,
    org_code: str,
    expected_fact_version: int,
    evidence_items: Sequence[Mapping[str, Any]],
    actor: str,
    authorization: OutboundAuthorization | None = None,
    client: LLMGatewayClient | None = None,
    user_text: str | None = None,
    intent: str = "new_case",
    has_historical_repair_suggestion: bool = False,
) -> list[dict[str, Any]]:
    """Run per-track A/B crosscheck completely outside any DB transaction lock.

    Late responses are persisted strictly under ``expected_fact_version`` and NEVER
    overwrite a newer ``fact_version`` on ``assessment_case``.
    """
    settings = get_settings()
    # Serialize the short snapshot read with fact writers; release before any I/O.
    evidence_items = deepcopy(evidence_items)
    with db_begin() as conn:
        case_row = get_case_for_org(conn, case_id=case_id, org_code=org_code, for_update=True)
        if case_row is None or int(case_row["fact_version"]) != expected_fact_version:
            return []
        facts = list_active_facts(conn, case_id=case_id)
        if any(int(f["case_id"]) != case_id or int(f["fact_version"]) > expected_fact_version for f in facts):
            raise ValueError("crosscheck_fact_snapshot_mismatch")
        tracks = [str(t).strip() for t in (case_row.get("tracks") or ["repair_fund"]) if str(t).strip()]
        requests_by_track = {
            t: build_bundle_request_for_case(
                conn,
                case_row=case_row,
                org_code=org_code,
                track=t,
                facts=facts,
                evidence_items=evidence_items,
            )
            for t in tracks
        }

    # Execute LLM gateway / offline fallback WITHOUT holding any DB connection or lock
    gw_client = client or LLMGatewayClient.from_settings()
    results_by_track: dict[str, CrosscheckResult] = {}
    for t, breq in requests_by_track.items():
        results_by_track[t] = run_ab_crosscheck(
            bundle_request=breq,
            authorization=authorization,
            client=gw_client,
            model_a=settings.llm_model or None,
            model_b=settings.llm_model or None,
            user_text=user_text,
            intent=intent,
            has_historical_repair_suggestion=has_historical_repair_suggestion,
            conn=None,
        )

    # Short write transaction binding results strictly to expected_fact_version
    persisted_items: list[dict[str, Any]] = []
    with db_begin() as conn:
        latest_case = get_case_for_org(conn, case_id=case_id, org_code=org_code, for_update=True)
        if latest_case is None:
            return []
        live_fv = int(latest_case["fact_version"])
        is_stale = live_fv != expected_fact_version

        for t, res in results_by_track.items():
            if res.fact_version != expected_fact_version or (
                res.run_record is not None and res.run_record.fact_version != expected_fact_version
            ):
                raise ValueError("crosscheck_result_version_mismatch")
            audit_id = persist_outbound_audit(conn, res.outbound_audit)
            if res.run_record is not None:
                run_rec = res.run_record
                if run_rec.outbound_audit_id is None:
                    from dataclasses import replace

                    run_rec = replace(run_rec, outbound_audit_id=audit_id)
                run_id = persist_crosscheck_run(conn, run_rec)
            else:
                run_id = None

            if not is_stale:
                safe = res.to_safe_dict()
                safe["run_id"] = run_id
                safe["label"] = "AI 初判，待核验"
                safe["is_current"] = True
                persisted_items.append(safe)

        insert_case_event(
            conn,
            case_id=case_id,
            from_status=str(latest_case["status"]),
            to_status=str(latest_case["status"]),
            actor=actor,
            detail={
                "event_type": "crosscheck_completed_stale_version" if is_stale else "crosscheck_completed",
                "fact_version": expected_fact_version,
                "live_fact_version": live_fv,
                "stale": is_stale,
                "tracks": list(results_by_track.keys()),
            },
        )

    return persisted_items

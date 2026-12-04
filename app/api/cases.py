"""Cases, conversations, idempotent Q&A messages, fact confirmation, inference, and SSE APIs."""

from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy.exc import IntegrityError

from app.api.deps import build_capabilities_payload, get_current_user
from app.config import get_settings
from app.db import db_begin, db_connect, run_db_read
from app.repo.building_repo import (
    assert_publish_snapshot_exists,
    get_building_summary,
    search_buildings,
)
from app.repo.case_repo import (
    bind_case_building,
    bump_case_fact_version,
    create_assessment_case,
    create_conversation,
    get_active_editions_for_tracks,
    get_active_publish_id,
    get_case_for_org,
    get_conversation_with_case_for_org,
    get_latest_conversation_for_case,
    get_latest_turn_snapshot,
    get_message_by_client_msg_id,
    get_turn_snapshot_for_client_msg,
    insert_case_event,
    insert_confirmed_fact_for_version,
    insert_message,
    insert_turn_snapshot,
    list_active_facts,
    list_messages,
    record_fact_and_bump_version,
    set_pending_building_clarification,
    update_case_status,
    update_case_tracks_and_editions,
    update_turn_snapshot_response,
)
from app.repo.evidence_repo import get_verified_clauses_for_edition
from app.repo.report_repo import list_revisions_for_case
from app.schemas.cases import (
    CaseDetailResponse,
    CaseInferenceResponse,
    ConfirmFactRequest,
    ConversationCreateResponse,
    CreateCaseRequest,
    CreateCaseResponse,
    SendMessageRequest,
    TurnResponse,
)
from app.services.auth import SessionUser
from app.services.crosscheck_service import run_case_crosscheck_outside_lock
from app.services.inference_service import compute_case_inference, read_case_inference
from app.services.s3_qa import (
    QUESTION_BY_ID,
    _validate_user_text,
    detect_active_emergency,
    evaluate_s3_turn,
    evaluate_s6_turn,
    normalize_fact_answer,
)
from app.services.sse_service import stream_case_events
from core.questions import (
    SLOT_BY_KEY,
    UNKNOWN_ANSWER_OPTIONS,
    detect_building_switch_intent,
    extract_facts_from_user_text,
    resolve_tracks_for_purpose,
)
from core.report import build_excel_conclusion

router = APIRouter(tags=["cases"])

VALID_TRACKS = frozenset({"repair_fund", "safety"})


def _try_bind_building_from_text(
    conn: Any,
    *,
    org_code: str,
    user_text: str,
) -> dict[str, Any] | None:
    """Match an authorized building by zhuang_id, unique_code, or address mentioned in text."""
    raw = (user_text or "").strip()
    if not raw:
        return None
    low = raw.lower()
    candidates = search_buildings(conn, org_code=org_code, q="", limit=None)
    matched: list[dict[str, Any]] = []
    for b in candidates:
        tokens = [
            str(b.get("zhuang_id") or "").strip(),
            str(b.get("unique_code") or "").strip(),
            str(b.get("address") or "").strip(),
        ]
        if any(tok and len(tok) >= 4 and tok.lower() in low for tok in tokens):
            matched.append(b)
    if len(matched) == 1:
        return matched[0]
    return None


def _payload_sha256(data: dict[str, Any]) -> str:
    canonical = json.dumps(data, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _extract_and_record_user_facts(
    conn: Any,
    *,
    case_row: dict[str, Any],
    org_code: str,
    user_text: str,
    current_fv: int,
    actor: str,
    facts: list[dict[str, Any]],
) -> tuple[int, list[dict[str, Any]]]:
    """Extract facts from user text without overwriting confirmed/unknown answers."""
    existing_keys = {
        str(f.get("fact_key") or "")
        for f in facts
        if str(f.get("verify_status") or "") in {"confirmed", "unknown"}
    }
    extracted = extract_facts_from_user_text(
        user_text,
        tracks=("repair_fund", "safety"),
    )
    updated = False
    for qid, fkey, norm_val, v_status in extracted:
        if fkey in existing_keys:
            continue
        new_fv, _bumped = record_fact_and_bump_version(
            conn,
            case_id=int(case_row["case_id"]),
            org_code=org_code,
            question_id=qid,
            fact_key=fkey,
            fact_value={"value": norm_val},
            source="user",
            verify_status=v_status,
            current_fact_version=current_fv,
            from_status=str(case_row["status"]),
            actor=actor,
            building_id=case_row.get("building_id"),
        )
        current_fv = new_fv
        case_row["fact_version"] = new_fv
        case_row["status"] = "confirming_facts"
        existing_keys.add(fkey)
        updated = True
        if fkey == "assessment.purpose_type":
            new_tracks, _ = resolve_tracks_for_purpose(
                norm_val,
                fallback=list(case_row.get("tracks") or ["repair_fund"]),
            )
            if new_tracks != list(case_row.get("tracks") or []):
                new_eds = get_active_editions_for_tracks(conn, new_tracks)
                update_case_tracks_and_editions(
                    conn,
                    case_id=int(case_row["case_id"]),
                    org_code=org_code,
                    tracks=new_tracks,
                    selected_editions=new_eds,
                )
                case_row["tracks"] = new_tracks
                case_row["selected_editions"] = new_eds
    if updated:
        return current_fv, list_active_facts(conn, case_id=int(case_row["case_id"]))
    return current_fv, facts


def _apply_preliminary_excel_conclusion(
    conn: Any,
    *,
    conversation_id: int,
    case_row: dict[str, Any],
    qa: Any,
    facts: list[dict[str, Any]],
    inference_tracks: list[dict[str, Any]],
) -> None:
    """Attach Excel 5-column preliminary conclusion & concise answer in unmasked mode."""
    if not get_settings().internal_unmasked_mode:
        return
    if getattr(qa, "questions", None):
        return
    if getattr(qa, "intent", "") in {"history_playback", "out_of_scope", "old_standard"}:
        return
    pending = getattr(qa, "pending_building_clarification", None)
    if isinstance(pending, dict) and pending.get("status") == "pending":
        return

    user_msgs = [
        str(m.get("content") or "").strip()
        for m in list_messages(conn, conversation_id=conversation_id)
        if str(m.get("role") or "") == "user"
        and str(m.get("content") or "").strip()
        and not str(m.get("content") or "").strip().startswith("事实确认/更新：")
    ]
    initial_desc = user_msgs[0] if user_msgs else ""
    history_events = (
        (qa.sections_preview or {}).get("history_playback", {}).get("events") or []
    )
    excel = build_excel_conclusion(
        tracks=list(case_row.get("tracks") or ["repair_fund", "safety"]),
        facts=facts,
        inference_tracks=inference_tracks,
        history_events=history_events,
        initial_description=initial_desc,
        building_label=str(getattr(qa, "building_alias", "") or ""),
        emergency_active=bool(getattr(qa, "emergency_active", False)),
    )
    if isinstance(qa.sections_preview, dict):
        qa.sections_preview["excel_conclusion"] = excel
    if isinstance(qa.report_sections, dict):
        qa.report_sections["excel_conclusion"] = excel
    qa.answer = (
        f"【{excel['title']}｜{excel['severity_badge']}】\n"
        f"- 现场检查检测情况及主要损坏：{excel['damage_and_inspection']}\n"
        f"- 鉴定结论：{excel['conclusion_code']}\n"
        f"- 鉴定结论名称：{excel['conclusion_name']}\n"
        f"- 鉴定结论解释：{excel['conclusion_explanation']}\n"
        f"- 验算评级结果：{excel['rating_result']}\n"
        f"- 处理建议结论：{excel['suggestion_conclusion']}"
    )


def _evidence_ids_from(items: Any) -> list[str]:
    """Collect non-empty evidence ids; optional references deliberately carry ``None``."""
    ids: list[str] = []
    for item in items or []:
        value = (
            item.get("evidence_id")
            if isinstance(item, dict)
            else getattr(item, "evidence_id", None)
        )
        if value:
            ids.append(str(value))
    return ids


def _validated_turn_payload(resp_dict: dict[str, Any]) -> dict[str, Any]:
    """Validate before persisting so a bad snapshot never lands in the database."""
    TurnResponse.model_validate(resp_dict)
    return resp_dict


def _serialize_turn_response(
    *,
    turn_id: int,
    case_id: int,
    conversation_id: int,
    message_id: int,
    fact_version: int,
    qa: Any,
    inference: list[dict[str, Any]] | None = None,
    ai_crosscheck: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "turn_id": turn_id,
        "case_id": case_id,
        "conversation_id": conversation_id,
        "message_id": message_id,
        "status": qa.status,
        "intent": qa.intent,
        "emergency_active": qa.emergency_active,
        "warning": qa.warning,
        "answer": qa.answer,
        "sections_preview": qa.sections_preview,
        "questions": qa.questions,
        "evidence": qa.evidence,
        "facts": qa.facts,
        "allowed_intents": qa.allowed_intents,
        "fact_version": fact_version,
        "workflow_version": getattr(qa, "workflow_version", "s3"),
        "pending_building_clarification": getattr(qa, "pending_building_clarification", None),
        "question_plan_meta": getattr(qa, "question_plan_meta", None),
        "inference": list(inference or []),
        "ai_crosscheck": list(ai_crosscheck or []),
        "neighbor_references": list(getattr(qa, "neighbor_references", None) or []),
        # Stored inside turn_snapshot.response_json for freeze without re-inference
        "_report_sections": qa.report_sections,
        "_facts_summary": qa.facts_summary,
        "_claims": qa.claims,
        "_building_alias": qa.building_alias,
    }


@router.post("/cases", response_model=CreateCaseResponse, status_code=status.HTTP_201_CREATED)
def create_case(
    payload: CreateCaseRequest,
    current_user: SessionUser = Depends(get_current_user),
) -> CreateCaseResponse:
    """Create an assessment case pinned to active publish_id (S3 single-track or Wave-04 S7)."""
    if payload.edition_overrides:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="当前在线评估仅采用最新现行标准，不支持历史旧版覆写（edition_overrides）",
        )

    tracks = [t.strip() for t in payload.tracks if t and t.strip()]
    if not tracks:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="请至少选择一条评估轨道",
        )
    if len(tracks) != len(set(tracks)):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="评估轨道列表存在重复项",
        )
    unknown_tracks = [t for t in tracks if t not in VALID_TRACKS]
    if unknown_tracks:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"不支持的评估轨道：{', '.join(unknown_tracks)}",
        )

    settings = get_settings()
    if not settings.wave04_prototype_enabled:
        if tracks != ["repair_fund"]:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="S3 试点仅开放 repair_fund 轨道",
            )
        workflow_version = "s3"
    else:
        workflow_version = "s7"

    with db_begin() as conn:
        publish_id = get_active_publish_id(conn)
        if publish_id is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="暂无已发布的治理数据版本（governance_publish）",
            )
        assert_publish_snapshot_exists(conn, publish_id)

        building_alias = (
            "未绑定台账楼幢（新建房屋试点）"
            if workflow_version == "s3"
            else "未绑定台账楼幢（新建评估）"
        )
        short_alias = "新建评估房屋"
        building_code = None
        address = None
        display_name = None
        if payload.building_id is not None:
            b_summary = get_building_summary(
                conn,
                building_id=payload.building_id,
                org_code=current_user.org_code,
                publish_id=publish_id,
            )
            if b_summary is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="未找到该楼幢或当前机构无权访问",
                )
            building_alias = b_summary["building_alias"]
            short_alias = b_summary["short_alias"]
            building_code = b_summary.get("building_code")
            address = b_summary.get("address")
            display_name = b_summary.get("display_name")

        selected_editions = get_active_editions_for_tracks(conn, tracks)
        created = create_assessment_case(
            conn,
            building_id=payload.building_id,
            publish_id=publish_id,
            tracks=tracks,
            selected_editions=selected_editions,
            org_code=current_user.org_code,
            case_mode=payload.case_mode,
            created_by=current_user.username,
            initial_description=payload.initial_description,
            workflow_version=workflow_version,
        )
        new_case_id = int(created["case_id"])
        if workflow_version != "s3":
            if payload.purpose_ambiguous:
                insert_confirmed_fact_for_version(
                    conn,
                    case_id=new_case_id,
                    question_id="q_assessment_purpose",
                    fact_key="assessment.purpose_type",
                    fact_value={"value": None},
                    source="system",
                    verify_status="pending",
                    fact_version=int(created["fact_version"]),
                    org_code=current_user.org_code,
                    building_id=payload.building_id,
                )
            elif payload.initial_purpose and payload.initial_purpose.strip():
                try:
                    p_val, p_status = normalize_fact_answer(
                        "q_assessment_purpose", payload.initial_purpose.strip()
                    )
                except ValueError:
                    p_val, p_status = payload.initial_purpose.strip(), "confirmed"
                insert_confirmed_fact_for_version(
                    conn,
                    case_id=new_case_id,
                    question_id="q_assessment_purpose",
                    fact_key="assessment.purpose_type",
                    fact_value={"value": p_val},
                    source="user",
                    verify_status=p_status,
                    fact_version=int(created["fact_version"]),
                    org_code=current_user.org_code,
                    building_id=payload.building_id,
                )

    return CreateCaseResponse(
        case_id=int(created["case_id"]),
        building_id=created["building_id"],
        building_alias=building_alias,
        short_alias=short_alias,
        building_code=building_code,
        address=address,
        display_name=display_name,
        publish_id=int(created["publish_id"]),
        tracks=list(created["tracks"]),
        selected_editions=list(created["selected_editions"] or []),
        edition_overrides=list(created["edition_overrides"] or []),
        status=str(created["status"]),
        fact_version=int(created["fact_version"]),
        case_mode=str(created["case_mode"]),
        workflow_version=str(created.get("workflow_version") or workflow_version),
    )


@router.post(
    "/cases/{case_id}/conversations",
    response_model=ConversationCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_case_conversation(
    case_id: int,
    current_user: SessionUser = Depends(get_current_user),
) -> ConversationCreateResponse:
    """Create a conversation bound to an org-owned assessment case (inherits case facts)."""
    with db_begin() as conn:
        case_row = get_case_for_org(conn, case_id=case_id, org_code=current_user.org_code, for_update=True)
        if case_row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="未找到该评估事项或当前机构无权访问",
            )
        conv = create_conversation(conn, case_id=case_id, created_by=current_user.username)
        insert_case_event(
            conn,
            case_id=case_id,
            from_status=str(case_row["status"]),
            to_status=str(case_row["status"]),
            actor=current_user.username,
            detail={
                "event_type": "conversation_created",
                "conversation_id": int(conv["conversation_id"]),
                "fact_version": int(case_row["fact_version"]),
            },
        )
    return ConversationCreateResponse(
        conversation_id=int(conv["conversation_id"]),
        case_id=int(conv["case_id"]),
        status=str(conv["status"]),
        fact_version=int(case_row["fact_version"]),
    )


@router.get("/cases/{case_id}", response_model=CaseDetailResponse)
def get_case_detail(
    case_id: int,
    current_user: SessionUser = Depends(get_current_user),
) -> CaseDetailResponse:
    """Recover full case state, messages, latest snapshot, facts, questions, inference, and revisions."""
    with db_connect() as conn:
        case_row = get_case_for_org(conn, case_id=case_id, org_code=current_user.org_code)
        if case_row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="未找到该评估事项或当前机构无权访问",
            )

        workflow_version = str(case_row.get("workflow_version") or "s3")
        pinned_pid = assert_publish_snapshot_exists(conn, case_row.get("publish_id"))
        building_alias = (
            "未绑定台账楼幢（新建房屋试点）"
            if workflow_version == "s3"
            else "未绑定台账楼幢（新建评估）"
        )
        short_alias = "新建评估房屋"
        building_code = None
        zhuang_id = None
        unique_code = None
        address = None
        display_name = None
        if case_row["building_id"] is not None:
            b_summary = get_building_summary(
                conn,
                building_id=int(case_row["building_id"]),
                org_code=current_user.org_code,
                publish_id=pinned_pid,
                strict_snapshot=True,
            )
            assert b_summary is not None
            building_alias = b_summary["building_alias"]
            short_alias = b_summary["short_alias"]
            building_code = b_summary.get("building_code")
            zhuang_id = b_summary.get("zhuang_id")
            unique_code = b_summary.get("unique_code")
            address = b_summary.get("address")
            display_name = b_summary.get("display_name")

        conv = get_latest_conversation_for_case(conn, case_id=case_id)
        messages_raw = (
            list_messages(conn, conversation_id=int(conv["conversation_id"]))
            if conv is not None
            else []
        )
        messages_out = [
            {
                "message_id": int(m["message_id"]),
                "client_msg_id": str(m["client_msg_id"]),
                "role": str(m["role"]),
                "intent": m["intent"],
                "content": str(m["content"]),
                "created_at": m["created_at"].isoformat(),
            }
            for m in messages_raw
        ]

        inf_view = read_case_inference(conn, case_row=case_row)
        snap = get_latest_turn_snapshot(conn, case_id=case_id)
        latest_turn = None
        pending_questions: list[dict[str, Any]] = []
        evidence: list[dict[str, Any]] = []
        neighbor_references: list[dict[str, Any]] = []
        emergency_active = False
        emergency_warning = None

        if snap is not None and isinstance(snap["response_json"], dict):
            rj = dict(snap["response_json"])
            rj["turn_id"] = int(snap["turn_id"])

            clause_editions = {
                str(ev_item.get("edition_code") or "")
                for ev_item in list(rj.get("evidence") or [])
                if ev_item.get("kind") == "clause" and ev_item.get("edition_code")
            }
            if not clause_editions:
                clause_editions = {"京建发〔2010〕272号"}
            verified_clauses_by_ed: dict[str, dict[str, dict[str, Any]]] = {}
            for ed_id in clause_editions:
                verified_clauses_by_ed[ed_id] = {
                    c["clause_no"]: c
                    for c in get_verified_clauses_for_edition(conn, edition_id=ed_id)
                }

            refreshed_ev = []
            for ev_item in list(rj.get("evidence") or []):
                if ev_item.get("kind") == "clause":
                    ed_id = str(ev_item.get("edition_code") or "京建发〔2010〕272号")
                    cno = str(ev_item.get("clause_no") or "")
                    vc = verified_clauses_by_ed.get(ed_id, {}).get(cno)
                    pdf_ok = bool(vc and vc.get("pdf_available"))
                    p_from = vc["page_from"] if (vc and pdf_ok) else None
                    p_to = vc["page_to"] if (vc and pdf_ok) else None
                    eid = ev_item["evidence_id"]
                    ev_copy = dict(ev_item)
                    ev_copy["pdf_available"] = pdf_ok
                    ev_copy["available"] = pdf_ok
                    ev_copy["page_from"] = p_from
                    ev_copy["page_to"] = p_to
                    ev_copy["pdf_url"] = (
                        f"/api/v1/evidence/{eid}/pdf#page={p_from}"
                        if (pdf_ok and p_from)
                        else None
                    )
                    refreshed_ev.append(ev_copy)
                else:
                    refreshed_ev.append(ev_item)
            rj["evidence"] = refreshed_ev
            rj["inference"] = inf_view["tracks"]
            rj["ai_crosscheck"] = inf_view["ai_crosscheck"]
            rj["pending_building_clarification"] = case_row.get("pending_building_clarification")
            latest_turn = TurnResponse.model_validate(rj)
            pending_questions = list(rj.get("questions") or [])
            evidence = refreshed_ev
            neighbor_references = list(rj.get("neighbor_references") or [])
            emergency_active = bool(rj.get("emergency_active", False))
            emergency_warning = rj.get("warning")

        facts_rows = list_active_facts(conn, case_id=case_id)
        facts_out: list[dict[str, Any]] = []
        for f in facts_rows:
            if str(f.get("verify_status") or "") == "pending":
                continue
            qid = f.get("question_id")
            fkey = str(f["fact_key"])
            qdef = QUESTION_BY_ID.get(str(qid)) if qid else None
            fv = f.get("fact_value")
            val = fv.get("value") if isinstance(fv, dict) else fv
            facts_out.append(
                {
                    "fact_id": int(f["fact_id"]),
                    "question_id": qid,
                    "fact_key": fkey,
                    "label": qdef["label"] if qdef else fkey,
                    "value": val,
                    "source": str(f["source"]),
                    "verify_status": str(f["verify_status"]),
                    "fact_version": int(f["fact_version"]),
                    "evidence_id": f.get("evidence_id"),
                    "created_at": f["created_at"].isoformat(),
                    "options": [o.to_dict() for o in SLOT_BY_KEY[fkey].options] if fkey in SLOT_BY_KEY else [],
                    "unknown_options": [o.to_dict() for o in UNKNOWN_ANSWER_OPTIONS],
                }
            )
            if (qid == "q_active_falling_risk" or fkey in {"repair.active_falling_risk", "damage.obvious_danger_or_tilt"}) and val == "是":
                emergency_active = True

        tracks = list(case_row["tracks"] or [])
        applicable_editions = get_active_editions_for_tracks(conn, tracks)
        revisions = list_revisions_for_case(conn, case_id=case_id)

    return CaseDetailResponse(
        case_id=int(case_row["case_id"]),
        building_id=case_row["building_id"],
        building_alias=building_alias,
        short_alias=short_alias,
        building_code=building_code,
        zhuang_id=zhuang_id,
        unique_code=unique_code,
        address=address,
        display_name=display_name,
        publish_id=case_row["publish_id"],
        tracks=tracks,
        selected_editions=list(case_row["selected_editions"] or []),
        edition_overrides=list(case_row["edition_overrides"] or []),
        status=str(case_row["status"]),
        fact_version=int(case_row["fact_version"]),
        case_mode=str(case_row["case_mode"]),
        workflow_version=workflow_version,
        conversation_id=int(conv["conversation_id"]) if conv is not None else None,
        messages=messages_out,
        latest_turn=latest_turn,
        facts=facts_out,
        fact_question_definitions=[
            {
                "question_id": slot.question_id, "fact_key": slot.fact_key,
                "tier": slot.tier, "prompt": slot.prompt, "why_asked": slot.why_asked,
                "clause_ref": slot.clause_ref,
                "options": [o.to_dict() for o in slot.options],
                "unknown_options": [o.to_dict() for o in UNKNOWN_ANSWER_OPTIONS],
            }
            for slot in SLOT_BY_KEY.values() if set(slot.tracks).intersection(tracks)
        ],
        pending_questions=pending_questions,
        evidence=evidence,
        emergency_active=emergency_active,
        emergency_warning=emergency_warning,
        pending_building_clarification=case_row.get("pending_building_clarification"),
        inference=inf_view["tracks"],
        ai_crosscheck=inf_view["ai_crosscheck"],
        neighbor_references=neighbor_references,
        applicable_editions=applicable_editions,
        capabilities=build_capabilities_payload(current_user),
        report_revisions=revisions,
        created_at=case_row["created_at"].isoformat(),
        updated_at=case_row["updated_at"].isoformat(),
    )


@router.post("/conversations/{conversation_id}/messages", response_model=TurnResponse)
def send_message(
    conversation_id: int,
    payload: SendMessageRequest,
    current_user: SessionUser = Depends(get_current_user),
) -> TurnResponse:
    """Idempotently handle a controlled S3/S6 Q&A message and persist turn_snapshot."""
    # Reject NUL/C0 before any DB write so a bad message cannot abort the insert.
    _validate_user_text(payload.text)
    hash_input: dict[str, Any] = {"intent": payload.intent, "text": payload.text}
    if payload.clarification_choice is not None:
        hash_input["clarification_choice"] = payload.clarification_choice
    req_hash = _payload_sha256(hash_input)

    # Fast idempotency check
    with db_connect() as conn:
        ctx = get_conversation_with_case_for_org(
            conn,
            conversation_id=conversation_id,
            org_code=current_user.org_code,
        )
        if ctx is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="未找到该对话或当前机构无权访问",
            )
        existing_msg = get_message_by_client_msg_id(
            conn,
            conversation_id=conversation_id,
            client_msg_id=payload.client_msg_id,
        )
        if existing_msg is not None:
            if str(existing_msg["request_sha256"]) != req_hash:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="client_msg_id 重复但消息内容不一致，请使用新的 client_msg_id",
                )
            existing_turn = get_turn_snapshot_for_client_msg(
                conn,
                conversation_id=conversation_id,
                client_msg_id=payload.client_msg_id,
            )
            if existing_turn is not None:
                rj = dict(existing_turn["response_json"])
                rj["turn_id"] = int(existing_turn["turn_id"])
                return TurnResponse.model_validate(rj)

    run_crosscheck_params: dict[str, Any] | None = None
    resp_dict: dict[str, Any]

    try:
        with db_begin() as conn:
            ctx = get_conversation_with_case_for_org(
                conn,
                conversation_id=conversation_id,
                org_code=current_user.org_code,
            )
            if ctx is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="未找到该对话或当前机构无权访问",
                )
            case_id = int(ctx["case_id"])
            case_row = get_case_for_org(
                conn,
                case_id=case_id,
                org_code=current_user.org_code,
                for_update=True,
            )
            assert case_row is not None
            workflow_version = str(case_row.get("workflow_version") or "s3")

            existing_msg = get_message_by_client_msg_id(
                conn,
                conversation_id=conversation_id,
                client_msg_id=payload.client_msg_id,
            )
            if existing_msg is not None:
                if str(existing_msg["request_sha256"]) != req_hash:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="client_msg_id 重复但消息内容不一致",
                    )
                existing_turn = get_turn_snapshot_for_client_msg(
                    conn,
                    conversation_id=conversation_id,
                    client_msg_id=payload.client_msg_id,
                )
                if existing_turn is not None:
                    rj = dict(existing_turn["response_json"])
                    rj["turn_id"] = int(existing_turn["turn_id"])
                    return TurnResponse.model_validate(rj)

            current_fv = int(case_row["fact_version"])
            if payload.expected_fact_version is not None and payload.expected_fact_version != current_fv:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"事实版本已更新（当前版本 {current_fv}），请刷新后重试",
                )

            insert_message(
                conn,
                conversation_id=conversation_id,
                client_msg_id=payload.client_msg_id,
                role="user",
                intent=payload.intent,
                content=payload.text,
                request_sha256=req_hash,
            )

            emergency_from_text = detect_active_emergency(payload.text)

            if workflow_version == "s3":
                if emergency_from_text:
                    new_fv, _bumped = record_fact_and_bump_version(
                        conn,
                        case_id=case_id,
                        org_code=current_user.org_code,
                        question_id="q_active_falling_risk",
                        fact_key="repair.active_falling_risk",
                        fact_value={"value": "是"},
                        source="user",
                        verify_status="confirmed",
                        current_fact_version=current_fv,
                        from_status=str(case_row["status"]),
                        actor=current_user.username,
                        building_id=case_row.get("building_id"),
                    )
                    current_fv = new_fv
                    case_row["fact_version"] = new_fv

                facts = list_active_facts(conn, case_id=case_id)
                qa = evaluate_s3_turn(
                    conn,
                    case_row=case_row,
                    org_code=current_user.org_code,
                    facts=facts,
                    user_text=payload.text,
                    requested_intent=payload.intent,
                    emergency_from_text=emergency_from_text,
                )

                assistant_msg = insert_message(
                    conn,
                    conversation_id=conversation_id,
                    client_msg_id=f"{payload.client_msg_id}:assistant",
                    role="assistant",
                    intent=qa.intent,
                    content=qa.answer,
                    request_sha256=req_hash,
                )
                evidence_ids = _evidence_ids_from(qa.evidence)
                resp_dict = _serialize_turn_response(
                    turn_id=0,
                    case_id=case_id,
                    conversation_id=conversation_id,
                    message_id=int(assistant_msg["message_id"]),
                    fact_version=current_fv,
                    qa=qa,
                )
                resp_dict = _validated_turn_payload(resp_dict)
                snap = insert_turn_snapshot(
                    conn,
                    conversation_id=conversation_id,
                    message_id=int(assistant_msg["message_id"]),
                    case_id=case_id,
                    publish_id=case_row["publish_id"],
                    fact_version=current_fv,
                    evidence_ids=evidence_ids,
                    response_json=resp_dict,
                )
                turn_id = int(snap["turn_id"])
                resp_dict["turn_id"] = turn_id
                update_turn_snapshot_response(conn, turn_id=turn_id, response_json=resp_dict)

                next_case_status = "asking" if qa.questions else "confirming_facts"
                update_case_status(
                    conn,
                    case_id=case_id,
                    from_status=str(case_row["status"]),
                    to_status=next_case_status,
                    actor=current_user.username,
                    detail={"intent": qa.intent, "turn_id": turn_id, "fact_version": current_fv},
                )
            else:
                # Wave-04 S6 multi-track flow
                pending_clar = case_row.get("pending_building_clarification")
                just_bound_building = False
                if (
                    case_row.get("building_id") is None
                    and get_settings().internal_unmasked_mode
                    and payload.text
                ):
                    matched_b = _try_bind_building_from_text(
                        conn,
                        org_code=current_user.org_code,
                        user_text=payload.text,
                    )
                    if matched_b is not None:
                        new_bid = int(matched_b["building_id"])
                        bind_case_building(
                            conn,
                            case_id=case_id,
                            org_code=current_user.org_code,
                            building_id=new_bid,
                        )
                        case_row["building_id"] = new_bid
                        just_bound_building = True

                short_alias = None
                if case_row.get("building_id") is not None:
                    bs = get_building_summary(
                        conn,
                        building_id=int(case_row["building_id"]),
                        org_code=current_user.org_code,
                        publish_id=case_row.get("publish_id"),
                    )
                    if bs is not None:
                        short_alias = bs["short_alias"]
                switch_det = detect_building_switch_intent(
                    payload.text,
                    current_building_label=short_alias,
                )
                need_clarify_pause = bool(
                    not just_bound_building
                    and switch_det.needs_clarification
                    and payload.clarification_choice is None
                )

                if emergency_from_text and not need_clarify_pause:
                    new_fv, _bumped = record_fact_and_bump_version(
                        conn,
                        case_id=case_id,
                        org_code=current_user.org_code,
                        question_id="q_active_falling_risk",
                        fact_key="repair.active_falling_risk",
                        fact_value={"value": "是"},
                        source="user",
                        verify_status="confirmed",
                        current_fact_version=current_fv,
                        from_status=str(case_row["status"]),
                        actor=current_user.username,
                        building_id=case_row.get("building_id"),
                    )
                    current_fv = new_fv
                    case_row["fact_version"] = new_fv

                if not need_clarify_pause and pending_clar is not None:
                    set_pending_building_clarification(conn, case_id=case_id, clarification=None)

                include_neighbor = bool(
                    payload.clarification_choice == "compare_reference"
                    or (switch_det.detected and switch_det.suggested_mode == "compare_reference")
                )

                facts = list_active_facts(conn, case_id=case_id)
                pending_purpose = any(
                    f.get("question_id") == "q_assessment_purpose"
                    and str(f.get("verify_status") or "") == "pending"
                    for f in facts
                )
                effective_intent = payload.intent
                if just_bound_building and effective_intent == "auto":
                    if str(case_row.get("case_mode") or "") == "history_playback":
                        effective_intent = "history_playback"
                    else:
                        latest_snap = get_latest_turn_snapshot(conn, case_id=case_id)
                        prev_snap_intent = (
                            str((latest_snap or {}).get("response_json", {}).get("intent") or "")
                        )
                        if prev_snap_intent == "history_playback":
                            effective_intent = "history_playback"
                        elif any(k in (payload.text or "") for k in ("历史", "档案", "回放", "台账")):
                            effective_intent = "history_playback"
                        else:
                            effective_intent = "new_case"
                if pending_purpose and not need_clarify_pause and payload.text:
                    txt_clean = payload.text.strip()
                    matched_purpose: str | None = None
                    if any(k in txt_clean for k in ("两者", "两项", "都要")):
                        matched_purpose = "维修资金+安全鉴定"
                    elif any(k in txt_clean for k in ("维修资金", "维修基金", "专项维修", "公维")):
                        matched_purpose = "专项维修资金使用"
                    elif any(k in txt_clean for k in ("安全鉴定", "安全性鉴定", "结构安全", "危房", "抗震")):
                        matched_purpose = "房屋安全鉴定"
                    elif any(k in txt_clean for k in ("日常", "巡检", "一般修缮")):
                        matched_purpose = "日常巡检/一般修缮"
                    elif any(k in txt_clean for k in ("只看历史", "仅查历史", "查历史")):
                        matched_purpose = "仅查历史档案"
                    elif any(k in txt_clean for k in ("跳过", "不知道", "不确定")):
                        matched_purpose = "不知道"
                    if matched_purpose is not None:
                        p_val, p_status = normalize_fact_answer("q_assessment_purpose", matched_purpose)
                        new_fv, _bumped = record_fact_and_bump_version(
                            conn,
                            case_id=case_id,
                            org_code=current_user.org_code,
                            question_id="q_assessment_purpose",
                            fact_key="assessment.purpose_type",
                            fact_value={"value": p_val},
                            source="user",
                            verify_status=p_status,
                            current_fact_version=current_fv,
                            from_status=str(case_row["status"]),
                            actor=current_user.username,
                            building_id=case_row.get("building_id"),
                        )
                        current_fv = new_fv
                        case_row["fact_version"] = new_fv
                        new_tracks, intent_override = resolve_tracks_for_purpose(
                            p_val,
                            fallback=list(case_row.get("tracks") or ["repair_fund"]),
                        )
                        if new_tracks != list(case_row.get("tracks") or []):
                            new_eds = get_active_editions_for_tracks(conn, new_tracks)
                            update_case_tracks_and_editions(
                                conn,
                                case_id=case_id,
                                org_code=current_user.org_code,
                                tracks=new_tracks,
                                selected_editions=new_eds,
                            )
                            case_row["tracks"] = new_tracks
                            case_row["selected_editions"] = new_eds
                        if intent_override and effective_intent == "auto":
                            effective_intent = intent_override
                        facts = list_active_facts(conn, case_id=case_id)

                if (
                    get_settings().internal_unmasked_mode
                    and not need_clarify_pause
                    and payload.text
                    and effective_intent not in {"history_playback", "old_standard", "out_of_scope"}
                ):
                    current_fv, facts = _extract_and_record_user_facts(
                        conn,
                        case_row=case_row,
                        org_code=current_user.org_code,
                        user_text=payload.text,
                        current_fv=current_fv,
                        actor=current_user.username,
                        facts=facts,
                    )

                qa = evaluate_s6_turn(
                    conn,
                    case_row=case_row,
                    org_code=current_user.org_code,
                    facts=facts,
                    user_text=payload.text,
                    requested_intent=effective_intent,
                    emergency_from_text=emergency_from_text,
                    clarification_choice=payload.clarification_choice,
                    pending_clarification_state=pending_clar if isinstance(pending_clar, dict) else None,
                    include_neighbor_refs=include_neighbor,
                )

                if qa.pending_building_clarification is not None and qa.pending_building_clarification.get("status") == "pending":
                    set_pending_building_clarification(
                        conn,
                        case_id=case_id,
                        clarification=qa.pending_building_clarification,
                    )
                    inference_tracks = read_case_inference(conn, case_row=case_row)["tracks"]
                else:
                    if str(case_row["status"]) == "draft":
                        update_case_status(
                            conn,
                            case_id=case_id,
                            from_status="draft",
                            to_status="extracting",
                            actor=current_user.username,
                            detail={"event_type": "case_extracting", "fact_version": current_fv},
                        )
                        case_row["status"] = "extracting"
                    inference_tracks = compute_case_inference(
                        conn,
                        case_row=case_row,
                        org_code=current_user.org_code,
                        facts=facts,
                        evidence_refs=_evidence_ids_from(qa.evidence),
                        user_text=payload.text,
                        intent=qa.intent,
                        emergency_from_text=emergency_from_text,
                    )
                    _apply_preliminary_excel_conclusion(
                        conn,
                        conversation_id=conversation_id,
                        case_row=case_row,
                        qa=qa,
                        facts=facts,
                        inference_tracks=inference_tracks,
                    )

                assistant_msg = insert_message(
                    conn,
                    conversation_id=conversation_id,
                    client_msg_id=f"{payload.client_msg_id}:assistant",
                    role="assistant",
                    intent=qa.intent,
                    content=qa.answer,
                    request_sha256=req_hash,
                )
                evidence_ids = _evidence_ids_from(qa.evidence)
                resp_dict = _serialize_turn_response(
                    turn_id=0,
                    case_id=case_id,
                    conversation_id=conversation_id,
                    message_id=int(assistant_msg["message_id"]),
                    fact_version=current_fv,
                    qa=qa,
                    inference=inference_tracks,
                )
                resp_dict = _validated_turn_payload(resp_dict)
                snap = insert_turn_snapshot(
                    conn,
                    conversation_id=conversation_id,
                    message_id=int(assistant_msg["message_id"]),
                    case_id=case_id,
                    publish_id=case_row["publish_id"],
                    fact_version=current_fv,
                    evidence_ids=evidence_ids,
                    response_json=resp_dict,
                    model_name="s6-hybrid",
                    prompt_version="s6-v1",
                )
                turn_id = int(snap["turn_id"])
                resp_dict["turn_id"] = turn_id
                update_turn_snapshot_response(conn, turn_id=turn_id, response_json=resp_dict)

                if qa.pending_building_clarification and qa.pending_building_clarification.get("status") == "pending":
                    next_status = "asking"
                    ev_type = "building_clarification_required"
                elif qa.questions:
                    next_status = "asking"
                    ev_type = "turn_completed"
                else:
                    next_status = "inferring"
                    ev_type = "turn_completed"

                update_case_status(
                    conn,
                    case_id=case_id,
                    from_status=str(case_row["status"]),
                    to_status=next_status,
                    actor=current_user.username,
                    detail={
                        "event_type": ev_type,
                        "intent": qa.intent,
                        "turn_id": turn_id,
                        "fact_version": current_fv,
                    },
                )
                insert_case_event(
                    conn,
                    case_id=case_id,
                    from_status=next_status,
                    to_status=next_status,
                    actor=current_user.username,
                    detail={
                        "event_type": ev_type,
                        "intent": qa.intent,
                        "turn_id": turn_id,
                        "fact_version": current_fv,
                    },
                )

                if (
                    not (qa.pending_building_clarification and qa.pending_building_clarification.get("status") == "pending")
                    and qa.intent not in {"out_of_scope", "old_standard"}
                ):
                    run_crosscheck_params = {
                        "case_id": case_id,
                        "org_code": current_user.org_code,
                        "expected_fact_version": current_fv,
                        "evidence_items": list(qa.evidence),
                        "actor": current_user.username,
                        "user_text": payload.text,
                        "intent": qa.intent,
                    }

    except IntegrityError as exc:
        with db_connect() as conn:
            existing_msg = get_message_by_client_msg_id(
                conn,
                conversation_id=conversation_id,
                client_msg_id=payload.client_msg_id,
            )
            if existing_msg is not None:
                if str(existing_msg["request_sha256"]) != req_hash:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="client_msg_id 重复但消息内容不一致",
                    ) from exc
                existing_turn = get_turn_snapshot_for_client_msg(
                    conn,
                    conversation_id=conversation_id,
                    client_msg_id=payload.client_msg_id,
                )
                if existing_turn is not None:
                    rj = dict(existing_turn["response_json"])
                    rj["turn_id"] = int(existing_turn["turn_id"])
                    return TurnResponse.model_validate(rj)
        raise

    if run_crosscheck_params is not None:
        crosscheck_items = run_case_crosscheck_outside_lock(**run_crosscheck_params)
        resp_dict["ai_crosscheck"] = crosscheck_items

    return TurnResponse.model_validate(resp_dict)


@router.post("/cases/{case_id}/facts/confirm", response_model=TurnResponse)
def confirm_case_fact(
    case_id: int,
    payload: ConfirmFactRequest,
    current_user: SessionUser = Depends(get_current_user),
) -> TurnResponse:
    """Confirm or correct a Tier-1/Tier-2 fact inside one transaction with optimistic locking."""
    qdef = QUESTION_BY_ID.get(payload.question_id)
    if qdef is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"未知的 question_id：{payload.question_id}",
        )

    try:
        display_val, verify_status = normalize_fact_answer(payload.question_id, payload.value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    run_crosscheck_params: dict[str, Any] | None = None

    with db_begin() as conn:
        case_row = get_case_for_org(
            conn,
            case_id=case_id,
            org_code=current_user.org_code,
            for_update=True,
        )
        if case_row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="未找到该评估事项或当前机构无权访问",
            )
        workflow_version = str(case_row.get("workflow_version") or "s3")

        # A new confirmation owns a newly issued token; it must never inherit
        # an arbitrary source token supplied by the client.
        if payload.evidence_id is not None:
            raise HTTPException(
                status_code=422,
                detail={"error_code": "invalid_fact_evidence", "message": "确认事实的证据编号由服务端生成，请勿提交来源 token。"},
            )

        new_fv = bump_case_fact_version(
            conn,
            case_id=case_id,
            org_code=current_user.org_code,
            expected_fact_version=payload.expected_fact_version,
            new_status="confirming_facts",
        )
        if new_fv is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"事实版本冲突：期望版本 {payload.expected_fact_version}，"
                    f"当前版本 {case_row['fact_version']}，请刷新后重试。"
                ),
            )

        insert_confirmed_fact_for_version(
            conn,
            case_id=case_id,
            question_id=payload.question_id,
            fact_key=qdef["fact_key"],
            fact_value={"value": display_val},
            source="user",
            verify_status=verify_status,
            fact_version=new_fv,
            evidence_id=payload.evidence_id,
            org_code=current_user.org_code,
            building_id=case_row.get("building_id"),
        )

        if payload.conversation_id is not None:
            ctx = get_conversation_with_case_for_org(
                conn,
                conversation_id=payload.conversation_id,
                org_code=current_user.org_code,
            )
            if ctx is None or int(ctx["case_id"]) != case_id:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="未找到属于该事项的对话",
                )
            conv = {"conversation_id": int(ctx["conversation_id"])}
        else:
            conv = get_latest_conversation_for_case(conn, case_id=case_id)
            if conv is None:
                conv = create_conversation(conn, case_id=case_id, created_by=current_user.username)
        conversation_id = int(conv["conversation_id"])

        latest_snap = get_latest_turn_snapshot(conn, case_id=case_id)
        prev_intent = "new_case"
        if latest_snap and isinstance(latest_snap.get("response_json"), dict):
            prev = str(latest_snap["response_json"].get("intent") or "new_case")
            if prev in {"history_playback", "new_case", "recurrence_check", "emergency_report"}:
                prev_intent = prev
        if payload.question_id == "q_active_falling_risk" and display_val == "否" and prev_intent == "emergency_report":
            prev_intent = "recurrence_check"

        facts = list_active_facts(conn, case_id=case_id)
        case_row_updated = dict(case_row)
        case_row_updated["fact_version"] = new_fv

        if payload.question_id == "q_assessment_purpose" and workflow_version != "s3":
            new_tracks, intent_override = resolve_tracks_for_purpose(
                display_val,
                fallback=list(case_row.get("tracks") or ["repair_fund"]),
            )
            if new_tracks != list(case_row.get("tracks") or []):
                new_eds = get_active_editions_for_tracks(conn, new_tracks)
                update_case_tracks_and_editions(
                    conn,
                    case_id=case_id,
                    org_code=current_user.org_code,
                    tracks=new_tracks,
                    selected_editions=new_eds,
                )
                case_row_updated["tracks"] = new_tracks
                case_row_updated["selected_editions"] = new_eds
            if intent_override:
                prev_intent = intent_override

        if workflow_version == "s3":
            qa = evaluate_s3_turn(
                conn,
                case_row=case_row_updated,
                org_code=current_user.org_code,
                facts=facts,
                user_text=f"事实确认/更新：{qdef['label']} = {display_val}",
                requested_intent=prev_intent,
                emergency_from_text=False,
            )
            inference_tracks: list[dict[str, Any]] = []
            next_status = "confirming_facts"
        else:
            qa = evaluate_s6_turn(
                conn,
                case_row=case_row_updated,
                org_code=current_user.org_code,
                facts=facts,
                user_text=f"事实确认/更新：{qdef['label']} = {display_val}",
                requested_intent=prev_intent,
                emergency_from_text=False,
            )
            inference_tracks = compute_case_inference(
                conn,
                case_row=case_row_updated,
                org_code=current_user.org_code,
                facts=facts,
                evidence_refs=_evidence_ids_from(qa.evidence),
                intent=prev_intent,
            )
            _apply_preliminary_excel_conclusion(
                conn,
                conversation_id=conversation_id,
                case_row=case_row_updated,
                qa=qa,
                facts=facts,
                inference_tracks=inference_tracks,
            )
            next_status = "asking" if qa.questions else "inferring"

        sys_client_id = f"fact:{new_fv}:{payload.question_id}:{uuid4().hex[:8]}"
        req_hash = _payload_sha256(
            {
                "question_id": payload.question_id,
                "value": display_val,
                "fact_version": new_fv,
            }
        )
        sys_msg = insert_message(
            conn,
            conversation_id=conversation_id,
            client_msg_id=sys_client_id,
            role="system",
            intent="fact_confirm",
            content=qa.answer,
            request_sha256=req_hash,
        )
        evidence_ids = _evidence_ids_from(qa.evidence)
        resp_dict = _serialize_turn_response(
            turn_id=0,
            case_id=case_id,
            conversation_id=conversation_id,
            message_id=int(sys_msg["message_id"]),
            fact_version=new_fv,
            qa=qa,
            inference=inference_tracks,
        )
        resp_dict = _validated_turn_payload(resp_dict)
        snap = insert_turn_snapshot(
            conn,
            conversation_id=conversation_id,
            message_id=int(sys_msg["message_id"]),
            case_id=case_id,
            publish_id=case_row["publish_id"],
            fact_version=new_fv,
            evidence_ids=evidence_ids,
            response_json=resp_dict,
            model_name="s3-deterministic" if workflow_version == "s3" else "s6-hybrid",
            prompt_version="s3-v1" if workflow_version == "s3" else "s6-v1",
        )
        turn_id = int(snap["turn_id"])
        resp_dict["turn_id"] = turn_id
        update_turn_snapshot_response(conn, turn_id=turn_id, response_json=resp_dict)

        update_case_status(
            conn,
            case_id=case_id,
            from_status=str(case_row["status"]),
            to_status=next_status,
            actor=current_user.username,
            detail={
                "event_type": "fact_confirmed",
                "action": "fact_confirm",
                "question_id": payload.question_id,
                "value": display_val,
                "fact_version": new_fv,
            },
        )
        if workflow_version != "s3":
            insert_case_event(
                conn,
                case_id=case_id,
                from_status=next_status,
                to_status=next_status,
                actor=current_user.username,
                detail={
                    "event_type": "fact_confirmed",
                    "action": "fact_confirm",
                    "question_id": payload.question_id,
                    "value": display_val,
                    "fact_version": new_fv,
                },
            )
            run_crosscheck_params = {
                "case_id": case_id,
                "org_code": current_user.org_code,
                "expected_fact_version": new_fv,
                "evidence_items": list(qa.evidence),
                "actor": current_user.username,
                "intent": qa.intent,
            }

    if run_crosscheck_params is not None:
        resp_dict["ai_crosscheck"] = run_case_crosscheck_outside_lock(**run_crosscheck_params)

    return TurnResponse.model_validate(resp_dict)


@router.get("/cases/{case_id}/inference", response_model=CaseInferenceResponse)
def get_case_inference(
    case_id: int,
    current_user: SessionUser = Depends(get_current_user),
) -> CaseInferenceResponse:
    """Read-only per-track inference/diagnostic & separated AI crosscheck for current fact_version."""
    with db_connect() as conn:
        case_row = get_case_for_org(conn, case_id=case_id, org_code=current_user.org_code)
        if case_row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="未找到该评估事项或当前机构无权访问",
            )
        result = read_case_inference(conn, case_row=case_row)
    return CaseInferenceResponse.model_validate(result)


@router.get("/cases/{case_id}/events")
async def stream_case_sse(
    case_id: int,
    last_event_id_header: str | None = Header(default=None, alias="Last-Event-ID"),
    last_event_id_query: str | None = Query(default=None, alias="last_event_id"),
    max_events: int | None = Query(default=None, ge=1, le=500),
    current_user: SessionUser = Depends(get_current_user),
) -> StreamingResponse:
    """Stream committed case_event SSE updates with short-lived DB queries and heartbeats."""

    def _check_access(conn: Any) -> bool:
        return get_case_for_org(conn, case_id=case_id, org_code=current_user.org_code) is not None

    exists = await run_db_read(_check_access)
    if not exists:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="未找到该评估事项或当前机构无权访问",
        )

    last_id_raw = last_event_id_header if last_event_id_header is not None else last_event_id_query
    return StreamingResponse(
        stream_case_events(
            case_id=case_id,
            current_user=current_user,
            last_event_id_raw=last_id_raw,
            max_events=max_events,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )

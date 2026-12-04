"""Deterministic Wave-02 S3 and Wave-04 S6 Q&A engine delegating pure rules to ``core/``."""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any

from psycopg.errors import InFailedSqlTransaction, QueryCanceled
from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError

from app.config import get_settings
from app.repo.building_repo import (
    assert_publish_snapshot_exists,
    get_building_summary,
    get_building_timeline,
)
from app.repo.case_repo import list_authorized_neighbor_chunks
from app.services.standards_search_service import (
    InvalidSearchInput,
    has_ready_standards_index,
    search_standards_hybrid,
)
from app.repo.evidence_repo import (
    ensure_case_fact_evidence_token,
    ensure_clause_evidence_token,
    ensure_neighbor_chunk_evidence_token,
    extract_272_cited_clauses,
    get_verified_clauses_for_edition,
    resolve_evidence_detail,
)
from core.ontology import (
    DISCLAIMER_TEXT,
    EMERGENCY_WARNING_TEXT,
    detect_active_emergency,
)
from core.questions import (
    ALLOWED_INTENT_OPTIONS,
    QUESTION_BY_ID,
    SLOT_BY_KEY,
    TIER1_QUESTIONS_DEF,
    UNKNOWN_ANSWER_OPTIONS,
    Tier2Candidate,
    detect_building_switch_intent,
    is_old_standard_request,
    normalize_fact_answer,
    pending_s3_questions,
    plan_questions,
    resolve_intent,
)
from core.report import (
    render_clause_line,
    render_current_fact_line,
    render_neighbor_reference_line,
    render_self_history_line,
    resolve_abolished_edition_notices,
)
from core.rules import evaluate_case_rules

logger = logging.getLogger(__name__)

# Free-form Q&A messages are much longer than a standards search query, so the
# 300-char search limit must not be applied to user_text. Only NUL/C0 controls
# are rejected outright; the cap here is a separate, deliberately generous one.
_S3_QA_DEFAULT_MAX_INPUT_CHARS = 4000
# Chat input may contain tabs/newlines; only NUL and non-whitespace C0 controls
# are rejected. (The 300-char search limit never applies to free-form chat.)
_USER_TEXT_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _s3_qa_max_input_chars() -> int:
    try:
        return max(1, int(os.environ.get("S3_QA_MAX_INPUT_CHARS", str(_S3_QA_DEFAULT_MAX_INPUT_CHARS))))
    except ValueError:
        return _S3_QA_DEFAULT_MAX_INPUT_CHARS


def _validate_user_text(value: str | None) -> str:
    """Reject NUL/C0 controls and absurdly long chat input.

    Security/search-limit validation for the extracted search query still runs
    in ``standards_search_service._validate_search_text`` (300 chars); this
    guard only protects the Q&A entry point from control characters and abuse.
    """
    cleaned = (value or "").strip()
    if _USER_TEXT_CONTROL_RE.search(cleaned):
        raise InvalidSearchInput("user_text 包含非法控制字符")
    limit = _s3_qa_max_input_chars()
    if len(cleaned) > limit:
        raise InvalidSearchInput(f"user_text 长度不能超过 {limit} 个字符")
    return cleaned


class _EvidenceList(list):
    """Evidence list carrying whether the optional reference lookup timed out."""

    reference_timed_out: bool = False


def _format_facts_out(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for f in facts:
        if str(f.get("verify_status") or "") == "pending":
            continue
        qid = f.get("question_id")
        fkey = str(f["fact_key"])
        qdef = QUESTION_BY_ID.get(str(qid)) if qid else None
        slot = SLOT_BY_KEY.get(fkey)
        label = (
            qdef["label"]
            if qdef
            else (slot.label if slot is not None else fkey)
        )
        fval = f.get("fact_value")
        val = fval.get("value") if isinstance(fval, dict) else fval
        created = f.get("created_at")
        out.append(
            {
                "fact_id": int(f["fact_id"]),
                "question_id": qid,
                "fact_key": fkey,
                "label": label,
                "value": val,
                "source": str(f["source"]),
                "verify_status": str(f["verify_status"]),
                "fact_version": int(f["fact_version"]),
                "evidence_id": f.get("evidence_id"),
                "created_at": created.isoformat() if hasattr(created, "isoformat") else str(created),
                "options": [o.to_dict() for o in slot.options] if slot is not None else [],
                "unknown_options": [o.to_dict() for o in UNKNOWN_ANSWER_OPTIONS],
            }
        )
    return out


def _pending_questions(
    facts: list[dict[str, Any]],
    *,
    emergency_active: bool,
    intent: str,
) -> list[dict[str, Any]]:
    return pending_s3_questions(
        facts,
        emergency_active=emergency_active,
        intent=intent,
    )


def _build_clause_evidence_items(
    conn: Connection,
    *,
    org_code: str,
    building_id: int | None,
    case_id: int,
    cited_clause_nos: list[str],
    default_label: str,
    cited_label: str = "当年引用",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Query verified 272 clauses from DB, issue evidence tokens, and return (evidence_items, report_clauses)."""
    target_nos = ["1.2", "2.1", "2.2", "2.3", "4.5.1", "4.5.3"]
    verified = get_verified_clauses_for_edition(
        conn,
        edition_id="京建发〔2010〕272号",
        clause_nos=list(dict.fromkeys(target_nos + cited_clause_nos)),
    )
    by_no = {c["clause_no"]: c for c in verified}
    ordered_nos = [n for n in cited_clause_nos if n in by_no] + [
        n for n in target_nos if n not in cited_clause_nos and n in by_no
    ]

    ev_items: list[dict[str, Any]] = []
    report_clauses: list[dict[str, Any]] = []

    for cno in ordered_nos:
        c = by_no[cno]
        label = cited_label if cno in cited_clause_nos else default_label
        ev_id = ensure_clause_evidence_token(
            conn,
            org_code=org_code,
            building_id=building_id,
            case_id=case_id,
            edition_id="京建发〔2010〕272号",
            clause_no=cno,
            citation_label=label,
        )
        pdf_ok = bool(c["pdf_available"])
        page_from = c["page_from"] if pdf_ok else None
        page_to = c["page_to"] if pdf_ok else None
        pdf_url = f"/api/v1/evidence/{ev_id}/pdf#page={page_from}" if (pdf_ok and page_from) else None
        summary = (c.get("text") or "").replace("\n", " ")[:140]
        ev_items.append(
            {
                "evidence_id": ev_id,
                "kind": "clause",
                "title": f"京建发〔2010〕272号 第 {cno} 条",
                "citation_label": label,
                "summary": summary,
                "edition_code": "京建发〔2010〕272号",
                "clause_no": cno,
                "text_part": c["text_part"],
                "page_from": page_from,
                "page_to": page_to,
                "available": pdf_ok,
                "pdf_available": pdf_ok,
                "pdf_url": pdf_url,
            }
        )
        page_txt = f"第 {page_from} 页" if (pdf_ok and page_from) else "原件PDF不可用或指纹未核验"
        report_clauses.append(
            {
                "evidence_id": ev_id,
                "edition_code": "京建发〔2010〕272号",
                "clause_no": cno,
                "text_part": c["text_part"],
                "page_no": page_from,
                "heading": c["heading"],
                "summary": summary,
                "citation_note": f"{label}（{c['text_part']}，{page_txt}）",
            }
        )
    return ev_items, report_clauses


_STANDARD_QUERY_HINTS = (
    "标准", "规范", "条文", "限值", "要求", "鉴定", "评定", "裂缝",
    "荷载", "等级", "类别", "检测", "加固", "抗震",
)


def _single_case_track(value: Any) -> str | None:
    if isinstance(value, str):
        value = [part.strip() for part in value.strip("{}").split(",") if part.strip()]
    if isinstance(value, (list, tuple, set)) and len(value) == 1:
        return str(next(iter(value))).strip() or None
    return None


def _build_standard_reference_evidence(
    conn: Connection,
    *,
    org_code: str,
    query: str | None,
    track: str | None,
    edition_ids: list[str] | None,
    top_k: int = 5,
    exclude_clause_keys: set[tuple[str, str]] | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Optional QA-auxiliary references from the M2.3 hybrid standards index.

    Returns ``(items, timed_out)``. Items are always ``citable=False`` /
    ``reference_only=True`` and never enter the formal ``report_clauses`` or
    exportable claims. A missing ready index yields no references. A statement
    timeout only drops the optional references (savepoint rollback) and sets
    ``timed_out=True``; embedding failures still propagate (fail-fast).
    """
    query_clean = (query or "").strip()
    if len(query_clean) < 6 or not any(hint in query_clean for hint in _STANDARD_QUERY_HINTS):
        return [], False
    # The optional lookup is a search query, not the chat message: collapse
    # whitespace (a multi-line question would otherwise fail the C0 guard) and
    # cap it to the search limit. The generous chat cap stays at the entry.
    search_query = " ".join(query_clean.split())[: get_settings().standards_query_max_chars].strip()
    if not search_query:
        return [], False
    if not has_ready_standards_index(conn):
        return [], False
    # A statement timeout aborts the enclosing transaction unless the optional
    # lookup is isolated in a savepoint.
    savepoint = conn.begin_nested()
    try:
        result = search_standards_hybrid(
            conn,
            org_code=org_code,
            q=search_query,
            track=track,
            edition_ids=edition_ids,
            top_k=top_k,
            citable_only=False,
        )
    except (QueryCanceled, InFailedSqlTransaction):
        savepoint.rollback()
        logger.warning(
            "optional standards reference lookup timed out; continuing without references"
        )
        return [], True
    except DBAPIError as exc:
        # SQLAlchemy wraps driver errors (e.g. sqlalchemy.exc.OperationalError
        # with ``orig=QueryCanceled``); unwrap before deciding.
        savepoint.rollback()
        origin = getattr(exc, "orig", None)
        if isinstance(origin, (QueryCanceled, InFailedSqlTransaction)):
            logger.warning(
                "optional standards reference lookup timed out; continuing without references"
            )
            return [], True
        raise
    except Exception:
        savepoint.rollback()
        raise
    savepoint.commit()

    exclude = exclude_clause_keys or set()
    items: list[dict[str, Any]] = []
    for item in result.get("items") or []:
        key = (
            str(item.get("edition_id") or ""),
            str(item.get("clause_no") or ""),
        )
        if key[1] and key in exclude:
            # Already present as a formal clause result; do not duplicate it as
            # an unverified reference.
            continue
        items.append(
            {
                "evidence_id": None,
                "kind": "standard_reference",
                "title": item.get("heading") or item.get("edition_id") or "标准参考",
                "citation_label": "待核验参考（不可作依据）",
                "summary": (item.get("text") or "").replace("\n", " ")[:140],
                "edition_code": item.get("edition_id"),
                "edition_status": item.get("edition_status"),
                "view": item.get("view"),
                "clause_no": item.get("clause_no") or "",
                "table_no": item.get("table_no"),
                "parent_clause_no": item.get("parent_clause_no"),
                "citable": False,
                "reference_only": True,
                "page_from": item.get("page_from"),
                "page_to": item.get("page_to"),
                "locator": item.get("locator"),
                "score": item.get("score"),
                "collapsed_count": int(item.get("collapsed_count") or 0),
                "folded_pages": list(item.get("folded_pages") or []),
                "folded_page_from": item.get("folded_page_from"),
                "folded_page_to": item.get("folded_page_to"),
                "available": False,
                "pdf_available": False,
                "pdf_url": None,
            }
        )
    return items, False


def _extract_history_from_timeline(
    timeline: dict[str, Any] | None,
    short_alias: str,
    building_alias: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    """Build sanitized history items, structured chronological events, & cell evidence from DB timeline."""
    if timeline is None:
        return [], [], [], []

    all_events = list(timeline.get("known_date_events") or []) + list(
        timeline.get("unknown_date_events") or []
    )
    history_items: list[dict[str, Any]] = []
    history_events: list[dict[str, Any]] = []
    cell_ev_items: list[dict[str, Any]] = []
    cited_clause_nos: list[str] = []
    seen_ev: set[str] = set()

    for ev in all_events:
        det_date = ev.get("detection_date") or "日期未知（未伪造日期）"
        row_no = ev.get("row_no")
        sheet = ev.get("sheet")
        cells_by_col = {c["col_letter"]: c for c in ev.get("cell_citations") or []}

        def _add_cell_ev(c: dict[str, Any], label: str) -> None:
            eid = c["evidence_id"]
            if eid in seen_ev:
                return
            seen_ev.add(eid)
            cell_ev_items.append(
                {
                    "evidence_id": eid,
                    "kind": "excel_cell",
                    "title": f"{c['cell']}（{c.get('header') or c['col_letter']}）",
                    "citation_label": label,
                    "summary": str(c.get("value") or ""),
                    "cell": c["cell"],
                    "row_no": row_no,
                    "sheet": sheet,
                    "available": True,
                }
            )

        # Context item
        ctx_parts = []
        ctx_refs = []
        for col in ("P", "I", "R", "O", "AK", "BE"):
            if col in cells_by_col:
                c = cells_by_col[col]
                ctx_parts.append(f"{c.get('header')}:{c.get('value')}")
                ctx_refs.append(c["cell"])
                _add_cell_ev(c, "仅历史记录")
        if ctx_parts:
            history_items.append(
                {
                    "date": det_date,
                    "cell_ref": "/".join(ctx_refs),
                    "field_label": "对象与基础台账上下文（仅历史记录）",
                    "content": f"{short_alias}（" + "，".join(ctx_parts) + "）",
                    "note": "仅历史台账背景字段，不代表当前现场状态。",
                    "evidence_id": cells_by_col[ctx_refs[0][0]]["evidence_id"]
                    if ctx_refs and ctx_refs[0][0] in cells_by_col
                    else None,
                }
            )

        # Specific required S0 cells in order
        cell_specs = [
            ("K", "检测日期（仅历史记录）", "该日期仅代表该次历史检测/记录日期，不代表新近损坏发生日期。"),
            ("AD", "现场检查检测情况及主要损坏（仅历史记录）", "该观察仅反映该次记录时现场情况，不证明当前现场状况，亦不单独触发当前紧急险情。"),
            ("W", "房屋历史状况（仅历史记录）", "仅反映历史维修背景，不等于历史建议工程已完工验收。"),
            ("AO", "质量保修期限（仅历史记录）", "历史台账记录的保修期限，不直接等同本次申请资格。"),
            ("H", "当时引用依据名称（仅历史记录）", "保存原格写法；当年引用不等于本次已核验适用。"),
            ("AH", "当时验算评级结果（仅历史记录）", "仅反映历史审核时引用条款与理由，不代表本次现场仍适用。"),
            ("AF", "当时鉴定结论名称（仅历史记录）", "仅属于该次历史记录结论，不是本次申请维修资金的资格结论，也不是完工证明。"),
            ("C", "当时处理建议结论（仅历史记录）", "仅属于该次历史记录建议，不是本次资格或已完工证明。"),
        ]
        for col, lbl, note in cell_specs:
            if col not in cells_by_col:
                continue
            c = cells_by_col[col]
            _add_cell_ev(c, "仅历史记录")
            val_str = str(c.get("value") or "").strip()
            if col == "AO" and val_str.isdigit():
                val_str = f"{val_str} 年"
            history_items.append(
                {
                    "date": det_date,
                    "cell_ref": c["cell"],
                    "field_label": lbl,
                    "content": val_str,
                    "note": note,
                    "evidence_id": c["evidence_id"],
                }
            )
        h_val = str(cells_by_col.get("H", {}).get("value") or "")
        ah_val = str(cells_by_col.get("AH", {}).get("value") or "")
        for cno in extract_272_cited_clauses(
            h_val,
            ah_val,
            editions=list(ev.get("editions") or []),
        ):
            if cno not in cited_clause_nos:
                cited_clause_nos.append(cno)

        # Fallback if a non-repair_fund event has suggestion/damage_desc without the above columns
        if not any(col in cells_by_col for col in ("K", "AD", "AF", "C")):
            history_items.append(
                {
                    "date": det_date,
                    "cell_ref": f"第{row_no}行",
                    "field_label": f"历史轨道记录（{ev.get('track')}，仅历史记录）",
                    "content": (
                        f"结论：{ev.get('grade_raw') or '未记录'}；"
                        f"依据：{', '.join(ev.get('editions_raw') or []) or '未记录'}；"
                        f"情况：{ev.get('damage_desc') or ev.get('suggestion') or '未记录'}"
                    ),
                    "note": "仅历史记录，不作为本次新事项结论。",
                    "evidence_id": cell_ev_items[0]["evidence_id"] if cell_ev_items else None,
                }
            )

        basis_list = list(ev.get("editions_raw") or ev.get("editions") or [])
        if not basis_list and cells_by_col.get("H", {}).get("value"):
            basis_list = [str(cells_by_col["H"]["value"]).strip()]
        basis_text = "、".join(str(b).strip() for b in basis_list if str(b).strip())
        project_type_val = str(
            ev.get("project_type") or cells_by_col.get("AK", {}).get("value") or ""
        ).strip()
        appraisal_name_val = str(
            ev.get("appraisal_name") or cells_by_col.get("M", {}).get("value") or ""
        ).strip()
        appraisal_type_val = str(
            ev.get("appraisal_type") or cells_by_col.get("L", {}).get("value") or ""
        ).strip()
        damage_val = str(
            ev.get("damage_desc") or cells_by_col.get("AD", {}).get("value") or ""
        ).strip()
        conclusion_name_val = str(
            cells_by_col.get("AF", {}).get("value")
            or cells_by_col.get("BH", {}).get("value")
            or cells_by_col.get("BR", {}).get("value")
            or ev.get("grade_raw")
            or ""
        ).strip()
        conclusion_raw_val = str(
            ev.get("conclusion_raw") or ev.get("grade_raw") or conclusion_name_val or ""
        ).strip()
        history_events.append(
            {
                "event_key": ev.get("event_key") or f"ev_{sheet}_{row_no}",
                "detection_date": ev.get("detection_date"),
                "date_label": ev.get("detection_date") or "日期未知",
                "date_unknown": bool(ev.get("date_unknown") or ev.get("detection_date") is None),
                "track": ev.get("track"),
                "damage_desc": damage_val,
                "project_type": project_type_val,
                "appraisal_name": appraisal_name_val,
                "appraisal_type": appraisal_type_val,
                "basis_list": basis_list,
                "basis_text": basis_text,
                "conclusion_raw": conclusion_raw_val,
                "conclusion_name": conclusion_name_val,
                "grade_raw": str(ev.get("grade_raw") or "").strip(),
                "grade_code": str(ev.get("grade_code") or "").strip(),
                "check_rating_result": str(cells_by_col.get("AH", {}).get("value") or "").strip(),
                "suggestion": str(ev.get("suggestion") or cells_by_col.get("C", {}).get("value") or "").strip(),
                "history_status": str(cells_by_col.get("W", {}).get("value") or "").strip(),
                "warranty_period": str(cells_by_col.get("AO", {}).get("value") or "").strip(),
                "sheet": sheet,
                "row_no": row_no,
                "cell_citations": [
                    {
                        "cell": c["cell"],
                        "col_letter": c["col_letter"],
                        "header": c.get("header"),
                        "value": c.get("value"),
                        "evidence_id": c["evidence_id"],
                    }
                    for c in (ev.get("cell_citations") or [])
                ],
            }
        )

    return history_items, cell_ev_items, cited_clause_nos, history_events


@dataclass
class QATurnOutput:
    """Computed deterministic S3/S6 Q&A output ready for persistence & response."""

    status: str
    intent: str
    emergency_active: bool
    warning: str | None
    answer: str
    sections_preview: dict[str, Any]
    questions: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    facts: list[dict[str, Any]]
    allowed_intents: list[dict[str, Any]]
    report_sections: dict[str, Any]
    facts_summary: list[dict[str, Any]]
    claims: list[dict[str, Any]]
    building_alias: str
    workflow_version: str = "s3"
    pending_building_clarification: dict[str, Any] | None = None
    question_plan_meta: dict[str, Any] | None = None
    neighbor_references: list[dict[str, Any]] = field(default_factory=list)


def evaluate_s3_turn(
    conn: Connection,
    *,
    case_row: dict[str, Any],
    org_code: str,
    facts: list[dict[str, Any]],
    user_text: str | None,
    requested_intent: str,
    emergency_from_text: bool = False,
) -> QATurnOutput:
    """Evaluate a deterministic S3 Q&A turn from DB state and facts."""
    _validate_user_text(user_text)
    case_id = int(case_row["case_id"])
    pinned_publish_id = assert_publish_snapshot_exists(conn, case_row.get("publish_id"))
    building_id = case_row.get("building_id")
    if building_id is not None:
        building_id = int(building_id)
        b_summary = get_building_summary(
            conn,
            building_id=building_id,
            org_code=org_code,
            publish_id=pinned_publish_id,
            strict_snapshot=True,
        )
        assert b_summary is not None
        building_alias = b_summary["building_alias"]
        short_alias = b_summary["short_alias"]
        timeline = get_building_timeline(
            conn,
            building_id=building_id,
            org_code=org_code,
            case_id=case_id,
            publish_id=pinned_publish_id,
            strict_snapshot=True,
        )
    else:
        building_alias = "未绑定台账楼幢（新建房屋试点）"
        short_alias = "新建评估房屋"
        timeline = None

    # Check active facts
    fact_by_qid = {str(f["question_id"]): f for f in facts if f.get("question_id")}

    def _fact_val(qid: str) -> str | None:
        f = fact_by_qid.get(qid)
        if not f:
            return None
        fv = f.get("fact_value")
        return str(fv.get("value")) if isinstance(fv, dict) and fv.get("value") is not None else None

    emergency_fact = _fact_val("q_active_falling_risk")
    emergency_active = bool(emergency_from_text or (emergency_fact == "是"))

    resolved_intent = requested_intent
    if resolved_intent == "auto" and user_text is not None:
        if is_old_standard_request(user_text, "auto"):
            resolved_intent = "old_standard"
        else:
            resolved_intent = resolve_intent(user_text, "auto")
    elif user_text is not None and is_old_standard_request(user_text, resolved_intent):
        resolved_intent = "old_standard"

    history_items, cell_evs, cited_clause_nos, history_events = _extract_history_from_timeline(
        timeline,
        short_alias,
        building_alias,
    )

    if resolved_intent == "history_playback":
        ev_clauses, report_clauses = _build_clause_evidence_items(
            conn,
            org_code=org_code,
            building_id=building_id,
            case_id=case_id,
            cited_clause_nos=cited_clause_nos,
            default_label="核查对照条文（未确认当年引用或本案适用）",
            cited_label="当年引用",
        )
    else:
        ev_clauses, report_clauses = _build_clause_evidence_items(
            conn,
            org_code=org_code,
            building_id=building_id,
            case_id=case_id,
            cited_clause_nos=[],
            default_label="核查对照条文（未确认当年引用或本案适用）",
        )

    all_evidence = _EvidenceList(cell_evs + ev_clauses)
    formal_clause_keys = {
        (
            str(ev.get("edition_code") or ev.get("edition_id") or ""),
            str(ev.get("clause_no") or ""),
        )
        for ev in all_evidence
        if ev.get("kind") == "clause" and ev.get("clause_no")
    }
    reference_items, reference_timeout = _build_standard_reference_evidence(
        conn,
        org_code=org_code,
        query=user_text,
        track=_single_case_track(case_row.get("tracks")),
        edition_ids=None,
        exclude_clause_keys=formal_clause_keys,
    )
    all_evidence += reference_items
    all_evidence.reference_timed_out = reference_timeout
    warning = EMERGENCY_WARNING_TEXT if emergency_active else None

    # Handle old/abolished standard request
    if resolved_intent == "old_standard":
        answer_text = (
            (f"{EMERGENCY_WARNING_TEXT}\n\n" if emergency_active else "")
            + "S3 在线评估仅采用当前最新现行标准，按历史旧版评估延后至 S4/S6（或需人工复核）。\n"
            + "当前住宅专项维修资金轨道（repair_fund）现行适用标准为《北京市住宅专项维修资金使用审核标准》（京建发〔2010〕272号）。"
        )
        pending_qs = _pending_questions(facts, emergency_active=emergency_active, intent="old_standard")
        return _build_turn_output(
            status="out_of_scope_old_standard",
            intent="old_standard",
            emergency_active=emergency_active,
            warning=warning,
            answer=answer_text,
            building_alias=building_alias,
            short_alias=short_alias,
            history_items=history_items,
            history_events=history_events,
            report_clauses=report_clauses,
            all_evidence=all_evidence,
            facts=facts,
            pending_qs=pending_qs,
            self_report_lines=[user_text] if user_text else [],
            risk_conclusions=[
                "S3 在线评估仅采用当前最新现行标准，按历史旧版评估延后至 S4/S6（或需人工复核）。"
            ],
            missing_materials=[],
            boundary_notes=["仅历史记录与现行 272 号对照条文定位可用，不支持旧版标准在线评定。"],
            recommendations=["请改用现行标准（京建发〔2010〕272号）核查，或待 S4/S6 启用历史旧版覆写后由人工复核。"],
        )

    # Handle out-of-scope input
    if resolved_intent == "out_of_scope":
        answer_text = (
            (f"{EMERGENCY_WARNING_TEXT}\n\n" if emergency_active else "")
            + "不支持此项研判。当前 S3 单楼试点仅支持住宅专项维修资金（repair_fund）"
            + "的历史记录回放、新脱落/修后复发缺证核查及紧急避险提示，不做非本轨道推断。\n"
            + "请从下方受控意图中选择操作。"
        )
        return _build_turn_output(
            status="out_of_scope",
            intent="out_of_scope",
            emergency_active=emergency_active,
            warning=warning,
            answer=answer_text,
            building_alias=building_alias,
            short_alias=short_alias,
            history_items=history_items,
            history_events=history_events,
            report_clauses=report_clauses,
            all_evidence=all_evidence,
            facts=facts,
            pending_qs=[],
            self_report_lines=[user_text] if user_text else [],
            risk_conclusions=["用户输入超出 S3 受控研判范围（不支持此项研判）。"],
            missing_materials=[],
            boundary_notes=["系统仅支持受控意图内的维修资金档案回放与缺证核查。"],
            recommendations=["请选择“历史回放”或“新事项/修后复发核查”继续。"],
        )

    # S0-A: History playback
    if resolved_intent == "history_playback":
        lines: list[str] = []
        if emergency_active:
            lines.append(EMERGENCY_WARNING_TEXT)
            lines.append("")
        lines.append(f"【档案记载（仅历史记录）】{building_alias}")
        if not history_items:
            lines.append("- 当前楼幢暂无已发布的维修资金历史检测记录。")
        else:
            for item in history_items:
                lines.append(
                    f"- [{item['date']}｜{item['cell_ref']}] {item['field_label']}：{item['content']}（{item['note']}）"
                )
        lines.append("")
        lines.append("【风险与边界说明】")
        lines.append("- 上述“符合维修条件”（AF）及处理建议（C）均仅历史记录，不是本次申请维修资金的资格结论，也不是维修已完工验收证明。")
        lines.append("- 历史台账中“多次局部维修”（W）及临时修补记录不等于历史建议工程已完工验收。")
        lines.append("- 仅原格明确记载的条款标为当年引用，其他条文仅供核查对照。")
        lines.append("")
        lines.append("【当年引用及核查对照条文定位（京建发〔2010〕272号）】")
        for rc in report_clauses:
            lines.append(
                f"- {rc['edition_code']} 第 {rc['clause_no']} 条（{rc['citation_note']}）：{rc['summary']}"
            )

        risk_conclusions = [
            "上述历史结论（含 AF 符合维修条件与 C 处理建议）仅历史记录，不是本次申请维修资金的资格结论，也不是维修已完工证明。",
            "历史台账中的局部维修/临时修补背景不等于历史建议工程已完工验收。",
        ]
        if cited_clause_nos:
            cited_str = "、".join(f"第 {n} 条" for n in cited_clause_nos)
            cited_note = f"历史档案明确提取并标注“当年引用”的《北京市住宅专项维修资金使用审核标准》（京建发〔2010〕272号）条款为：{cited_str}，仅代表当年审核引用，不代表本案现场仍满足适用前提。"
        else:
            cited_note = "历史档案未提取到明确的《北京市住宅专项维修资金使用审核标准》（京建发〔2010〕272号）具体条号，所列条款仅作核查对照，未确认当年引用或本案适用。"
        boundary_notes = [
            cited_note,
            "历史记录中的安全隐患观察（如 AD 格）仅反映当年记录时状态，不单独证明今日现场存在即时掉块险情。",
        ]
        recommendations = [
            "如需评估当前现场情况，请发起新事项/修后复发核查，并补充现场踏勘及上次修复完工/验收文件。",
            "本输出为辅助分析，未经专业鉴定，需现场复核（当前状态：unreviewed）。",
        ]
        return _build_turn_output(
            status="answered",
            intent="history_playback",
            emergency_active=emergency_active,
            warning=warning,
            answer="\n".join(lines),
            building_alias=building_alias,
            short_alias=short_alias,
            history_items=history_items,
            history_events=history_events,
            report_clauses=report_clauses,
            all_evidence=all_evidence,
            facts=facts,
            pending_qs=[],
            self_report_lines=[user_text] if user_text else ["查询历史检测与审核记录（历史回放）"],
            risk_conclusions=risk_conclusions,
            missing_materials=[],
            boundary_notes=boundary_notes,
            recommendations=recommendations,
        )

    # S0-B / new_case / recurrence_check / emergency_report
    comp_val = _fact_val("q_completion_or_review_record")
    same_part_val = _fact_val("q_same_part_confirmed")
    warranty_val = _fact_val("q_within_warranty")
    common_val = _fact_val("q_is_common_part")
    improper_val = _fact_val("q_improper_use")

    self_report_lines: list[str] = []
    if user_text:
        self_report_lines.append(f"本次自述原文：{user_text}")
    for f_out in _format_facts_out(facts):
        self_report_lines.append(f"{f_out['label']}：{f_out['value']}（状态：{f_out['verify_status']}）")

    risk_conclusions: list[str] = []
    missing_materials: list[str] = []
    boundary_notes: list[str] = []

    if emergency_active:
        risk_conclusions.append(EMERGENCY_WARNING_TEXT)

    # Reverse exclusion checks (Tier 1)
    exclusion_hits: list[str] = []
    if warranty_val == "是":
        exclusion_hits.append("涉事部位仍在质量保修期内（京建发〔2010〕272号第 2.1/2.2 条）")
    if common_val == "否":
        exclusion_hits.append("涉事部位属于户内专有部分而非共用部位（第 2.2 条）")
    if improper_val == "是":
        exclusion_hits.append("损坏系使用不当或人为破坏造成（第 1.2 条）")

    if exclusion_hits:
        risk_conclusions.append(
            "【反向排除阻断】已命中不适用/排除前提：" + "；".join(exclusion_hits) + "，严禁给出符合维修资金使用条件的正向倾向。"
        )

    # Completion / review / same-part checks
    has_unverified_self_claim = comp_val == "有（用户自述，系统未核验原件）"
    missing_completion = comp_val in (None, "无", "不知道") or has_unverified_self_claim
    missing_same_part = same_part_val in (None, "不知道")

    if missing_completion or missing_same_part:
        risk_conclusions.append(
            "历史记录（含局部维修与处理建议）不能证明维修已完成。缺少完工验收或复查材料，且未确认两次是否为同一部位，无法判断是否修后复发或本次是否符合维修条件。"
        )
    elif comp_val == "否" or same_part_val == "否":
        risk_conclusions.append(
            "根据当前已确认事实，无法确认属于同一部位维修后复发，本次是否符合维修条件须按新损坏现状另行现场核实。"
        )

    if has_unverified_self_claim:
        boundary_notes.append("用户自述有相关完工/复查材料，但不等于系统已核验材料原件，仍须线下核验验收及复查原件。")

    if missing_completion:
        missing_materials.append("完工/验收记录：证明此前建议的修复或重做工程是否实际施工并验收合格")
        missing_materials.append("复查记录：证明施工完成后隐患是否已消除及复查时间节点")
    if missing_same_part:
        missing_materials.append("同部位与当前现场核实：确认本次新脱落部位与历史档案是否同一部位（若存在掉块风险须在安全警戒外核查）")
    if warranty_val in (None, "不知道"):
        missing_materials.append("质量保修期核实材料（《住宅质量保证书》或竣工交付时间，对照第 2.1、4.5.1 条）")
    if common_val in (None, "不知道"):
        missing_materials.append("共用部位权属/工程范围核实（对照第 2.2 条）")
    if improper_val in (None, "不知道"):
        missing_materials.append("损坏成因核实（排除使用不当或第三方人为破坏，对照第 1.2 条）")

    boundary_notes.append(
        "严禁把历史档案中 AF 格“符合维修条件”作为本次结论或当前资格答案；历史 W 格“多次局部维修”与 AH 格“临时修补”不能证明建议工程已完工。"
    )
    if not emergency_active:
        boundary_notes.append("待确认必核应急问题：现场当前“是否正在掉块”或存在高空坠落即时危险（历史 AD 格“有脱落危险”不代表当前正在掉块）。")

    pending_qs = _pending_questions(facts, emergency_active=emergency_active, intent=resolved_intent)

    lines = []
    if emergency_active:
        lines.append(EMERGENCY_WARNING_TEXT)
        lines.append("")
    lines.append("【本次自述（当前输入与已确认事实）】")
    for sline in self_report_lines:
        lines.append(f"- {sline}")
    lines.append("")
    lines.append("【档案记载（仅历史记录，不作本次资格结论）】")
    if history_items:
        for item in history_items:
            lines.append(f"- [{item['date']}｜{item['cell_ref']}] {item['field_label']}：{item['content']}")
    else:
        lines.append("- 未检索到本楼已发布的历史维修资金台账记录。")
    lines.append("")
    lines.append("【风险与缺证判断】")
    for rc in risk_conclusions:
        lines.append(f"- {rc}")
    if missing_materials:
        lines.append("【待补材料与核实清单】")
        for idx, m in enumerate(missing_materials, start=1):
            lines.append(f"{idx}. {m}")
    for bn in boundary_notes:
        lines.append(f"- 边界提示：{bn}")

    if emergency_active:
        recommendations = [
            "首要处置：立即执行人员撤离与地面警戒隔离，联系物业及应急/专业处置部门到场；严禁人员靠近拍照或测量裂缝宽度。",
            "待应急排险稳定后，再按缺失材料清单补充完工/验收记录、复查记录及同部位核实材料。",
            f"免责边界：{DISCLAIMER_TEXT}（复核状态：unreviewed）。",
        ]
    else:
        recommendations = [
            "优先确认现场“是否正在掉块”；如存在持续坠落风险，先撤离并隔离现场，切勿靠近取证。",
            "按待补材料清单补充完工/验收记录、复查记录及同部位与当前现场核实；未补齐前保持缺证拒答/待核状态。",
            f"免责边界：{DISCLAIMER_TEXT}（复核状态：unreviewed）。",
        ]

    return _build_turn_output(
        status="emergency" if emergency_active else "answered",
        intent=resolved_intent,
        emergency_active=emergency_active,
        warning=warning,
        answer="\n".join(lines),
        building_alias=building_alias,
        short_alias=short_alias,
        history_items=history_items,
        history_events=history_events,
        report_clauses=report_clauses,
        all_evidence=all_evidence,
        facts=facts,
        pending_qs=pending_qs,
        self_report_lines=self_report_lines,
        risk_conclusions=risk_conclusions,
        missing_materials=missing_materials,
        boundary_notes=boundary_notes,
        recommendations=recommendations,
    )


def _build_turn_output(
    *,
    status: str,
    intent: str,
    emergency_active: bool,
    warning: str | None,
    answer: str,
    building_alias: str,
    short_alias: str,
    history_items: list[dict[str, Any]],
    history_events: list[dict[str, Any]] | None = None,
    report_clauses: list[dict[str, Any]],
    all_evidence: list[dict[str, Any]],
    facts: list[dict[str, Any]],
    pending_qs: list[dict[str, Any]],
    self_report_lines: list[str],
    risk_conclusions: list[str],
    missing_materials: list[str],
    boundary_notes: list[str],
    recommendations: list[str],
) -> QATurnOutput:
    facts_out = _format_facts_out(facts)
    facts_summary = [
        {
            "question_id": f["question_id"],
            "fact_key": f["fact_key"],
            "label": f["label"],
            "value_label": str(f["value"]),
            "verify_status": f["verify_status"],
        }
        for f in facts_out
    ]

    history_summary = (
        f"以下陈述仅历史记录（对象：{short_alias}），逐项绑定已发布治理台账与脱敏原始单元格坐标；"
        "历史结论不等于本次维修资金资格或已完工证明。"
        if history_items
        else "当前事项无已发布的历史检测记录。"
    )

    report_sections = {
        "history_playback": {
            "title": "历史事实回放",
            "summary": history_summary,
            "items": [
                {
                    "date": item["date"],
                    "cell_ref": item["cell_ref"],
                    "field_label": item["field_label"],
                    "content": item["content"],
                    "note": item["note"],
                }
                for item in history_items
            ],
            "events": list(history_events or []),
        },
        "risk_and_gaps": {
            "title": "风险与缺证判断",
            "conclusions": risk_conclusions,
            "missing_materials": missing_materials,
            "boundary_notes": boundary_notes,
        },
        "clause_references": {
            "title": "依据条文定位",
            "intro": (
                "以下条文定位来源于已核验入库的《北京市住宅专项维修资金使用审核标准》（京建发〔2010〕272号）正文，"
                "标明物理页码用于溯源核对，在未完成现场与缺证核实前不代表本案已适用。"
            ),
            "items": [
                {
                    "edition_code": rc["edition_code"],
                    "clause_no": rc["clause_no"],
                    "text_part": rc["text_part"],
                    "page_no": rc["page_no"],
                    "heading": rc["heading"],
                    "summary": rc["summary"],
                    "citation_note": rc["citation_note"],
                }
                for rc in report_clauses
            ],
        },
        "recommendations_and_disclaimer": {
            "title": "建议与免责边界",
            "recommendations": recommendations,
            "disclaimer": DISCLAIMER_TEXT,
            "review_status_note": "未复核，无现场专业复核人时严禁系统或模型代签",
        },
    }

    reference_evidence = [
        ev for ev in all_evidence if ev.get("kind") == "standard_reference"
    ]
    if reference_evidence:
        report_sections["reference_clauses"] = {
            "title": "待核验参考条文/附表",
            "intro": (
                "以下条目来自 M2.3 全量标准向量检索，citable=false，"
                "仅作检索参考，不构成正式引用。"
            ),
            "items": [
                {
                    "edition_code": ev.get("edition_code"),
                    "view": ev.get("view"),
                    "clause_no": ev.get("clause_no"),
                    "table_no": ev.get("table_no"),
                    "parent_clause_no": ev.get("parent_clause_no"),
                    "edition_status": ev.get("edition_status"),
                    "citable": False,
                    "page_from": ev.get("page_from"),
                    "page_to": ev.get("page_to"),
                    "summary": ev.get("summary"),
                    "locator": ev.get("locator"),
                    "score": ev.get("score"),
                    "collapsed_count": int(ev.get("collapsed_count") or 0),
                    "folded_pages": list(ev.get("folded_pages") or []),
                    "folded_page_from": ev.get("folded_page_from"),
                    "folded_page_to": ev.get("folded_page_to"),
                }
                for ev in reference_evidence
            ],
        }

    sections_preview = {
        "history_playback": report_sections["history_playback"],
        "self_report": self_report_lines,
        "risk_and_gaps": report_sections["risk_and_gaps"],
        "clause_references": report_sections["clause_references"],
    }
    if "reference_clauses" in report_sections:
        sections_preview["reference_clauses"] = report_sections["reference_clauses"]
    if getattr(all_evidence, "reference_timed_out", False):
        sections_preview["reference_timeout"] = True

    claims: list[dict[str, Any]] = []
    for item in history_items:
        if item.get("evidence_id"):
            claims.append(
                {
                    "text": f"[{item['date']}｜{item['cell_ref']}] {item['field_label']}：{item['content']}",
                    "evidence_id": item["evidence_id"],
                    "subject_type": "self_history",
                    "subject_id": short_alias,
                    "event_date": item["date"],
                }
            )
    for rc in report_clauses:
        claims.append(
            {
                "text": f"{rc['edition_code']} 第 {rc['clause_no']} 条：{rc['summary']}",
                "evidence_id": rc["evidence_id"],
                "subject_type": "standard_clause",
                "subject_id": f"{rc['edition_code']}#{rc['clause_no']}",
                "event_date": None,
            }
        )

    return QATurnOutput(
        status=status,
        intent=intent,
        emergency_active=emergency_active,
        warning=warning,
        answer=answer,
        sections_preview=sections_preview,
        questions=pending_qs,
        evidence=all_evidence,
        facts=facts_out,
        allowed_intents=ALLOWED_INTENT_OPTIONS,
        report_sections=report_sections,
        facts_summary=facts_summary,
        claims=claims,
        building_alias=building_alias,
    )


def _resolve_s6_intent(
    text: str | None,
    requested_intent: str,
    tracks: list[str],
    clarification_choice: str | None = None,
) -> str:
    if clarification_choice in {"compare_reference", "new_case"}:
        return "new_case"
    resolved = resolve_intent(text or "", requested_intent)
    if resolved == "out_of_scope":
        t = (text or "").strip()
        domain_kws = (
            "裂缝", "开裂", "倾斜", "沉降", "承重", "梁", "柱", "墙", "楼板",
            "基础", "安全", "鉴定", "砖混", "混凝土", "年代", "结构", "评估",
            "检测", "损坏", "脱落", "掉块", "异响", "对比", "参考", "邻楼",
            "日常", "巡检", "修缮", "维修", "漏水", "渗水", "空鼓", "屋面",
            "排查", "两者", "两项", "跳过",
        )
        if any(k in t for k in domain_kws):
            return "new_case"
    return resolved


def _build_year_era_bin(build_year: int | None) -> str | None:
    if build_year is None:
        return None
    if build_year < 1980:
        return "pre_1980"
    if build_year < 1990:
        return "1980s"
    if build_year <= 2001:
        return "1990_2001"
    if build_year <= 2010:
        return "2002_2010"
    return "post_2011"


def _build_multitrack_clause_evidence(
    conn: Connection,
    *,
    org_code: str,
    building_id: int | None,
    case_id: int,
    tracks: list[str],
    selected_editions: list[dict[str, Any]],
    cited_clause_nos: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build verified clause evidence items across all selected editions for S6/S7."""
    ev_items: list[dict[str, Any]] = []
    report_clauses: list[dict[str, Any]] = []
    seen_eids: set[str] = set()

    ed_ids: list[str] = []
    for ed in selected_editions:
        if isinstance(ed, dict) and ed.get("edition_id"):
            eid = str(ed["edition_id"]).strip()
            if eid and eid not in ed_ids:
                ed_ids.append(eid)
        elif isinstance(ed, str) and ed.strip() and ed.strip() not in ed_ids:
            ed_ids.append(ed.strip())
    if "repair_fund" in tracks and "京建发〔2010〕272号" not in ed_ids:
        ed_ids.insert(0, "京建发〔2010〕272号")

    for ed_id in ed_ids:
        target_nos = ["1.2", "2.1", "2.2", "2.3", "4.5.1", "4.5.3"] if ed_id == "京建发〔2010〕272号" else None
        clause_nos = (
            list(dict.fromkeys(target_nos + cited_clause_nos))
            if target_nos is not None
            else None
        )
        verified = get_verified_clauses_for_edition(
            conn,
            edition_id=ed_id,
            clause_nos=clause_nos,
        )
        if not verified:
            continue
        limit_rows = verified
        for c in limit_rows:
            cno = str(c["clause_no"])
            label = "当年引用" if (ed_id == "京建发〔2010〕272号" and cno in cited_clause_nos) else "核查对照条文（未确认本案适用）"
            ev_id = ensure_clause_evidence_token(
                conn,
                org_code=org_code,
                building_id=building_id,
                case_id=case_id,
                edition_id=ed_id,
                clause_no=cno,
                citation_label=label,
            )
            if ev_id in seen_eids:
                continue
            seen_eids.add(ev_id)
            pdf_ok = bool(c["pdf_available"])
            page_from = c["page_from"] if pdf_ok else None
            page_to = c["page_to"] if pdf_ok else None
            pdf_url = f"/api/v1/evidence/{ev_id}/pdf#page={page_from}" if (pdf_ok and page_from) else None
            summary = (c.get("text") or "").replace("\n", " ")[:140]
            ev_items.append(
                {
                    "evidence_id": ev_id,
                    "kind": "clause",
                    "title": f"{ed_id} 第 {cno} 条",
                    "citation_label": label,
                    "summary": summary,
                    "edition_code": ed_id,
                    "clause_no": cno,
                    "text_part": c["text_part"],
                    "page_from": page_from,
                    "page_to": page_to,
                    "available": pdf_ok,
                    "pdf_available": pdf_ok,
                    "pdf_url": pdf_url,
                }
            )
            page_txt = f"第 {page_from} 页" if (pdf_ok and page_from) else "原件PDF不可用或指纹未核验"
            report_clauses.append(
                {
                    "evidence_id": ev_id,
                    "edition_code": ed_id,
                    "clause_no": cno,
                    "text_part": c["text_part"],
                    "page_no": page_from,
                    "heading": c["heading"],
                    "summary": summary,
                    "citation_note": f"{label}（{c['text_part']}，{page_txt}）",
                }
            )
    return ev_items, report_clauses


def _collect_neighbor_references_and_candidates(
    conn: Connection,
    *,
    org_code: str,
    case_id: int,
    case_building_id: int | None,
    publish_id: int,
    tracks: list[str],
    include_evidence_tokens: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[Tier2Candidate]]:
    """Fetch authorized neighbor kb_chunk rows, sanitize via evidence_repo, and build Tier-2 candidates."""
    neighbor_refs: list[dict[str, Any]] = []
    neighbor_ev_items: list[dict[str, Any]] = []
    candidates: list[Tier2Candidate] = []
    seen_eids: set[str] = set()

    unmasked = get_settings().internal_unmasked_mode
    neighbor_meta_by_id: dict[int, dict[str, str]] = {}
    for t in tracks:
        rows = list_authorized_neighbor_chunks(
            conn,
            org_code=org_code,
            publish_id=publish_id,
            exclude_building_id=case_building_id,
            track=t,
            limit=30,
        )
        if unmasked and rows:
            nb_ids = sorted({int(r["building_id"]) for r in rows if r.get("building_id") is not None})
            if nb_ids:
                brows = conn.execute(
                    text("SELECT building_id, zhuang_id, unique_code, address FROM buildings WHERE building_id = ANY(:bids)"),
                    {"bids": nb_ids},
                ).mappings().all()
                for br in brows:
                    code = str(br["zhuang_id"] or br["unique_code"] or f"#{br['building_id']}").strip()
                    addr = str(br["address"] or "").strip()
                    neighbor_meta_by_id[int(br["building_id"])] = {
                        "label": f"{addr}（编号 {code}）" if addr else f"编号 {code}",
                        "address": addr,
                        "code": code,
                    }
        for r in rows:
            grade = r.get("grade_code")
            if grade:
                candidates.append(
                    Tier2Candidate(
                        label=str(grade),
                        weight=1.0,
                        features={
                            "building.structure_type": r.get("structure_type") or "不知道",
                            "building.build_year_era": _build_year_era_bin(r.get("build_year")) or "不知道",
                        },
                    )
                )
            if not include_evidence_tokens or len(neighbor_refs) >= 5:
                continue
            ev_id = ensure_neighbor_chunk_evidence_token(
                conn,
                org_code=org_code,
                case_id=case_id,
                case_building_id=case_building_id,
                publish_id=publish_id,
                chunk_id=int(r["chunk_id"]),
            )
            if ev_id in seen_eids:
                continue
            seen_eids.add(ev_id)
            proj = resolve_evidence_detail(
                conn,
                evidence_id=ev_id,
                org_code=org_code,
                case_id=case_id,
            )
            if proj is None:
                continue
            neighbor_meta = (
                neighbor_meta_by_id.get(int(r["building_id"]))
                if unmasked and r.get("building_id") is not None
                else None
            )
            nb_alias = neighbor_meta["label"] if neighbor_meta else proj["neighbor_alias"]
            neighbor_refs.append(
                {
                    "evidence_id": ev_id,
                    "neighbor_alias": nb_alias,
                    "address": neighbor_meta["address"] if neighbor_meta else None,
                    "building_code": neighbor_meta["code"] if neighbor_meta else None,
                    "track": proj.get("track"),
                    "edition_era": proj.get("edition_era"),
                    "structure_type": proj.get("structure_type"),
                    "build_year": proj.get("build_year"),
                    "floors_count": proj.get("floors_count"),
                    "defect_tags": list(proj.get("defect_tags") or []),
                    "summary": proj["summary"],
                    "detection_date": proj.get("detection_date"),
                    "date_unknown": bool(proj.get("date_unknown", True)),
                    "project_type": proj.get("project_type"),
                    "damage_desc": proj.get("damage_desc"),
                    "appraisal_name": proj.get("appraisal_name"),
                    "appraisal_type": proj.get("appraisal_type"),
                    "grade_code": proj.get("grade_code"),
                    "grade_raw": proj.get("grade_raw"),
                    "conclusion_raw": proj.get("conclusion_raw"),
                    "suggestion": proj.get("suggestion"),
                    "editions": list(proj.get("editions") or []),
                    "edition_details": list(proj.get("edition_details") or []),
                    "note": "邻楼历史仅作参考，严禁写入本楼事实或定级结论",
                }
            )
            neighbor_ev_items.append(
                {
                    "evidence_id": ev_id,
                    "kind": "neighbor_chunk",
                    "title": str(proj["neighbor_alias"]),
                    "citation_label": "邻楼参考（不作本楼结论）",
                    "summary": str(proj["summary"]),
                    "available": True,
                    "neighbor_alias": proj["neighbor_alias"],
                    "track": proj.get("track"),
                    "edition_era": proj.get("edition_era"),
                    "structure_type": proj.get("structure_type"),
                    "build_year": proj.get("build_year"),
                    "floors_count": proj.get("floors_count"),
                    "defect_tags": list(proj.get("defect_tags") or []),
                    "detection_date": proj.get("detection_date"),
                    "date_unknown": bool(proj.get("date_unknown", True)),
                    "project_type": proj.get("project_type"),
                    "damage_desc": proj.get("damage_desc"),
                    "appraisal_name": proj.get("appraisal_name"),
                    "appraisal_type": proj.get("appraisal_type"),
                    "grade_code": proj.get("grade_code"),
                    "grade_raw": proj.get("grade_raw"),
                    "conclusion_raw": proj.get("conclusion_raw"),
                    "suggestion": proj.get("suggestion"),
                    "editions": list(proj.get("editions") or []),
                    "edition_details": list(proj.get("edition_details") or []),
                }
            )
    return neighbor_refs, neighbor_ev_items, candidates


def evaluate_s6_turn(
    conn: Connection,
    *,
    case_row: dict[str, Any],
    org_code: str,
    facts: list[dict[str, Any]],
    user_text: str | None,
    requested_intent: str,
    emergency_from_text: bool = False,
    clarification_choice: str | None = None,
    pending_clarification_state: dict[str, Any] | None = None,
    include_neighbor_refs: bool = False,
) -> QATurnOutput:
    """Evaluate a Wave-04 S6 multi-track Q&A turn using ``core/`` ontology, rules, and planner."""
    _validate_user_text(user_text)
    case_id = int(case_row["case_id"])
    pinned_publish_id = assert_publish_snapshot_exists(conn, case_row.get("publish_id"))
    tracks = [str(t).strip() for t in (case_row.get("tracks") or ["repair_fund"]) if str(t).strip()]
    building_id = case_row.get("building_id")
    known_build_year_era: str | None = None
    known_structure_type: str | None = None

    if building_id is not None:
        building_id = int(building_id)
        b_summary = get_building_summary(
            conn,
            building_id=building_id,
            org_code=org_code,
            publish_id=pinned_publish_id,
            strict_snapshot=True,
        )
        assert b_summary is not None
        building_alias = b_summary["building_alias"]
        short_alias = b_summary["short_alias"]
        known_structure_type = b_summary.get("structure_type")
        known_build_year_era = _build_year_era_bin(b_summary.get("build_year"))
        timeline = get_building_timeline(
            conn,
            building_id=building_id,
            org_code=org_code,
            case_id=case_id,
            publish_id=pinned_publish_id,
            strict_snapshot=True,
        )
    else:
        if get_settings().internal_unmasked_mode:
            building_alias = "未绑定楼幢（可补充编号或直接评估）"
            short_alias = "未绑定楼幢"
        else:
            building_alias = "未绑定台账楼幢（新建评估）"
            short_alias = "新建评估房屋"
        timeline = None

    # Check building switch clarification first
    switch_det = detect_building_switch_intent(user_text, current_building_label=short_alias)
    active_clarification = pending_clarification_state
    resolved_compare = clarification_choice == "compare_reference" or (
        switch_det.detected and not switch_det.needs_clarification and switch_det.suggested_mode == "compare_reference"
    )
    resolved_new_case = clarification_choice == "new_case" or (
        switch_det.detected and not switch_det.needs_clarification and switch_det.suggested_mode == "new_case"
    )

    if switch_det.needs_clarification and clarification_choice is None:
        active_clarification = {
            "status": "pending",
            "mentioned_building": switch_det.mentioned_building,
            "prompt": switch_det.clarification_prompt,
            "options": [opt.to_dict() for opt in switch_det.options],
        }
    elif resolved_compare:
        active_clarification = {
            "status": "resolved",
            "resolved_action": "compare_reference",
            "mentioned_building": (pending_clarification_state or {}).get("mentioned_building") or switch_det.mentioned_building,
        }
    elif resolved_new_case:
        active_clarification = {
            "status": "resolved",
            "resolved_action": "new_case",
            "mentioned_building": (pending_clarification_state or {}).get("mentioned_building") or switch_det.mentioned_building,
        }

    halt_on_emergency = not get_settings().internal_unmasked_mode

    # Check active facts and rules
    rule_eval = evaluate_case_rules(
        tracks=tracks,
        facts=facts,
        user_text=user_text,
        intent=requested_intent if requested_intent != "auto" else "new_case",
        emergency_from_text=emergency_from_text,
        halt_on_emergency=halt_on_emergency,
    )
    emergency_active = rule_eval.emergency_active
    warning = EMERGENCY_WARNING_TEXT if (emergency_active and halt_on_emergency) else None

    history_items, cell_evs, cited_clause_nos, history_events = _extract_history_from_timeline(
        timeline,
        short_alias,
        building_alias,
    )
    has_hist_suggestion = any(
        bool(ev.get("suggestion"))
        for ev in (
            list((timeline or {}).get("known_date_events") or [])
            + list((timeline or {}).get("unknown_date_events") or [])
        )
    )

    resolved_intent = _resolve_s6_intent(
        user_text,
        requested_intent,
        tracks,
        clarification_choice=clarification_choice,
    )
    if resolved_intent == "new_case" and user_text and is_old_standard_request(user_text, requested_intent):
        resolved_intent = "old_standard"

    rule_eval = evaluate_case_rules(
        tracks=tracks,
        facts=facts,
        user_text=user_text,
        intent=resolved_intent,
        emergency_from_text=emergency_from_text,
        halt_on_emergency=halt_on_emergency,
        has_historical_repair_suggestion=has_hist_suggestion,
    )
    emergency_active = rule_eval.emergency_active
    warning = EMERGENCY_WARNING_TEXT if (emergency_active and halt_on_emergency) else None

    clause_evs, report_clauses = _build_multitrack_clause_evidence(
        conn,
        org_code=org_code,
        building_id=building_id,
        case_id=case_id,
        tracks=tracks,
        selected_editions=list(case_row.get("selected_editions") or []),
        cited_clause_nos=cited_clause_nos if resolved_intent == "history_playback" else [],
    )

    # Ensure case_fact evidence tokens exist for confirmed/unknown facts
    facts_non_pending = [
        f for f in facts if str(f.get("verify_status") or "") != "pending"
    ]
    facts_out = _format_facts_out(facts_non_pending)
    fact_evs: list[dict[str, Any]] = []
    for f, fout in zip(facts_non_pending, facts_out):
        if fout["verify_status"] not in {"confirmed", "unknown"}:
            continue
        eid = fout.get("evidence_id")
        if not eid:
            eid = ensure_case_fact_evidence_token(
                conn,
                org_code=org_code,
                case_id=case_id,
                building_id=building_id,
                fact_id=int(f["fact_id"]),
                fact_key=str(f["fact_key"]),
                fact_version=int(f["fact_version"]),
            )
            fout["evidence_id"] = eid
        fact_evs.append(
            {
                "evidence_id": eid,
                "kind": "case_fact",
                "title": str(fout["label"]),
                "citation_label": "用户自述/已确认事实",
                "summary": f"{fout['label']}：{fout['value']}（{fout['verify_status']}）",
                "available": True,
                "case_id": case_id,
                "fact_id": fout["fact_id"],
                "fact_key": fout["fact_key"],
                "verify_status": fout["verify_status"],
                "fact_version": fout["fact_version"],
                "confirmed_at": fout["created_at"],
            }
        )

    want_neighbors = bool(include_neighbor_refs or resolved_compare)
    neighbor_refs, neighbor_evs, tier2_candidates = _collect_neighbor_references_and_candidates(
        conn,
        org_code=org_code,
        case_id=case_id,
        case_building_id=building_id,
        publish_id=pinned_publish_id,
        tracks=tracks,
        include_evidence_tokens=want_neighbors,
    )

    all_evidence = _EvidenceList(cell_evs + fact_evs + neighbor_evs + clause_evs)
    selected_edition_ids = [
        str(ed["edition_id"]).strip()
        for ed in (case_row.get("selected_editions") or [])
        if isinstance(ed, dict) and ed.get("edition_id")
    ]
    formal_clause_keys = {
        (
            str(ev.get("edition_code") or ev.get("edition_id") or ""),
            str(ev.get("clause_no") or ""),
        )
        for ev in all_evidence
        if ev.get("kind") == "clause" and ev.get("clause_no")
    }
    reference_items, reference_timeout = _build_standard_reference_evidence(
        conn,
        org_code=org_code,
        query=user_text,
        track=_single_case_track(tracks),
        edition_ids=selected_edition_ids,
        exclude_clause_keys=formal_clause_keys,
    )
    all_evidence += reference_items
    all_evidence.reference_timed_out = reference_timeout

    # Handle pending building clarification pause (never pollute either building's facts!)
    if active_clarification and active_clarification.get("status") == "pending":
        prompt = str(active_clarification.get("prompt") or "请先确认您提及的其他楼幢是作为对比参考还是新建评估事项。")
        answer_lines = []
        if emergency_active:
            answer_lines.append(EMERGENCY_WARNING_TEXT)
            answer_lines.append("")
        answer_lines.append(f"【对象澄清确认】{prompt}")
        out = _build_turn_output(
            status="needs_clarification",
            intent=resolved_intent,
            emergency_active=emergency_active,
            warning=warning,
            answer="\n".join(answer_lines),
            building_alias=building_alias,
            short_alias=short_alias,
            history_items=history_items,
            history_events=history_events,
            report_clauses=report_clauses,
            all_evidence=all_evidence,
            facts=facts,
            pending_qs=[],
            self_report_lines=[user_text] if user_text else [],
            risk_conclusions=list(rule_eval.risk_conclusions),
            missing_materials=list(rule_eval.missing_materials),
            boundary_notes=list(rule_eval.boundary_notes) + ["检测到提及跨楼幢对象，在用户确认前不改写任一楼幢事实。"],
            recommendations=list(rule_eval.recommendations),
        )
        out.workflow_version = "s7"
        out.pending_building_clarification = active_clarification
        out.neighbor_references = []
        return out

    # Handle old_standard request
    if resolved_intent == "old_standard":
        answer_text = (
            (f"{EMERGENCY_WARNING_TEXT}\n\n" if emergency_active else "")
            + "当前原型未开放旧版/已废止标准覆写（edition_overrides），仅按现行适用标准对照核查；"
            "若历史记录引用了已废止标准，系统将标注“已废止，仅作历史说明”并列明对应现行版。"
        )
        out = _build_turn_output(
            status="out_of_scope_old_standard",
            intent="old_standard",
            emergency_active=emergency_active,
            warning=warning,
            answer=answer_text,
            building_alias=building_alias,
            short_alias=short_alias,
            history_items=history_items,
            history_events=history_events,
            report_clauses=report_clauses,
            all_evidence=all_evidence,
            facts=facts,
            pending_qs=[],
            self_report_lines=[user_text] if user_text else [],
            risk_conclusions=list(rule_eval.risk_conclusions),
            missing_materials=list(rule_eval.missing_materials),
            boundary_notes=list(rule_eval.boundary_notes),
            recommendations=list(rule_eval.recommendations),
        )
        out.workflow_version = "s7"
        out.pending_building_clarification = None
        out.neighbor_references = neighbor_refs
        return out

    # Plan Tier 1 / Tier 2 follow-up questions
    plan = plan_questions(
        tracks=tracks,
        facts=facts,
        intent=resolved_intent,
        emergency_active=emergency_active,
        stop_on_emergency=halt_on_emergency,
        skip_subject_confirmation=not halt_on_emergency,
        building_bound=building_id is not None,
        known_build_year_era=known_build_year_era,
        known_structure_type=known_structure_type,
        candidates=tier2_candidates,
        max_questions=3,
    )
    pending_qs = plan.to_question_dicts()
    plan_meta = {
        "tier": plan.tier,
        "mode": plan.mode,
        "stop_reason": plan.stop_reason,
        "n_eff": plan.n_eff,
        "credible_distribution": plan.credible_distribution,
        "slot_gains": [
            {
                "fact_key": sg.fact_key,
                "question_id": sg.question_id,
                "unknown_rate": round(sg.unknown_rate, 4),
                "excluded_sparse": sg.excluded_sparse,
                "gain": round(sg.gain, 6) if sg.gain is not None else None,
                "reason": sg.reason,
            }
            for sg in plan.slot_gains
        ],
    }

    self_report_lines: list[str] = []
    if user_text:
        self_report_lines.append(f"本次自述原文：{user_text}")
    for fout in facts_out:
        self_report_lines.append(f"{fout['label']}：{fout['value']}（状态：{fout['verify_status']}）")

    lines: list[str] = []
    if emergency_active and halt_on_emergency:
        lines.append(EMERGENCY_WARNING_TEXT)
        lines.append("")
    if resolved_new_case:
        mentioned = (active_clarification or {}).get("mentioned_building") or "目标新楼幢"
        lines.append(f"【已确认新建事项方向】未将 {mentioned} 情况写入当前事项事实表；请为 {mentioned} 单独建档。")
        lines.append("")
    elif resolved_compare:
        lines.append("【已确认仅作邻楼对比参考】已隔离展示授权邻楼参考，严禁写入本楼事实或定级结论。")
        lines.append("")

    if resolved_intent == "history_playback":
        if history_events:
            lines.append(f"已调取 {short_alias} 共 {len(history_events)} 条历史档案记载（完整字段见右侧「历史档案记载」）：")
            for hev in history_events:
                parts = [
                    hev.get("date_label") or "日期未知",
                    hev.get("damage_desc") or "未记录损坏描述",
                ]
                if hev.get("project_type"):
                    parts.append(f"项目类型：{hev['project_type']}")
                if hev.get("appraisal_name") or hev.get("appraisal_type"):
                    parts.append(f"鉴定类型：{hev.get('appraisal_name') or hev.get('appraisal_type')}")
                if hev.get("basis_text"):
                    parts.append(f"依据：{hev['basis_text']}")
                concl = hev.get("conclusion_name") or hev.get("conclusion_raw") or hev.get("grade_raw")
                if concl:
                    parts.append(f"结论：{concl}")
                lines.append("- " + " ｜ ".join(parts))
        else:
            if building_id is None:
                lines.append("当前尚未绑定具体楼幢，请直接输入要查询的楼幢编号或地址，我将为您定位并调取历史档案。")
            else:
                lines.append(f"当前 {short_alias} 暂无已发布的历史检测档案。")
    elif pending_qs:
        first_qid = str(pending_qs[0].get("question_id") or "")
        hist_hint = (
            f"已调取 {len(history_events)} 条历史档案（详见右侧「历史档案记载」）。"
            if history_events
            else "暂未检索到该楼已发布的历史档案。"
        )
        if first_qid == "q_assessment_purpose":
            lines.append(f"已关联 {short_alias}，{hist_hint}")
            lines.append("为确保后续核查口径与适用标准准确，请先确认本次需求类型（也可直接跳过）：")
        elif user_text and user_text.startswith("事实确认/更新："):
            confirmed_txt = user_text.removeprefix("事实确认/更新：").strip()
            lines.append(f"已记录：{confirmed_txt}。请继续确认下一项：")
        else:
            lines.append(f"已收到您的描述并关联 {short_alias}，{hist_hint}")
            lines.append("请先确认以下现场信息，确认完成后将为您整理规则核查结论：")
    else:
        lines.append("【本次自述（当前输入与已确认事实）】")
        for sline in self_report_lines or ["暂未录入自述或确认事实"]:
            lines.append(f"- {sline}")
        lines.append("")
        lines.append("【档案记载（仅历史记录，不作本次结论）】")
        if history_items:
            for item in history_items:
                lines.append(f"- [{item['date']}｜{item['cell_ref']}] {item['field_label']}：{item['content']}")
        else:
            lines.append("- 未检索到本楼已发布的历史台账记录。")
        lines.append("")
        lines.append("【研判结论】" if not halt_on_emergency else "【规则核查与缺证判断】")
        for rc in rule_eval.risk_conclusions:
            lines.append(f"- {rc}")
        for tv in rule_eval.track_verdicts.values():
            lines.append(f"- [{tv.track}] {tv.summary_text}")
        if rule_eval.missing_materials:
            lines.append("【待补材料与核实清单】")
            for idx, m in enumerate(rule_eval.missing_materials, start=1):
                lines.append(f"{idx}. {m}")

    # Build controlled claims (current_case facts + self_history + neighbor_case + standard_clause)
    claims: list[dict[str, Any]] = []
    for fout in facts_out:
        if fout["verify_status"] in {"confirmed", "unknown"} and fout.get("evidence_id"):
            claims.append(
                {
                    "text": render_current_fact_line(
                        label=fout["label"],
                        value=fout["value"],
                        verify_status=fout["verify_status"],
                    ),
                    "evidence_id": fout["evidence_id"],
                    "subject_type": "current_case",
                    "subject_id": f"case:{case_id}",
                    "event_date": None,
                    "assertion_type": "current_fact",
                    "target_section": "current_facts",
                    "fact_version": fout["fact_version"],
                }
            )
    for item in history_items:
        if item.get("evidence_id"):
            claims.append(
                {
                    "text": render_self_history_line(
                        alias=short_alias,
                        event_date=None if item["date"].startswith("日期未知") else item["date"],
                        cell_ref=item["cell_ref"],
                        field_label=item["field_label"],
                        content=item["content"],
                    ),
                    "evidence_id": item["evidence_id"],
                    "subject_type": "self_history",
                    "subject_id": short_alias,
                    "event_date": None if item["date"].startswith("日期未知") else item["date"],
                    "assertion_type": "self_history",
                    "target_section": "history_playback",
                }
            )
    for nref in neighbor_refs:
        claims.append(
            {
                "text": render_neighbor_reference_line(
                    alias=nref["neighbor_alias"],
                    event_date=nref.get("detection_date"),
                    summary=nref["summary"],
                ),
                "evidence_id": nref["evidence_id"],
                "subject_type": "neighbor_case",
                "subject_id": nref["neighbor_alias"],
                "event_date": nref.get("detection_date"),
                "assertion_type": "neighbor_reference",
                "target_section": "neighbor_references",
            }
        )
    for rc in report_clauses:
        claims.append(
            {
                "text": render_clause_line(
                    edition_code=rc["edition_code"],
                    clause_no=rc["clause_no"],
                    summary=rc["summary"],
                ),
                "evidence_id": rc["evidence_id"],
                "subject_type": "standard_clause",
                "subject_id": f"{rc['edition_code']}#{rc['clause_no']}",
                "event_date": None,
                "assertion_type": "clause_citation",
                "target_section": "clause_references",
            }
        )

    out = _build_turn_output(
        status="emergency" if (emergency_active and halt_on_emergency) else ("asking" if pending_qs else "answered"),
        intent=resolved_intent,
        emergency_active=emergency_active,
        warning=warning,
        answer="\n".join(lines),
        building_alias=building_alias,
        short_alias=short_alias,
        history_items=history_items,
        history_events=history_events,
        report_clauses=report_clauses,
        all_evidence=all_evidence,
        facts=facts,
        pending_qs=pending_qs,
        self_report_lines=self_report_lines,
        risk_conclusions=list(rule_eval.risk_conclusions),
        missing_materials=list(rule_eval.missing_materials),
        boundary_notes=list(rule_eval.boundary_notes),
        recommendations=list(rule_eval.recommendations),
    )
    out.claims = claims
    out.facts = facts_out
    out.workflow_version = "s7"
    out.pending_building_clarification = None if (resolved_compare or resolved_new_case) else active_clarification
    out.question_plan_meta = plan_meta
    out.neighbor_references = neighbor_refs
    return out

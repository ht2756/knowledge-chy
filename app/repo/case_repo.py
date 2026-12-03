"""Repository queries for assessment cases, conversations, messages, facts, and turn snapshots."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import Connection, text

from app.repo.evidence_repo import ensure_case_fact_evidence_token
from app.services.auth import is_all_org_access


def get_active_publish_id(conn: Connection) -> int | None:
    """Fetch the latest active published governance_publish id present in snapshot."""
    row = conn.execute(
        text(
            """
            SELECT gp.publish_id
            FROM governance_publish gp
            WHERE gp.status = 'published'
              AND EXISTS (
                  SELECT 1
                  FROM published_timeline_snapshot pts
                  WHERE pts.publish_id = gp.publish_id
              )
            ORDER BY gp.publish_id DESC
            LIMIT 1
            """
        )
    ).first()
    return int(row[0]) if row is not None else None


def get_active_editions_for_track(conn: Connection, track: str) -> list[dict[str, Any]]:
    """Select active standard editions from track_standard_rule + standard_edition."""
    rows = conn.execute(
        text(
            """
            SELECT
                tsr.track,
                se.edition_id,
                s.name AS standard_name,
                se.version,
                se.status,
                tsr.role,
                se.doc_sha256
            FROM track_standard_rule tsr
            JOIN standard_edition se ON se.edition_id = tsr.edition_id
            JOIN standards s ON s.standard_id = se.standard_id
            WHERE tsr.track = :track
              AND tsr.valid_to IS NULL
              AND se.status = '现行'
            ORDER BY tsr.id ASC
            """
        ),
        {"track": track},
    ).mappings().all()
    return [dict(r) for r in rows]


def get_active_editions_for_tracks(conn: Connection, tracks: list[str]) -> list[dict[str, Any]]:
    """Select active standard editions across one or more tracks in deterministic order."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for t in tracks:
        for row in get_active_editions_for_track(conn, t):
            key = (str(row.get("track") or t), str(row["edition_id"]))
            if key not in seen:
                seen.add(key)
                out.append(row)
    return out


def create_assessment_case(
    conn: Connection,
    *,
    building_id: int | None,
    publish_id: int,
    tracks: list[str],
    selected_editions: list[dict[str, Any]],
    org_code: str,
    case_mode: str,
    created_by: str,
    initial_description: str = "",
    workflow_version: str = "s3",
) -> dict[str, Any]:
    """Insert a new assessment_case and initial case_event."""
    row = conn.execute(
        text(
            """
            INSERT INTO assessment_case (
                building_id,
                publish_id,
                tracks,
                edition_overrides,
                selected_editions,
                status,
                fact_version,
                org_code,
                case_mode,
                workflow_version,
                created_by
            )
            VALUES (
                :building_id,
                :publish_id,
                :tracks,
                '[]'::jsonb,
                CAST(:selected_editions AS JSONB),
                'draft',
                1,
                :org_code,
                :case_mode,
                :workflow_version,
                :created_by
            )
            RETURNING
                case_id, building_id, publish_id, tracks, edition_overrides,
                selected_editions, status, fact_version, case_mode,
                workflow_version, pending_building_clarification,
                created_at, updated_at
            """
        ),
        {
            "building_id": building_id,
            "publish_id": publish_id,
            "tracks": tracks,
            "selected_editions": json.dumps(selected_editions, ensure_ascii=False),
            "org_code": org_code,
            "case_mode": case_mode,
            "workflow_version": workflow_version,
            "created_by": created_by,
        },
    ).mappings().one()

    case_id = int(row["case_id"])
    conn.execute(
        text(
            """
            INSERT INTO case_event (case_id, from_status, to_status, actor, detail)
            VALUES (:case_id, NULL, 'draft', :actor, CAST(:detail AS JSONB))
            """
        ),
        {
            "case_id": case_id,
            "actor": created_by,
            "detail": json.dumps(
                {
                    "event_type": "case_created",
                    "case_mode": case_mode,
                    "workflow_version": workflow_version,
                    "tracks": tracks,
                    "fact_version": 1,
                    "has_initial_description": bool(initial_description.strip()),
                },
                ensure_ascii=False,
            ),
        },
    )
    return dict(row)


def get_case_for_org(
    conn: Connection,
    *,
    case_id: int,
    org_code: str,
    for_update: bool = False,
) -> dict[str, Any] | None:
    """Fetch an assessment_case strictly scoped to org_code."""
    lock_sql = " FOR UPDATE" if for_update else ""
    params: dict[str, Any] = {"case_id": case_id}
    org_sql = ""
    if not is_all_org_access(org_code):
        org_sql = " AND org_code = :org_code"
        params["org_code"] = org_code
    row = conn.execute(
        text(
            f"""
            SELECT
                case_id, building_id, publish_id, tracks, edition_overrides,
                selected_editions, status, fact_version, org_code, case_mode,
                workflow_version, pending_building_clarification,
                created_by, created_at, updated_at
            FROM assessment_case
            WHERE case_id = :case_id
              {org_sql}
            LIMIT 1{lock_sql}
            """
        ),
        params,
    ).mappings().first()
    return dict(row) if row is not None else None


def create_conversation(
    conn: Connection,
    *,
    case_id: int,
    created_by: str,
) -> dict[str, Any]:
    """Create a conversation bound to an assessment_case."""
    row = conn.execute(
        text(
            """
            INSERT INTO conversation (case_id, status, created_by)
            VALUES (:case_id, 'active', :created_by)
            RETURNING conversation_id, case_id, status, created_at
            """
        ),
        {"case_id": case_id, "created_by": created_by},
    ).mappings().one()
    return dict(row)


def get_latest_conversation_for_case(
    conn: Connection,
    *,
    case_id: int,
) -> dict[str, Any] | None:
    """Return the latest active conversation for a case."""
    row = conn.execute(
        text(
            """
            SELECT conversation_id, case_id, status, created_at
            FROM conversation
            WHERE case_id = :case_id
            ORDER BY conversation_id DESC
            LIMIT 1
            """
        ),
        {"case_id": case_id},
    ).mappings().first()
    return dict(row) if row is not None else None


def get_conversation_with_case_for_org(
    conn: Connection,
    *,
    conversation_id: int,
    org_code: str,
) -> dict[str, Any] | None:
    """Fetch conversation joined with org-scoped assessment_case."""
    params: dict[str, Any] = {"conversation_id": conversation_id}
    org_sql = ""
    if not is_all_org_access(org_code):
        org_sql = " AND ac.org_code = :org_code"
        params["org_code"] = org_code
    row = conn.execute(
        text(
            f"""
            SELECT
                c.conversation_id,
                c.case_id,
                c.status AS conversation_status,
                ac.building_id,
                ac.publish_id,
                ac.tracks,
                ac.selected_editions,
                ac.edition_overrides,
                ac.status AS case_status,
                ac.fact_version,
                ac.org_code,
                ac.case_mode,
                ac.workflow_version,
                ac.pending_building_clarification
            FROM conversation c
            JOIN assessment_case ac ON ac.case_id = c.case_id
            WHERE c.conversation_id = :conversation_id
              {org_sql}
            LIMIT 1
            """
        ),
        params,
    ).mappings().first()
    return dict(row) if row is not None else None


def get_message_by_client_msg_id(
    conn: Connection,
    *,
    conversation_id: int,
    client_msg_id: str,
) -> dict[str, Any] | None:
    """Lookup message by (conversation_id, client_msg_id) for idempotency."""
    row = conn.execute(
        text(
            """
            SELECT message_id, conversation_id, client_msg_id, role, intent, content, request_sha256, created_at
            FROM message
            WHERE conversation_id = :conversation_id
              AND client_msg_id = :client_msg_id
            LIMIT 1
            """
        ),
        {"conversation_id": conversation_id, "client_msg_id": client_msg_id},
    ).mappings().first()
    return dict(row) if row is not None else None


def get_turn_snapshot_for_client_msg(
    conn: Connection,
    *,
    conversation_id: int,
    client_msg_id: str,
) -> dict[str, Any] | None:
    """Fetch the assistant turn_snapshot produced for a given client_msg_id."""
    assistant_key = f"{client_msg_id}:assistant"
    row = conn.execute(
        text(
            """
            SELECT ts.turn_id, ts.conversation_id, ts.message_id, ts.case_id,
                   ts.publish_id, ts.fact_version, ts.evidence_ids, ts.response_json, ts.created_at
            FROM turn_snapshot ts
            JOIN message m
              ON m.conversation_id = ts.conversation_id
             AND m.message_id = ts.message_id
            WHERE m.conversation_id = :conversation_id
              AND m.client_msg_id = :assistant_key
            ORDER BY ts.turn_id DESC
            LIMIT 1
            """
        ),
        {"conversation_id": conversation_id, "assistant_key": assistant_key},
    ).mappings().first()
    return dict(row) if row is not None else None


def insert_message(
    conn: Connection,
    *,
    conversation_id: int,
    client_msg_id: str,
    role: str,
    intent: str | None,
    content: str,
    request_sha256: str,
) -> dict[str, Any]:
    """Insert a message row and return it."""
    row = conn.execute(
        text(
            """
            INSERT INTO message (
                conversation_id, client_msg_id, role, intent, content, request_sha256
            )
            VALUES (
                :conversation_id, :client_msg_id, :role, :intent, :content, :request_sha256
            )
            RETURNING message_id, conversation_id, client_msg_id, role, intent, content, request_sha256, created_at
            """
        ),
        {
            "conversation_id": conversation_id,
            "client_msg_id": client_msg_id,
            "role": role,
            "intent": intent,
            "content": content,
            "request_sha256": request_sha256,
        },
    ).mappings().one()
    return dict(row)


def insert_turn_snapshot(
    conn: Connection,
    *,
    conversation_id: int,
    message_id: int,
    case_id: int,
    publish_id: int | None,
    fact_version: int,
    evidence_ids: list[str],
    response_json: dict[str, Any],
    model_name: str = "s3-deterministic",
    prompt_version: str = "s3-v1",
) -> dict[str, Any]:
    """Insert an immutable turn_snapshot respecting composite FK (conversation_id, message_id)."""
    row = conn.execute(
        text(
            """
            INSERT INTO turn_snapshot (
                conversation_id, message_id, case_id, publish_id,
                fact_version, model_name, prompt_version, evidence_ids, response_json
            )
            VALUES (
                :conversation_id, :message_id, :case_id, :publish_id,
                :fact_version, :model_name, :prompt_version, :evidence_ids, CAST(:response_json AS JSONB)
            )
            RETURNING turn_id, conversation_id, message_id, case_id, publish_id, fact_version, evidence_ids, response_json, created_at
            """
        ),
        {
            "conversation_id": conversation_id,
            "message_id": message_id,
            "case_id": case_id,
            "publish_id": publish_id,
            "fact_version": fact_version,
            "model_name": model_name,
            "prompt_version": prompt_version,
            "evidence_ids": evidence_ids,
            "response_json": json.dumps(response_json, ensure_ascii=False),
        },
    ).mappings().one()
    return dict(row)


def update_turn_snapshot_response(
    conn: Connection,
    *,
    turn_id: int,
    response_json: dict[str, Any],
) -> None:
    """Populate turn_id inside response_json immediately upon creation."""
    conn.execute(
        text(
            """
            UPDATE turn_snapshot
            SET response_json = CAST(:response_json AS JSONB)
            WHERE turn_id = :turn_id
            """
        ),
        {
            "turn_id": turn_id,
            "response_json": json.dumps(response_json, ensure_ascii=False),
        },
    )


def list_active_facts(conn: Connection, *, case_id: int) -> list[dict[str, Any]]:
    """Return non-superseded facts for an assessment case."""
    rows = conn.execute(
        text(
            """
            SELECT fact_id, case_id, question_id, fact_key, fact_value,
                   source, verify_status, fact_version, superseded_by, evidence_id, created_at
            FROM case_fact
            WHERE case_id = :case_id
              AND verify_status != 'superseded'
            ORDER BY fact_id ASC
            """
        ),
        {"case_id": case_id},
    ).mappings().all()
    return [dict(r) for r in rows]


def record_fact_and_bump_version(
    conn: Connection,
    *,
    case_id: int,
    org_code: str,
    question_id: str,
    fact_key: str,
    fact_value: dict[str, Any],
    source: str,
    verify_status: str,
    current_fact_version: int,
    from_status: str | None,
    actor: str,
    evidence_id: str | None = None,
    building_id: int | None = None,
) -> tuple[int, bool]:
    """Record a substantive fact change by atomically bumping fact_version and superseding old facts.

    If an active non-superseded fact for the same ``question_id`` already holds the exact
    same ``fact_value`` and ``verify_status``, this is a no-op and returns
    ``(current_fact_version, False)`` without mutating ``case_fact`` or bumping versions.
    """
    existing_rows = conn.execute(
        text(
            """
            SELECT fact_id, fact_value, verify_status
            FROM case_fact
            WHERE case_id = :case_id
              AND (question_id = :question_id OR fact_key = :fact_key)
              AND verify_status != 'superseded'
            ORDER BY fact_id DESC
            """
        ),
        {"case_id": case_id, "question_id": question_id, "fact_key": fact_key},
    ).mappings().all()

    if existing_rows:
        latest = existing_rows[0]
        if dict(latest["fact_value"] or {}) == fact_value and str(latest["verify_status"]) == verify_status:
            return current_fact_version, False

    new_fv = bump_case_fact_version(
        conn,
        case_id=case_id,
        org_code=org_code,
        expected_fact_version=current_fact_version,
        new_status="confirming_facts",
    )
    if new_fv is None:
        raise RuntimeError(
            f"Optimistic lock failed while bumping case_id={case_id} from fact_version={current_fact_version}"
        )

    new_row = conn.execute(
        text(
            """
            INSERT INTO case_fact (
                case_id, question_id, fact_key, fact_value,
                source, verify_status, fact_version, evidence_id
            )
            VALUES (
                :case_id, :question_id, :fact_key, CAST(:fact_value AS JSONB),
                :source, :verify_status, :fact_version, :evidence_id
            )
            RETURNING fact_id
            """
        ),
        {
            "case_id": case_id,
            "question_id": question_id,
            "fact_key": fact_key,
            "fact_value": json.dumps(fact_value, ensure_ascii=False),
            "source": source,
            "verify_status": verify_status,
            "fact_version": new_fv,
            "evidence_id": evidence_id,
        },
    ).one()
    new_fact_id = int(new_row[0])

    if evidence_id is None and verify_status in {"confirmed", "unknown"}:
        bid = building_id
        if bid is None:
            bid = conn.execute(
                text("SELECT building_id FROM assessment_case WHERE case_id = :cid"),
                {"cid": case_id},
            ).scalar_one_or_none()
        ev_tok = ensure_case_fact_evidence_token(
            conn,
            org_code=org_code,
            case_id=case_id,
            building_id=int(bid) if bid is not None else None,
            fact_id=new_fact_id,
            fact_key=fact_key,
            fact_version=new_fv,
        )
        conn.execute(
            text("UPDATE case_fact SET evidence_id = :eid WHERE fact_id = :fid"),
            {"eid": ev_tok, "fid": new_fact_id},
        )

    if existing_rows:
        old_ids = [int(r["fact_id"]) for r in existing_rows]
        conn.execute(
            text(
                """
                UPDATE case_fact
                SET verify_status = 'superseded',
                    superseded_by = :new_fact_id
                WHERE fact_id = ANY(:old_ids)
                """
            ),
            {"new_fact_id": new_fact_id, "old_ids": old_ids},
        )

    conn.execute(
        text(
            """
            INSERT INTO case_event (case_id, from_status, to_status, actor, detail)
            VALUES (:case_id, :from_status, 'confirming_facts', :actor, CAST(:detail AS JSONB))
            """
        ),
        {
            "case_id": case_id,
            "from_status": from_status,
            "actor": actor,
            "detail": json.dumps(
                {
                    "event_type": "fact_bumped",
                    "action": "message_fact_bump",
                    "question_id": question_id,
                    "fact_value": fact_value,
                    "fact_version": new_fv,
                },
                ensure_ascii=False,
            ),
        },
    )
    return new_fv, True


def insert_confirmed_fact_for_version(
    conn: Connection,
    *,
    case_id: int,
    question_id: str,
    fact_key: str,
    fact_value: dict[str, Any],
    source: str,
    verify_status: str,
    fact_version: int,
    evidence_id: str | None = None,
    org_code: str | None = None,
    building_id: int | None = None,
) -> int:
    """Insert a fact at an already-bumped fact_version and supersede prior active facts."""
    if evidence_id is not None:
        raise ValueError("new fact evidence must be issued by the server")
    old_rows = conn.execute(
        text(
            """
            SELECT fact_id
            FROM case_fact
            WHERE case_id = :case_id
              AND (question_id = :question_id OR fact_key = :fact_key)
              AND verify_status != 'superseded'
            """
        ),
        {"case_id": case_id, "question_id": question_id, "fact_key": fact_key},
    ).fetchall()
    new_row = conn.execute(
        text(
            """
            INSERT INTO case_fact (
                case_id, question_id, fact_key, fact_value,
                source, verify_status, fact_version, evidence_id
            )
            VALUES (
                :case_id, :question_id, :fact_key, CAST(:fact_value AS JSONB),
                :source, :verify_status, :fact_version, :evidence_id
            )
            RETURNING fact_id
            """
        ),
        {
            "case_id": case_id,
            "question_id": question_id,
            "fact_key": fact_key,
            "fact_value": json.dumps(fact_value, ensure_ascii=False),
            "source": source,
            "verify_status": verify_status,
            "fact_version": fact_version,
            "evidence_id": evidence_id,
        },
    ).one()
    new_fact_id = int(new_row[0])

    if evidence_id is None and verify_status in {"confirmed", "unknown"}:
        resolved_org = org_code
        resolved_bid = building_id
        if resolved_org is None:
            case_info = conn.execute(
                text("SELECT org_code, building_id FROM assessment_case WHERE case_id = :cid"),
                {"cid": case_id},
            ).mappings().first()
            if case_info is not None:
                resolved_org = str(case_info["org_code"])
                if resolved_bid is None:
                    resolved_bid = case_info["building_id"]
        if resolved_org:
            ev_tok = ensure_case_fact_evidence_token(
                conn,
                org_code=resolved_org,
                case_id=case_id,
                building_id=int(resolved_bid) if resolved_bid is not None else None,
                fact_id=new_fact_id,
                fact_key=fact_key,
                fact_version=fact_version,
            )
            conn.execute(
                text("UPDATE case_fact SET evidence_id = :eid WHERE fact_id = :fid"),
                {"eid": ev_tok, "fid": new_fact_id},
            )

    if old_rows:
        old_ids = [int(r[0]) for r in old_rows]
        conn.execute(
            text(
                """
                UPDATE case_fact
                SET verify_status = 'superseded',
                    superseded_by = :new_fact_id
                WHERE fact_id = ANY(:old_ids)
                """
            ),
            {"new_fact_id": new_fact_id, "old_ids": old_ids},
        )
    return new_fact_id


def bump_case_fact_version(
    conn: Connection,
    *,
    case_id: int,
    org_code: str,
    expected_fact_version: int,
    new_status: str = "confirming_facts",
) -> int | None:
    """Optimistic lock update on assessment_case.fact_version."""
    params: dict[str, Any] = {
        "case_id": case_id,
        "expected_fact_version": expected_fact_version,
        "new_status": new_status,
    }
    org_sql = ""
    if not is_all_org_access(org_code):
        org_sql = " AND org_code = :org_code"
        params["org_code"] = org_code
    row = conn.execute(
        text(
            f"""
            UPDATE assessment_case
            SET fact_version = fact_version + 1,
                status = :new_status,
                updated_at = now()
            WHERE case_id = :case_id
              {org_sql}
              AND fact_version = :expected_fact_version
            RETURNING fact_version
            """
        ),
        params,
    ).first()
    return int(row[0]) if row is not None else None


def bind_case_building(
    conn: Connection,
    *,
    case_id: int,
    org_code: str,
    building_id: int,
) -> None:
    """Bind a building_id onto a previously unbound assessment_case."""
    params: dict[str, Any] = {"case_id": case_id, "building_id": building_id}
    org_sql = ""
    if not is_all_org_access(org_code):
        org_sql = " AND org_code = :org_code"
        params["org_code"] = org_code
    conn.execute(
        text(
            f"""
            UPDATE assessment_case
            SET building_id = :building_id,
                updated_at = now()
            WHERE case_id = :case_id
              {org_sql}
              AND building_id IS NULL
            """
        ),
        params,
    )


def update_case_tracks_and_editions(
    conn: Connection,
    *,
    case_id: int,
    org_code: str,
    tracks: list[str],
    selected_editions: list[dict[str, Any]],
) -> None:
    """Update assessment_case tracks and selected_editions when purpose is clarified."""
    params: dict[str, Any] = {
        "case_id": case_id,
        "tracks": tracks,
        "selected_editions": json.dumps(selected_editions, ensure_ascii=False),
    }
    org_sql = ""
    if not is_all_org_access(org_code):
        org_sql = " AND org_code = :org_code"
        params["org_code"] = org_code
    conn.execute(
        text(
            f"""
            UPDATE assessment_case
            SET tracks = :tracks,
                selected_editions = CAST(:selected_editions AS JSONB),
                updated_at = now()
            WHERE case_id = :case_id
              {org_sql}
            """
        ),
        params,
    )


def update_case_status(
    conn: Connection,
    *,
    case_id: int,
    from_status: str | None,
    to_status: str,
    actor: str,
    detail: dict[str, Any] | None = None,
) -> None:
    """Update assessment_case status and append an audit row to case_event."""
    conn.execute(
        text(
            """
            UPDATE assessment_case
            SET status = :to_status,
                updated_at = now()
            WHERE case_id = :case_id
            """
        ),
        {"case_id": case_id, "to_status": to_status},
    )
    if from_status != to_status:
        conn.execute(
            text(
                """
                INSERT INTO case_event (case_id, from_status, to_status, actor, detail)
                VALUES (:case_id, :from_status, :to_status, :actor, CAST(:detail AS JSONB))
                """
            ),
            {
                "case_id": case_id,
                "from_status": from_status,
                "to_status": to_status,
                "actor": actor,
                "detail": json.dumps(detail or {}, ensure_ascii=False),
            },
        )


def list_messages(conn: Connection, *, conversation_id: int) -> list[dict[str, Any]]:
    """Return ordered messages for a conversation."""
    rows = conn.execute(
        text(
            """
            SELECT message_id, client_msg_id, role, intent, content, created_at
            FROM message
            WHERE conversation_id = :conversation_id
            ORDER BY message_id ASC
            """
        ),
        {"conversation_id": conversation_id},
    ).mappings().all()
    return [dict(r) for r in rows]


def get_latest_turn_snapshot(conn: Connection, *, case_id: int) -> dict[str, Any] | None:
    """Return the latest turn_snapshot for a case."""
    row = conn.execute(
        text(
            """
            SELECT turn_id, conversation_id, message_id, case_id, publish_id,
                   fact_version, evidence_ids, response_json, created_at
            FROM turn_snapshot
            WHERE case_id = :case_id
            ORDER BY turn_id DESC
            LIMIT 1
            """
        ),
        {"case_id": case_id},
    ).mappings().first()
    return dict(row) if row is not None else None


def get_turn_snapshot_for_case(
    conn: Connection,
    *,
    turn_id: int,
    case_id: int,
) -> dict[str, Any] | None:
    """Return a specific turn_snapshot belonging to case_id."""
    row = conn.execute(
        text(
            """
            SELECT turn_id, conversation_id, message_id, case_id, publish_id,
                   fact_version, evidence_ids, response_json, created_at
            FROM turn_snapshot
            WHERE turn_id = :turn_id
              AND case_id = :case_id
            LIMIT 1
            """
        ),
        {"turn_id": turn_id, "case_id": case_id},
    ).mappings().first()
    return dict(row) if row is not None else None


def set_pending_building_clarification(
    conn: Connection,
    *,
    case_id: int,
    clarification: dict[str, Any] | None,
) -> None:
    """Persist or clear pending_building_clarification JSONB on assessment_case."""
    conn.execute(
        text(
            """
            UPDATE assessment_case
            SET pending_building_clarification = CAST(:clarification AS JSONB),
                updated_at = now()
            WHERE case_id = :case_id
            """
        ),
        {
            "case_id": case_id,
            "clarification": json.dumps(clarification, ensure_ascii=False)
            if clarification is not None
            else None,
        },
    )


def insert_case_event(
    conn: Connection,
    *,
    case_id: int,
    from_status: str | None,
    to_status: str,
    actor: str,
    detail: dict[str, Any] | None = None,
) -> int:
    """Serialize same-case event allocation until commit to preserve SSE order."""
    conn.execute(
        text("SELECT case_id FROM assessment_case WHERE case_id=:case_id FOR UPDATE"),
        {"case_id": case_id},
    ).one()
    row = conn.execute(
        text(
            """
            INSERT INTO case_event (case_id, from_status, to_status, actor, detail)
            VALUES (:case_id, :from_status, :to_status, :actor, CAST(:detail AS JSONB))
            RETURNING event_id
            """
        ),
        {
            "case_id": case_id,
            "from_status": from_status,
            "to_status": to_status,
            "actor": actor,
            "detail": json.dumps(detail or {}, ensure_ascii=False),
        },
    ).one()
    return int(row[0])


def list_recent_messages(
    conn: Connection,
    *,
    conversation_id: int,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Return the latest ``limit`` messages in chronological order."""
    rows = conn.execute(
        text(
            """
            SELECT message_id, client_msg_id, role, intent, content, created_at
            FROM (
                SELECT message_id, client_msg_id, role, intent, content, created_at
                FROM message
                WHERE conversation_id = :conversation_id
                ORDER BY message_id DESC
                LIMIT :limit
            ) sub
            ORDER BY message_id ASC
            """
        ),
        {"conversation_id": conversation_id, "limit": max(1, int(limit))},
    ).mappings().all()
    return [dict(r) for r in rows]


def verify_user_and_case_access(
    conn: Connection,
    *,
    user_id: int,
    org_code: str,
    case_id: int,
) -> bool:
    """Verify active user membership and org-scoped access to case_id."""
    if is_all_org_access(org_code):
        row = conn.execute(
            text(
                """
                SELECT 1
                FROM users u
                JOIN assessment_case ac ON ac.case_id = :case_id
                WHERE u.user_id = :user_id
                  AND u.org_code = :org_code
                  AND u.active = true
                LIMIT 1
                """
            ),
            {"user_id": user_id, "org_code": org_code, "case_id": case_id},
        ).first()
        return row is not None
    row = conn.execute(
        text(
            """
            SELECT 1
            FROM users u
            JOIN assessment_case ac ON ac.org_code = u.org_code
            WHERE u.user_id = :user_id
              AND u.org_code = :org_code
              AND u.active = true
              AND ac.case_id = :case_id
            LIMIT 1
            """
        ),
        {"user_id": user_id, "org_code": org_code, "case_id": case_id},
    ).first()
    return row is not None


def list_case_events_since(
    conn: Connection,
    *,
    case_id: int,
    after_event_id: int,
    limit: int = 100,
) -> tuple[list[dict[str, Any]], int | None, int | None]:
    """Read committed case_event rows strictly scoped to case_id with min/max bounds."""
    bounds = conn.execute(
        text(
            """
            SELECT MIN(event_id) AS min_id, MAX(event_id) AS max_id
            FROM case_event
            WHERE case_id = :case_id
            """
        ),
        {"case_id": case_id},
    ).mappings().one()
    min_id = int(bounds["min_id"]) if bounds["min_id"] is not None else None
    max_id = int(bounds["max_id"]) if bounds["max_id"] is not None else None

    rows = conn.execute(
        text(
            """
            SELECT event_id, case_id, from_status, to_status, actor, detail, created_at
            FROM case_event
            WHERE case_id = :case_id
              AND event_id > :after_event_id
            ORDER BY event_id ASC
            LIMIT :limit
            """
        ),
        {
            "case_id": case_id,
            "after_event_id": int(after_event_id),
            "limit": max(1, int(limit)),
        },
    ).mappings().all()
    return [dict(r) for r in rows], min_id, max_id


def get_published_backtest_for_track(
    conn: Connection,
    *,
    track: str,
    publish_id: int | None,
) -> dict[str, Any] | None:
    """Return a published backtest_run matching track and pinned publish_id, if any."""
    if publish_id is None:
        return None
    row = conn.execute(
        text(
            """
            SELECT
                br.backtest_run_id,
                br.index_version,
                br.track,
                br.run_key,
                br.split,
                br.params,
                br.metrics,
                br.status,
                br.created_at
            FROM backtest_run br
            JOIN wave03_index wi ON wi.index_version = br.index_version
            WHERE br.track = :track
              AND br.status = 'published'
              AND wi.publish_id = :publish_id
            ORDER BY br.backtest_run_id DESC
            LIMIT 1
            """
        ),
        {"track": track, "publish_id": int(publish_id)},
    ).mappings().first()
    return dict(row) if row is not None else None


def get_inference_results_for_case_version(
    conn: Connection,
    *,
    case_id: int,
    fact_version: int,
) -> list[dict[str, Any]]:
    """Return formal inference_result rows strictly matching (case_id, fact_version)."""
    rows = conn.execute(
        text(
            """
            SELECT
                ir.id,
                ir.case_id,
                ir.fact_version,
                ir.track,
                ir.edition_era,
                ir.backtest_run_id,
                ir.outcome,
                ir.tendency_grade,
                ir.distribution,
                ir.n_eff,
                ir.neighbors,
                ir.params,
                ir.created_at,
                br.metrics AS backtest_metrics,
                br.status AS backtest_status
            FROM inference_result ir
            JOIN backtest_run br ON br.backtest_run_id = ir.backtest_run_id
            WHERE ir.case_id = :case_id
              AND ir.fact_version = :fact_version
              AND br.status = 'published'
            ORDER BY ir.id DESC
            """
        ),
        {"case_id": case_id, "fact_version": fact_version},
    ).mappings().all()
    return [dict(r) for r in rows]


def get_diagnostics_for_case_version(
    conn: Connection,
    *,
    case_id: int,
    fact_version: int,
) -> list[dict[str, Any]]:
    """Return immutable case_inference_diagnostic rows for (case_id, fact_version)."""
    rows = conn.execute(
        text(
            """
            SELECT
                diagnostic_id,
                case_id,
                fact_version,
                track,
                publish_id,
                rule_version,
                evidence_refs,
                mode,
                reason_code,
                payload,
                created_at
            FROM case_inference_diagnostic
            WHERE case_id = :case_id
              AND fact_version = :fact_version
            ORDER BY diagnostic_id ASC
            """
        ),
        {"case_id": case_id, "fact_version": fact_version},
    ).mappings().all()
    return [dict(r) for r in rows]


def upsert_case_inference_diagnostic(
    conn: Connection,
    *,
    case_id: int,
    fact_version: int,
    track: str,
    publish_id: int | None,
    rule_version: str,
    evidence_refs: list[str],
    mode: str,
    reason_code: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Idempotently persist an immutable terminal diagnostic per (case_id, fact_version, track)."""
    conn.execute(
        text(
            """
            INSERT INTO case_inference_diagnostic (
                case_id, fact_version, track, publish_id,
                rule_version, evidence_refs, mode, reason_code, payload
            )
            VALUES (
                :case_id, :fact_version, :track, :publish_id,
                :rule_version, CAST(:evidence_refs AS JSONB), :mode, :reason_code, CAST(:payload AS JSONB)
            )
            ON CONFLICT (case_id, fact_version, track) DO NOTHING
            """
        ),
        {
            "case_id": case_id,
            "fact_version": fact_version,
            "track": track,
            "publish_id": publish_id,
            "rule_version": rule_version,
            "evidence_refs": json.dumps(list(evidence_refs), ensure_ascii=False),
            "mode": mode,
            "reason_code": reason_code,
            "payload": json.dumps(payload, ensure_ascii=False),
        },
    )
    row = conn.execute(
        text(
            """
            SELECT
                diagnostic_id, case_id, fact_version, track, publish_id,
                rule_version, evidence_refs, mode, reason_code, payload, created_at
            FROM case_inference_diagnostic
            WHERE case_id = :case_id
              AND fact_version = :fact_version
              AND track = :track
            LIMIT 1
            """
        ),
        {"case_id": case_id, "fact_version": fact_version, "track": track},
    ).mappings().one()
    return dict(row)


def insert_formal_inference_result(
    conn: Connection,
    *,
    case_id: int,
    fact_version: int,
    track: str,
    edition_era: str | None,
    backtest_run_id: int,
    outcome: str,
    tendency_grade: str | None,
    distribution: dict[str, float],
    n_eff: float,
    neighbors: list[dict[str, Any]],
    params: dict[str, Any],
) -> dict[str, Any]:
    """Idempotently persist a formal inference_result tied to a published backtest_run."""
    conn.execute(
        text(
            """
            INSERT INTO inference_result (
                case_id, fact_version, track, edition_era, backtest_run_id,
                outcome, tendency_grade, distribution, n_eff, neighbors, params
            )
            VALUES (
                :case_id, :fact_version, :track, :edition_era, :backtest_run_id,
                :outcome, :tendency_grade, CAST(:distribution AS JSONB), :n_eff,
                CAST(:neighbors AS JSONB), CAST(:params AS JSONB)
            )
            ON CONFLICT (case_id, fact_version, track, backtest_run_id) DO NOTHING
            """
        ),
        {
            "case_id": case_id,
            "fact_version": fact_version,
            "track": track,
            "edition_era": edition_era,
            "backtest_run_id": backtest_run_id,
            "outcome": outcome,
            "tendency_grade": tendency_grade,
            "distribution": json.dumps(distribution, ensure_ascii=False),
            "n_eff": n_eff,
            "neighbors": json.dumps(neighbors, ensure_ascii=False),
            "params": json.dumps(params, ensure_ascii=False),
        },
    )
    row = conn.execute(
        text(
            """
            SELECT
                ir.id, ir.case_id, ir.fact_version, ir.track, ir.edition_era,
                ir.backtest_run_id, ir.outcome, ir.tendency_grade,
                ir.distribution, ir.n_eff, ir.neighbors, ir.params, ir.created_at,
                br.metrics AS backtest_metrics
            FROM inference_result ir
            JOIN backtest_run br ON br.backtest_run_id = ir.backtest_run_id
            WHERE ir.case_id = :case_id
              AND ir.fact_version = :fact_version
              AND ir.track = :track
              AND ir.backtest_run_id = :backtest_run_id
            LIMIT 1
            """
        ),
        {
            "case_id": case_id,
            "fact_version": fact_version,
            "track": track,
            "backtest_run_id": backtest_run_id,
        },
    ).mappings().one()
    return dict(row)


def list_crosscheck_runs_for_case_version(
    conn: Connection,
    *,
    case_id: int,
    fact_version: int,
) -> list[dict[str, Any]]:
    """Return sanitized ai_crosscheck_run rows strictly matching (case_id, fact_version)."""
    rows = conn.execute(
        text(
            """
            SELECT
                run_id,
                case_id,
                track,
                publish_id,
                fact_version,
                input_scope,
                auth_ref,
                policy_version,
                outbound_audit_id,
                bundle_sha256,
                model_a,
                prompt_version_a,
                finish_reason_a,
                model_b,
                prompt_version_b,
                finish_reason_b,
                comparisons,
                summary,
                status,
                created_at
            FROM ai_crosscheck_run
            WHERE case_id = :case_id
              AND fact_version = :fact_version
            ORDER BY track ASC, run_id DESC
            """
        ),
        {"case_id": case_id, "fact_version": fact_version},
    ).mappings().all()
    latest_by_track: list[dict[str, Any]] = []
    seen_tracks: set[str] = set()
    for r in rows:
        t = str(r["track"])
        if t not in seen_tracks:
            seen_tracks.add(t)
            latest_by_track.append(dict(r))
    return latest_by_track


def list_authorized_neighbor_chunks(
    conn: Connection,
    *,
    org_code: str,
    publish_id: int | None,
    exclude_building_id: int | None,
    track: str,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """Query authorized neighbor kb_chunk rows (strictly excluding current building)."""
    if publish_id is None:
        return []
    params: dict[str, Any] = {
        "publish_id": int(publish_id),
        "track": track,
        "limit": max(1, int(limit)),
    }
    org_sql = ""
    if not is_all_org_access(org_code):
        org_sql = " AND kc.org_code = :org_code"
        params["org_code"] = org_code
    excl_sql = ""
    if exclude_building_id is not None:
        excl_sql = " AND kc.building_id <> :exclude_building_id"
        params["exclude_building_id"] = int(exclude_building_id)

    rows = conn.execute(
        text(
            f"""
            SELECT DISTINCT ON (kc.building_id)
                kc.chunk_id,
                kc.publish_id,
                kc.track,
                kc.building_id,
                kc.inspection_id,
                kc.detection_date,
                kc.edition_era,
                kc.structure_type,
                kc.build_year,
                kc.floors_count,
                kc.defect_tags,
                kc.content,
                pts.grade_code,
                pts.mapping_status
            FROM kb_chunk kc
            JOIN wave03_index wi
              ON wi.index_version = kc.index_version
             AND wi.publish_id = kc.publish_id
            LEFT JOIN published_timeline_snapshot pts
              ON pts.publish_id = kc.publish_id
             AND pts.building_id = kc.building_id
             AND pts.track = kc.track
             AND pts.inspection_id = kc.inspection_id
            WHERE kc.corpus = 'case'
              AND kc.active = true
              AND kc.publish_id = :publish_id
              AND kc.track = :track
              AND wi.status = 'ready'
              {org_sql}
              {excl_sql}
            ORDER BY kc.building_id, (kc.view = 'summary') DESC, kc.detection_date DESC NULLS LAST, kc.chunk_id ASC
            LIMIT :limit
            """
        ),
        params,
    ).mappings().all()
    return [dict(r) for r in rows]

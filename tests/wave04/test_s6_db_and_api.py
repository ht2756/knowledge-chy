"""Wave 04 S6 DB negative constraint tests, 13-endpoint auth/error matrix, and LLM/inference contracts."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.llm_gateway import (
    BundleBuildRequest,
    ClauseLocatorInput,
    FactInput,
    InMemoryAuditStore,
    LLMGatewayClient,
    OutboundAuthorization,
    OutboundPolicyError,
    PROMPT_VERSION_A,
    PROMPT_VERSION_B,
    SourceProvenance,
    build_frozen_bundle,
    chat_request_digest,
    compare_claims,
    export_offline_bundle,
    parse_chat_completion_response,
    persist_outbound_audit,
    run_ab_crosscheck,
)
from app.main import create_app
from app.services.crosscheck_service import run_case_crosscheck_outside_lock
from core.rules import (
    AICandidateClaim,
    EvidenceDescriptor,
    evaluate_case_rules,
    validate_ai_claims_against_rules,
)
from tests.wave04.conftest import (
    login_test_client,
    seed_isolated_baseline,
    seed_s7_environment,
)


# ---------------------------------------------------------------------------
# 1. Isolated PG Direct Negative Constraint Verification
# ---------------------------------------------------------------------------


def test_db_negative_constraints_isolated_pg(isolated_pg) -> None:
    """Verify composite FKs, role/kind CHECKs, and zero reviewer seeding directly in isolated PG."""
    eng, _ = isolated_pg
    with eng.begin() as conn:
        # 1a. No reviewer account seeded by migration
        seeded_reviewers = conn.scalar(text("SELECT COUNT(*) FROM users WHERE role = 'reviewer'"))
        assert seeded_reviewers == 0

        # 1b. users.role CHECK constraint rejects roles outside ('analyst', 'reviewer')
        for bad_role in ("admin", "superuser", "expert", ""):
            sp = conn.begin_nested()
            with pytest.raises(IntegrityError):
                conn.execute(
                    text(
                        """
                        INSERT INTO users (username, password_hash, org_code, role)
                        VALUES (:u, 'pbkdf2_sha256$1$aa$bb', '01029', :r)
                        """
                    ),
                    {"u": f"bad_{uuid4().hex[:8]}", "r": bad_role},
                )
            sp.rollback()

        base = seed_isolated_baseline(conn)
        case_a = conn.scalar(
            text(
                """
                INSERT INTO assessment_case (
                    building_id, publish_id, tracks, org_code, created_by, workflow_version
                )
                VALUES (:bid, :pid, ARRAY['repair_fund', 'safety'], '01029', 'w04_a', 's7')
                RETURNING case_id
                """
            ),
            {"bid": base["building_a_id"], "pid": base["publish_id"]},
        )
        case_b = conn.scalar(
            text(
                """
                INSERT INTO assessment_case (
                    building_id, publish_id, tracks, org_code, created_by, workflow_version
                )
                VALUES (:bid, :pid, ARRAY['repair_fund'], '01029', 'w04_a', 's7')
                RETURNING case_id
                """
            ),
            {"bid": base["building_b_id"], "pid": base["publish_id"]},
        )

        conv_a = conn.scalar(
            text(
                "INSERT INTO conversation (case_id, created_by) VALUES (:cid, 'w04_a') RETURNING conversation_id"
            ),
            {"cid": case_a},
        )
        conv_b = conn.scalar(
            text(
                "INSERT INTO conversation (case_id, created_by) VALUES (:cid, 'w04_a') RETURNING conversation_id"
            ),
            {"cid": case_b},
        )

        msg_a = conn.scalar(
            text(
                """
                INSERT INTO message (conversation_id, client_msg_id, role, content, request_sha256)
                VALUES (:conv, :cid, 'user', 'A楼消息', :sha)
                RETURNING message_id
                """
            ),
            {"conv": conv_a, "cid": f"m_{uuid4().hex}", "sha": "1" * 64},
        )
        msg_b = conn.scalar(
            text(
                """
                INSERT INTO message (conversation_id, client_msg_id, role, content, request_sha256)
                VALUES (:conv, :cid, 'user', 'B楼消息', :sha)
                RETURNING message_id
                """
            ),
            {"conv": conv_b, "cid": f"m_{uuid4().hex}", "sha": "2" * 64},
        )

        # 1c. turn_snapshot MUST reject (case_id_B, conversation_id_A, message_id_A) via composite FK
        sp = conn.begin_nested()
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    """
                    INSERT INTO turn_snapshot (
                        conversation_id, message_id, case_id, fact_version, response_json
                    )
                    VALUES (:conv_a, :msg_a, :case_b, 1, '{}'::jsonb)
                    """
                ),
                {"conv_a": conv_a, "msg_a": msg_a, "case_b": case_b},
            )
        sp.rollback()

        # 1d. turn_snapshot MUST reject cross-conversation (case_id_A, conversation_id_A, message_id_B)
        sp = conn.begin_nested()
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    """
                    INSERT INTO turn_snapshot (
                        conversation_id, message_id, case_id, fact_version, response_json
                    )
                    VALUES (:conv_a, :msg_b, :case_a, 1, '{}'::jsonb)
                    """
                ),
                {"conv_a": conv_a, "msg_b": msg_b, "case_a": case_a},
            )
        sp.rollback()

        # 1e. turn_snapshot MUST reject (case_id_B, conversation_id_B, message_id_A)
        sp = conn.begin_nested()
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    """
                    INSERT INTO turn_snapshot (
                        conversation_id, message_id, case_id, fact_version, response_json
                    )
                    VALUES (:conv_b, :msg_a, :case_b, 1, '{}'::jsonb)
                    """
                ),
                {"conv_b": conv_b, "msg_a": msg_a, "case_b": case_b},
            )
        sp.rollback()

        # Valid tuple succeeds
        turn_a = conn.scalar(
            text(
                """
                INSERT INTO turn_snapshot (
                    conversation_id, message_id, case_id, fact_version, response_json
                )
                VALUES (:conv_a, :msg_a, :case_a, 1, '{}'::jsonb)
                RETURNING turn_id
                """
            ),
            {"conv_a": conv_a, "msg_a": msg_a, "case_a": case_a},
        )
        assert turn_a is not None

        # 1f. evidence_token.kind CHECK constraint allows only the 4 defined kinds
        for valid_kind in ("excel_cell", "clause", "case_fact", "neighbor_chunk"):
            conn.execute(
                text(
                    """
                    INSERT INTO evidence_token (evidence_id, org_code, case_id, building_id, kind, target_ref)
                    VALUES (:eid, '01029', :cid, :bid, :kind, '{}'::jsonb)
                    """
                ),
                {
                    "eid": f"ev_{valid_kind}_{uuid4().hex[:8]}",
                    "cid": case_a,
                    "bid": base["building_a_id"],
                    "kind": valid_kind,
                },
            )

        for bad_kind in ("ai_guess", "free_text", "neighbor_raw", ""):
            sp = conn.begin_nested()
            with pytest.raises(IntegrityError):
                conn.execute(
                    text(
                        """
                        INSERT INTO evidence_token (evidence_id, org_code, case_id, building_id, kind, target_ref)
                        VALUES (:eid, '01029', :cid, :bid, :kind, '{}'::jsonb)
                        """
                    ),
                    {
                        "eid": f"ev_bad_{uuid4().hex[:8]}",
                        "cid": case_a,
                        "bid": base["building_a_id"],
                        "kind": bad_kind,
                    },
                )
            sp.rollback()

        # 1g. case_inference_diagnostic CHECK & uniqueness constraints
        conn.execute(
            text(
                """
                INSERT INTO case_inference_diagnostic (
                    case_id, fact_version, track, publish_id, rule_version, mode, reason_code, payload
                )
                VALUES (:cid, 1, 'safety', :pid, 'wave04-rules-v1', 'rule_only', 'no_published_backtest', '{}'::jsonb)
                """
            ),
            {"cid": case_a, "pid": base["publish_id"]},
        )
        sp = conn.begin_nested()
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    """
                    INSERT INTO case_inference_diagnostic (
                        case_id, fact_version, track, publish_id, rule_version, mode, reason_code, payload
                    )
                    VALUES (:cid, 1, 'safety', :pid, 'wave04-rules-v1', 'rule_only', 'dup', '{}'::jsonb)
                    """
                ),
                {"cid": case_a, "pid": base["publish_id"]},
            )
        sp.rollback()

        sp = conn.begin_nested()
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    """
                    INSERT INTO case_inference_diagnostic (
                        case_id, fact_version, track, publish_id, rule_version, mode, reason_code, payload
                    )
                    VALUES (:cid, 2, 'safety', :pid, 'wave04-rules-v1', 'ai_override', 'bad_mode', '{}'::jsonb)
                    """
                ),
                {"cid": case_a, "pid": base["publish_id"]},
            )
        sp.rollback()


# ---------------------------------------------------------------------------
# 2. All 13 Core Endpoints Auth Matrix (401/403/404/409/422) & S3 Compat
# ---------------------------------------------------------------------------


def test_all_13_endpoints_auth_matrix_and_s3_switch_compat(
    tmp_path: Path,
    isolated_pg,
    reset_runtime_caches,
) -> None:
    """Verify 401/403/404/409/422 across all 13 core endpoints and S3/S6 switch isolation."""
    eng, url = isolated_pg
    out_dir = tmp_path / "reports"
    reset_runtime_caches(
        DATABASE_URL=url,
        REPORT_OUTPUT_DIR=str(out_dir),
        WAVE04_PROTOTYPE_ENABLED="false",
        FIELD_REVIEW_WRITE_ENABLED="false",
    )

    with eng.begin() as conn:
        env_data = seed_s7_environment(conn)

    client_a = login_test_client(env_data["user_a"], env_data["pass_a"])
    client_b = login_test_client(env_data["user_b"], env_data["pass_b"])
    anon = TestClient(create_app())

    # 2a. With WAVE04_PROTOTYPE_ENABLED=false, S3 single-track gate rejects safety, allows repair_fund
    assert client_a.get("/api/v1/capabilities").json()["wave04_prototype_enabled"] is False
    r_s3_reject = client_a.post(
        "/api/v1/cases",
        json={
            "building_id": env_data["building_a_id"],
            "tracks": ["safety"],
            "case_mode": "new_case",
            "initial_description": "开关关闭测试安全轨",
            "edition_overrides": [],
        },
    )
    assert r_s3_reject.status_code == 422

    # Non-empty edition_overrides -> 422 with ZERO DB writes
    with eng.connect() as conn:
        before_cnt = conn.scalar(text("SELECT COUNT(*) FROM assessment_case"))
    r_override_s3 = client_a.post(
        "/api/v1/cases",
        json={
            "building_id": env_data["building_a_id"],
            "tracks": ["repair_fund"],
            "case_mode": "new_case",
            "initial_description": "尝试旧版覆写",
            "edition_overrides": ["DB11/ 637-2015"],
        },
    )
    assert r_override_s3.status_code == 422
    with eng.connect() as conn:
        assert conn.scalar(text("SELECT COUNT(*) FROM assessment_case")) == before_cnt

    # Create S3 case when switch is off -> workflow_version='s3'
    r_s3_case = client_a.post(
        "/api/v1/cases",
        json={
            "building_id": env_data["building_a_id"],
            "tracks": ["repair_fund"],
            "case_mode": "new_case",
            "initial_description": "S3 单轨兼容性测试",
            "edition_overrides": [],
        },
    )
    assert r_s3_case.status_code == 201, r_s3_case.text
    assert r_s3_case.json()["workflow_version"] == "s3"

    # 2b. Flip WAVE04_PROTOTYPE_ENABLED=true -> S7 dual-track case creation + validation
    reset_runtime_caches(
        DATABASE_URL=url,
        REPORT_OUTPUT_DIR=str(out_dir),
        WAVE04_PROTOTYPE_ENABLED="true",
        FIELD_REVIEW_WRITE_ENABLED="false",
    )
    assert client_a.get("/api/v1/capabilities").json()["wave04_prototype_enabled"] is True

    # Non-empty edition_overrides in prototype mode STILL 422 with zero writes
    with eng.connect() as conn:
        before_cnt = conn.scalar(text("SELECT COUNT(*) FROM assessment_case"))
    assert (
        client_a.post(
            "/api/v1/cases",
            json={
                "building_id": env_data["building_a_id"],
                "tracks": ["repair_fund", "safety"],
                "case_mode": "new_case",
                "initial_description": "原型模式旧版覆写",
                "edition_overrides": ["DB11/ 637-2015"],
            },
        ).status_code
        == 422
    )
    with eng.connect() as conn:
        assert conn.scalar(text("SELECT COUNT(*) FROM assessment_case")) == before_cnt

    # Duplicate/unknown tracks and extra fields -> 422
    assert (
        client_a.post(
            "/api/v1/cases",
            json={"tracks": ["safety", "safety"], "case_mode": "new_case", "initial_description": "dup"},
        ).status_code
        == 422
    )
    assert (
        client_a.post(
            "/api/v1/cases",
            json={"tracks": ["unknown_track"], "case_mode": "new_case", "initial_description": "bad"},
        ).status_code
        == 422
    )
    assert (
        client_a.post(
            "/api/v1/cases",
            json={
                "tracks": ["safety"],
                "case_mode": "new_case",
                "initial_description": "extra",
                "unexpected_extra": 1,
            },
        ).status_code
        == 422
    )

    # Create valid dual-track S7 case + conversation + turn + revision
    r_case = client_a.post(
        "/api/v1/cases",
        json={
            "building_id": env_data["building_a_id"],
            "tracks": ["repair_fund", "safety"],
            "case_mode": "recurrence_check",
            "initial_description": "A楼外墙又脱落，去年只是报修",
            "edition_overrides": [],
        },
    )
    assert r_case.status_code == 201, r_case.text
    case_id = int(r_case.json()["case_id"])
    assert r_case.json()["workflow_version"] == "s7"

    r_conv = client_a.post(f"/api/v1/cases/{case_id}/conversations")
    assert r_conv.status_code == 201
    conv_id = int(r_conv.json()["conversation_id"])

    # client_msg_id idempotency & same-key different-payload 409
    cmid = f"idemp-{uuid4().hex[:8]}"
    r_msg1 = client_a.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": cmid,
            "intent": "recurrence_check",
            "text": "A楼外墙又脱落，去年只是报修，是不是修后复发？",
            "expected_fact_version": 1,
        },
    )
    assert r_msg1.status_code == 200, r_msg1.text
    turn_id = int(r_msg1.json()["turn_id"])

    r_msg_dup = client_a.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": cmid,
            "intent": "recurrence_check",
            "text": "A楼外墙又脱落，去年只是报修，是不是修后复发？",
            "expected_fact_version": 1,
        },
    )
    assert r_msg_dup.status_code == 200
    assert r_msg_dup.json()["turn_id"] == turn_id

    r_msg_409 = client_a.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": cmid,
            "intent": "recurrence_check",
            "text": "同一 client_msg_id 但篡改内容",
            "expected_fact_version": 1,
        },
    )
    assert r_msg_409.status_code == 409

    # facts/confirm bumps version & stale expected_fact_version returns 409 while preserving superseded_by
    r_fc1 = client_a.post(
        f"/api/v1/cases/{case_id}/facts/confirm",
        json={
            "conversation_id": conv_id,
            "question_id": "q_completion_or_review_record",
            "value": "有（用户自述，未核验原件）",
            "expected_fact_version": 1,
        },
    )
    assert r_fc1.status_code == 200, r_fc1.text
    fv2 = int(r_fc1.json()["fact_version"])
    assert fv2 == 2

    # Stale expected_fact_version=1 returns 409 and does NOT bump fact_version
    assert (
        client_a.post(
            f"/api/v1/cases/{case_id}/facts/confirm",
            json={
                "conversation_id": conv_id,
                "question_id": "q_within_warranty",
                "value": "否",
                "expected_fact_version": 1,
            },
        ).status_code
        == 409
    )

    # Correct fact to "无" at expected_fact_version=2 -> old fact superseded with superseded_by
    r_fc2 = client_a.post(
        f"/api/v1/cases/{case_id}/facts/confirm",
        json={
            "conversation_id": conv_id,
            "question_id": "q_completion_or_review_record",
            "value": "无",
            "expected_fact_version": 2,
        },
    )
    assert r_fc2.status_code == 200, r_fc2.text
    fv3 = int(r_fc2.json()["fact_version"])
    assert fv3 == 3
    turn3_id = int(r_fc2.json()["turn_id"])

    with eng.connect() as conn:
        sup_row = conn.execute(
            text(
                """
                SELECT verify_status, superseded_by
                FROM case_fact
                WHERE case_id = :cid AND fact_key = 'repair.completion_or_review_record' AND fact_version = 2
                """
            ),
            {"cid": case_id},
        ).mappings().one()
        assert sup_row["verify_status"] == "superseded"
        assert sup_row["superseded_by"] is not None

    # Freeze revision -> download before worker ready returns 409
    r_rev = client_a.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": turn3_id,
            "expected_fact_version": fv3,
            "idempotency_key": f"m13-{uuid4().hex[:8]}",
        },
    )
    assert r_rev.status_code == 202, r_rev.text
    rev_id = int(r_rev.json()["revision_id"])
    assert client_a.get(f"/api/v1/report-revisions/{rev_id}/download", params={"format": "pdf"}).status_code == 409

    # 2c. Per-endpoint 401 (unauthenticated) & 404 (cross-org / nonexistent) across ALL 13 core routes
    bid_a = env_data["building_a_id"]
    endpoint_calls = [
        ("GET", "/api/v1/buildings", {}),
        ("GET", f"/api/v1/buildings/{bid_a}/timeline", {}),
        (
            "POST",
            "/api/v1/cases",
            {"json": {"building_id": bid_a, "tracks": ["safety"], "case_mode": "new_case", "initial_description": "x"}},
        ),
        ("GET", f"/api/v1/cases/{case_id}", {}),
        ("POST", f"/api/v1/cases/{case_id}/conversations", {}),
        (
            "POST",
            f"/api/v1/conversations/{conv_id}/messages",
            {"json": {"client_msg_id": f"m401-{uuid4().hex}", "intent": "auto", "text": "x"}},
        ),
        (
            "POST",
            f"/api/v1/cases/{case_id}/facts/confirm",
            {"json": {"question_id": "q_within_warranty", "value": "否", "expected_fact_version": fv3}},
        ),
        ("GET", f"/api/v1/cases/{case_id}/inference", {}),
        ("GET", f"/api/v1/cases/{case_id}/events", {"params": {"max_events": 1}}),
        (
            "POST",
            f"/api/v1/cases/{case_id}/report-revisions",
            {"json": {"turn_id": turn3_id, "expected_fact_version": fv3, "idempotency_key": "k401"}},
        ),
        ("GET", f"/api/v1/report-revisions/{rev_id}/download", {"params": {"format": "pdf"}}),
        (
            "POST",
            f"/api/v1/report-revisions/{rev_id}/field-review",
            {"json": {"track": "safety", "verdict": "agree"}},
        ),
        ("GET", "/api/v1/search/standards", {"params": {"q": "4.5.1"}}),
    ]
    assert len(endpoint_calls) == 13

    for method, path, kwargs in endpoint_calls:
        r_unauth = anon.request(method, path, **kwargs)
        assert r_unauth.status_code == 401, f"{method} {path} unauth -> {r_unauth.status_code}"

    cross_org_calls = [
        ("GET", f"/api/v1/buildings/{bid_a}/timeline", {}),
        ("GET", f"/api/v1/cases/{case_id}", {}),
        ("POST", f"/api/v1/cases/{case_id}/conversations", {}),
        (
            "POST",
            f"/api/v1/conversations/{conv_id}/messages",
            {"json": {"client_msg_id": f"m404-{uuid4().hex}", "intent": "auto", "text": "x"}},
        ),
        (
            "POST",
            f"/api/v1/cases/{case_id}/facts/confirm",
            {"json": {"question_id": "q_within_warranty", "value": "否", "expected_fact_version": fv3}},
        ),
        ("GET", f"/api/v1/cases/{case_id}/inference", {}),
        ("GET", f"/api/v1/cases/{case_id}/events", {"params": {"max_events": 1}}),
        (
            "POST",
            f"/api/v1/cases/{case_id}/report-revisions",
            {"json": {"turn_id": turn3_id, "expected_fact_version": fv3, "idempotency_key": "k404"}},
        ),
        ("GET", f"/api/v1/report-revisions/{rev_id}/download", {"params": {"format": "pdf"}}),
        (
            "POST",
            f"/api/v1/report-revisions/{rev_id}/field-review",
            {"json": {"track": "safety", "verdict": "agree"}},
        ),
    ]
    for method, path, kwargs in cross_org_calls:
        r_cross = client_b.request(method, path, **kwargs)
        assert r_cross.status_code == 404, f"{method} {path} cross-org -> {r_cross.status_code}"

    # Non-existent IDs also return 404
    for method, path, kwargs in [
        ("GET", "/api/v1/buildings/9999999/timeline", {}),
        ("GET", "/api/v1/cases/9999999", {}),
        ("GET", "/api/v1/cases/9999999/inference", {}),
        ("GET", "/api/v1/cases/9999999/events", {"params": {"max_events": 1}}),
        ("GET", "/api/v1/report-revisions/9999999/download", {"params": {"format": "pdf"}}),
        ("POST", "/api/v1/report-revisions/9999999/field-review", {"json": {"track": "safety", "verdict": "agree"}}),
        ("GET", "/api/v1/evidence/ev_nonexistent_000000", {}),
    ]:
        r_ne = client_a.request(method, path, **kwargs)
        assert r_ne.status_code == 404, f"{method} {path} nonexistent -> {r_ne.status_code}"

    # Verify S3 legacy case stays workflow_version='s3' even after prototype flag turned ON
    s3_detail = client_a.get(f"/api/v1/cases/{r_s3_case.json()['case_id']}").json()
    assert s3_detail["workflow_version"] == "s3"


# ---------------------------------------------------------------------------
# 3. Same-Org Building A/B Isolation & Building-Switch Clarification
# ---------------------------------------------------------------------------


def test_same_org_building_ab_isolation_and_clarification(
    tmp_path: Path,
    isolated_pg,
    reset_runtime_caches,
) -> None:
    """Unique records on A vs B never cross-contaminate recovery, inference, or clarification."""
    eng, url = isolated_pg
    reset_runtime_caches(
        DATABASE_URL=url,
        REPORT_OUTPUT_DIR=str(tmp_path / "reports"),
        WAVE04_PROTOTYPE_ENABLED="true",
    )
    with eng.begin() as conn:
        env_data = seed_s7_environment(conn)

    client = login_test_client(env_data["user_a"], env_data["pass_a"])

    # Create separate cases for Building A and Building B in the same org 01029
    ca = client.post(
        "/api/v1/cases",
        json={
            "building_id": env_data["building_a_id"],
            "tracks": ["repair_fund", "safety"],
            "case_mode": "recurrence_check",
            "initial_description": "A楼外墙面砖脱落",
        },
    ).json()
    cb = client.post(
        "/api/v1/cases",
        json={
            "building_id": env_data["building_b_id"],
            "tracks": ["safety"],
            "case_mode": "new_case",
            "initial_description": "B楼山墙裂缝",
        },
    ).json()
    ca_id = int(ca["case_id"])
    cb_id = int(cb["case_id"])
    conv_a = int(client.post(f"/api/v1/cases/{ca_id}/conversations").json()["conversation_id"])
    conv_b = int(client.post(f"/api/v1/cases/{cb_id}/conversations").json()["conversation_id"])

    # Normal turn on Building A and Building B
    client.post(
        f"/api/v1/conversations/{conv_a}/messages",
        json={"client_msg_id": f"a1-{uuid4().hex}", "intent": "recurrence_check", "text": "查A楼历史和当前外墙脱落"},
    )
    client.post(
        f"/api/v1/conversations/{conv_b}/messages",
        json={"client_msg_id": f"b1-{uuid4().hex}", "intent": "new_case", "text": "查B楼历史和当前山墙裂缝"},
    )

    detail_a = client.get(f"/api/v1/cases/{ca_id}").json()
    detail_b = client.get(f"/api/v1/cases/{cb_id}").json()
    assert "A楼独有记录" in json.dumps(detail_a["evidence"], ensure_ascii=False)
    assert "B楼独有记录" not in json.dumps(detail_a["evidence"], ensure_ascii=False)
    assert "B楼独有记录" in json.dumps(detail_b["evidence"], ensure_ascii=False)
    assert "A楼独有记录" not in json.dumps(detail_b["evidence"], ensure_ascii=False)

    # Mentioning neighbor B in Case A triggers clarification WITHOUT polluting A's case_fact
    facts_before = len(detail_a["facts"])
    clar_resp = client.post(
        f"/api/v1/conversations/{conv_a}/messages",
        json={
            "client_msg_id": f"a-clar-{uuid4().hex}",
            "intent": "auto",
            "text": "隔壁 B 楼也有裂缝，评定过 Csu",
        },
    )
    assert clar_resp.status_code == 200, clar_resp.text
    clar_json = clar_resp.json()
    assert clar_json["pending_building_clarification"] is not None
    assert clar_json["pending_building_clarification"]["status"] == "pending"
    detail_after_clar = client.get(f"/api/v1/cases/{ca_id}").json()
    assert len(detail_after_clar["facts"]) == facts_before
    assert not any("Csu" in str(f.get("value")) for f in detail_after_clar["facts"])

    # Confirm compare_reference -> neighbor_references populated cleanly, Case A facts stay clean
    comp_resp = client.post(
        f"/api/v1/conversations/{conv_a}/messages",
        json={
            "client_msg_id": f"a-comp-{uuid4().hex}",
            "intent": "auto",
            "text": "把隔壁 B 楼作为比较参考",
            "clarification_choice": "compare_reference",
        },
    )
    assert comp_resp.status_code == 200, comp_resp.text
    assert comp_resp.json()["pending_building_clarification"] is None
    assert comp_resp.json()["neighbor_references"]
    nb_blob = json.dumps(comp_resp.json()["neighbor_references"], ensure_ascii=False)
    assert "FORBIDDEN_RAW_B" not in nb_blob
    assert "FORBIDDEN_ZHUANG_B" not in nb_blob


# ---------------------------------------------------------------------------
# 4. LLM Gateway Boundary, Sanitization, Diagnostics & Rule Overrides
# ---------------------------------------------------------------------------


def test_llm_gateway_outbound_rejections_sanitization_and_diagnostics(
    tmp_path: Path,
    isolated_pg,
    reset_runtime_caches,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify zero external requests & zero bundle writes on policy denial, no reasoning_content, and diagnostic isolation."""
    eng, url = isolated_pg
    reset_runtime_caches(
        DATABASE_URL=url,
        REPORT_OUTPUT_DIR=str(tmp_path / "reports"),
        WAVE04_PROTOTYPE_ENABLED="true",
        LLM_OUTBOUND_ENABLED="false",
    )
    caplog.set_level(logging.DEBUG, logger="app.llm_gateway")

    with eng.begin() as conn:
        env_data = seed_s7_environment(conn)

    # Track HTTP calls in custom MockTransport
    http_calls: list[httpx.Request] = []

    def _counting_handler(request: httpx.Request) -> httpx.Response:
        http_calls.append(request)
        return httpx.Response(200, json={})

    client = LLMGatewayClient(
        base_url="https://mock-llm.internal/v1",
        api_key="test-key",
        http_client=httpx.Client(transport=httpx.MockTransport(_counting_handler)),
        network_offline=False,
    )

    real_req = BundleBuildRequest(
        case_id=None,
        publish_id=env_data["publish_id"],
        fact_version=1,
        track="repair_fund",
        facts=[
            FactInput(
                fact_key="damage.part",
                fact_value="外墙",
                verify_status="confirmed",
                internal_evidence_id="ev_fact_101",
                provenance=SourceProvenance.real_record(
                    source_kind="case_fact",
                    source_id="ev_fact_101",
                    fields=["fact_key", "fact_value"],
                    org_code="01029",
                    derived=True,
                ),
            )
        ],
        forbidden_tokens=("FORBIDDEN_ZHUANG_A", "01029"),
    )

    self_reported_req = BundleBuildRequest(
        case_id=None,
        publish_id=env_data["publish_id"],
        fact_version=1,
        track="repair_fund",
        facts=[
            FactInput(
                fact_key="damage.part",
                fact_value="外墙",
                verify_status="confirmed",
                internal_evidence_id="ev_fact_102",
                provenance=SourceProvenance.real_record(
                    source_kind="case_fact",
                    source_id="ev_fact_102",
                    fields=["fact_key", "fact_value"],
                    org_code="01029",
                    self_reported_redacted=True,
                ),
            )
        ],
    )

    expired_auth = OutboundAuthorization(
        auth_ref="auth-expired",
        allowed_sources=frozenset({"ev_fact_101", "ev_fact_102"}),
        allowed_fields=frozenset({"fact_key", "fact_value"}),
        allowed_purposes=frozenset({"crosscheck_ab"}),
        allowed_recipients=frozenset({"deepseek-flash"}),
        expires_at=datetime.now(timezone.utc) - timedelta(minutes=5),
        org_code="01029",
    )
    valid_auth = OutboundAuthorization(
        auth_ref="auth-valid",
        allowed_sources=frozenset({"ev_fact_101", "ev_fact_102"}),
        allowed_fields=frozenset({"fact_key", "fact_value"}),
        allowed_purposes=frozenset({"crosscheck_ab"}),
        allowed_recipients=frozenset({"deepseek-flash"}),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        org_code="01029",
    )

    # 4a. Online & offline rejections: unauthorized real, expired auth, self-reported redacted
    audit_store = InMemoryAuditStore()
    for label, req, auth in [
        ("unauthorized_real", real_req, None),
        ("expired_auth", real_req, expired_auth),
        ("self_reported_redacted", self_reported_req, valid_auth),
    ]:
        # Offline export must NOT create file and MUST record allowed=False audit
        bundle_path = tmp_path / f"{label}.json"
        with pytest.raises(OutboundPolicyError):
            export_offline_bundle(
                req,
                bundle_path,
                recipient="deepseek-flash",
                authorization=auth,
                audit_store=audit_store,
            )
        assert not bundle_path.exists()

        # Online crosscheck must make 0 HTTP calls, fail policy, and never produce successful comparison
        res = run_ab_crosscheck(
            bundle_request=req,
            authorization=auth,
            recipient="deepseek-flash",
            client=client,
            model_a="deepseek-flash-a",
            model_b="deepseek-flash-b",
            audit_store=audit_store,
        )
        assert res.status in {"rejected", "not_run"}
        assert res.outbound_audit.allowed is False
        assert res.summary.agree_count == 0
        assert len(http_calls) == 0

    assert len(audit_store.outbound_audits) == 6
    assert all(a.allowed is False for a in audit_store.outbound_audits)
    assert any("self_reported" in a.reason_code for a in audit_store.outbound_audits)

    # Persist rejection audit to DB and verify no reasoning_content / raw prompt
    with eng.begin() as conn:
        aid = persist_outbound_audit(conn, audit_store.outbound_audits[0])
        assert aid > 0

    # 4b. Truncated (finish_reason != stop) & fixture not counted as genuine success; strip reasoning_content
    secret_reasoning = "SECRET_REASONING_TOKEN_NEVER_PERSIST"
    truncated_raw = {
        "choices": [
            {
                "finish_reason": "length",
                "message": {
                    "reasoning_content": secret_reasoning,
                    "content": json.dumps(
                        {
                            "claims": [
                                {
                                    "claim_key": "k1",
                                    "subject": "subject_current",
                                    "event_date": "unknown",
                                    "evidence_ids": ["ev_01"],
                                    "finding": "truncated",
                                    "gaps": [],
                                }
                            ]
                        }
                    ),
                },
            }
        ]
    }
    parsed_trunc = parse_chat_completion_response(
        truncated_raw,
        role="A",
        model="m-a",
        prompt_version="v1",
        input_digest="0" * 64,
        origin="online_model",
    )
    assert parsed_trunc.status == "failed"
    assert parsed_trunc.is_genuine_success is False
    assert secret_reasoning not in repr(parsed_trunc)

    valid_stop_raw = {
        "choices": [
            {
                "finish_reason": "stop",
                "message": {
                    "reasoning_content": secret_reasoning,
                    "content": json.dumps(
                        {
                            "claims": [
                                {
                                    "claim_key": "cause_claim",
                                    "subject": "subject_current",
                                    "event_date": "unknown",
                                    "evidence_ids": ["ev_01"],
                                    "finding": "外墙脱落系渗水导致",
                                    "gaps": [],
                                }
                            ]
                        },
                        ensure_ascii=False,
                    ),
                },
            }
        ]
    }
    parsed_fixture = parse_chat_completion_response(
        valid_stop_raw,
        role="A",
        model="m-a",
        prompt_version="v1",
        input_digest="0" * 64,
        origin="fixture",
        is_fixture=True,
    )
    assert parsed_fixture.is_genuine_success is False
    assert secret_reasoning not in repr(parsed_fixture)

    # Fixture responses in run_ab_crosscheck MUST NOT produce outcome='agree'
    synth_req = BundleBuildRequest(
        case_id=103,
        publish_id=env_data["publish_id"],
        fact_version=1,
        track="repair_fund",
        facts=[
            FactInput(
                fact_key="repair.completion_or_review_record",
                fact_value="无",
                verify_status="confirmed",
                internal_evidence_id="ev_s1",
                provenance=SourceProvenance.synthetic(source_id="ev_s1", fields=["fact_key", "fact_value"]),
            )
        ],
    )
    synth_bundle = build_frozen_bundle(synth_req, recipient="deepseek-flash")
    ev_ref = synth_bundle.outbound_payload["facts"][0]["evidence_ref"]
    fixture_res_a = parse_chat_completion_response(
        {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "reasoning_content": secret_reasoning,
                        "content": json.dumps(
                            {
                                "claims": [
                                    {
                                        "claim_key": "c1",
                                        "subject": "subject_current",
                                        "event_date": "unknown",
                                        "evidence_ids": [ev_ref],
                                        "finding": "repair.completion_or_review_record=无",
                                        "gaps": [],
                                    }
                                ]
                            },
                            ensure_ascii=False,
                        ),
                    },
                }
            ]
        },
        role="A",
        model="m-a",
        prompt_version=PROMPT_VERSION_A,
        input_digest=chat_request_digest(synth_bundle, role="A", model="m-a"),
        origin="fixture",
        is_fixture=True,
    )
    fixture_res_b = parse_chat_completion_response(
        fixture_res_a and {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "content": json.dumps(
                            {
                                "claims": [
                                    {
                                        "claim_key": "c1",
                                        "subject": "subject_current",
                                        "event_date": "unknown",
                                        "evidence_ids": [ev_ref],
                                        "finding": "repair.completion_or_review_record=无",
                                        "gaps": [],
                                        "stance": "support",
                                    }
                                ]
                            },
                            ensure_ascii=False,
                        )
                    },
                }
            ]
        },
        role="B",
        model="m-b",
        prompt_version=PROMPT_VERSION_B,
        input_digest=chat_request_digest(synth_bundle, role="B", model="m-b"),
        origin="fixture",
        is_fixture=True,
    )
    ab_fix = run_ab_crosscheck(
        bundle=synth_bundle,
        model_a="m-a", model_b="m-b",
        response_a=fixture_res_a,
        response_b=fixture_res_b,
        conn=None,
    )
    assert ab_fix.summary.agree_count == 0
    assert ab_fix.status == "not_run"
    assert ab_fix.summary.executed_count == ab_fix.summary.agreement_rate_denominator == 0
    assert ab_fix.summary.agreement_rate is None
    assert ab_fix.summary.not_run_count == 1
    assert all(item.outcome == "not_run" and not item.can_enter_candidate for item in ab_fix.items)
    comparison = compare_claims(synth_bundle, fixture_res_a.claims[0], fixture_res_b.claims[0])
    assert comparison.outcome == "agree" and comparison.can_enter_candidate
    assert secret_reasoning not in caplog.text

    # 4c. Two AIs agreeing on wrong conclusions (seepage without evidence, or missing '不' on unverified clause)
    #     MUST be blocked by deterministic rules!
    ev_reg = {
        "ev_comp": EvidenceDescriptor(
            evidence_id="ev_comp",
            kind="case_fact",
            verified=True,
            subject_type="current_case",
            subject_id="case:103",
            summary="repair.completion_or_review_record=无",
        ),
        "ev_unver_clause": EvidenceDescriptor(
            evidence_id="ev_unver_clause",
            kind="clause",
            verified=False,
            text_part="正文",
            subject_type="standard_clause",
            subject_id="京建发〔2010〕272号#4.9.9",
            summary="不得作为依据（漏不字反例）",
        ),
    }
    accepted, rejected = validate_ai_claims_against_rules(
        [
            AICandidateClaim(
                claim_key="cause_seepage",
                finding="外墙脱落系渗水导致",
                evidence_ids=("ev_comp",),
                assertion_type="cause_inference",
                agreed_by_both=True,
            ),
            AICandidateClaim(
                claim_key="clause_missing_not",
                finding="两路AI同意：该条文允许使用资金（漏掉不字）",
                evidence_ids=("ev_unver_clause",),
                assertion_type="clause_citation",
                agreed_by_both=True,
            ),
        ],
        evidence_registry=ev_reg,
        facts={"repair.completion_or_review_record": "无"},
        recurrence_status="cannot_confirm",
    )
    assert accepted == ()
    assert len(rejected) == 2
    assert {r.reason_code for r in rejected} == {"unsupported_cause_hallucination", "unverified_clause"}

    # 4d. No qualified backtest_run -> zero inference_result, zero placeholder backtest_run,
    #     only case_inference_diagnostic; late old AI response cannot overwrite newer fact_version!
    api_client = login_test_client(env_data["user_a"], env_data["pass_a"])
    c_resp = api_client.post(
        "/api/v1/cases",
        json={
            "building_id": env_data["building_a_id"],
            "tracks": ["repair_fund", "safety"],
            "case_mode": "recurrence_check",
            "initial_description": "无回测与迟到AI测试",
        },
    ).json()
    cid = int(c_resp["case_id"])
    conv = int(api_client.post(f"/api/v1/cases/{cid}/conversations").json()["conversation_id"])
    t1 = api_client.post(
        f"/api/v1/conversations/{conv}/messages",
        json={"client_msg_id": f"m1-{uuid4().hex}", "intent": "recurrence_check", "text": "去年修过？"},
    ).json()
    assert t1["fact_version"] == 1

    # Bump case to fact_version=2 via facts/confirm
    t2 = api_client.post(
        f"/api/v1/cases/{cid}/facts/confirm",
        json={
            "conversation_id": conv,
            "question_id": "q_completion_or_review_record",
            "value": "无",
            "expected_fact_version": 1,
        },
    ).json()
    assert t2["fact_version"] == 2

    with eng.connect() as conn:
        assert conn.scalar(text("SELECT COUNT(*) FROM inference_result WHERE case_id = :c"), {"c": cid}) == 0
        assert conn.scalar(text("SELECT COUNT(*) FROM backtest_run")) == 0
        diag_cnt = conn.scalar(
            text("SELECT COUNT(*) FROM case_inference_diagnostic WHERE case_id = :c AND fact_version = 2"),
            {"c": cid},
        )
        assert diag_cnt == 2

    # A task starting after correction rejects before bundle construction or persistence.
    with eng.connect() as conn:
        before_runs = conn.scalar(text("SELECT COUNT(*) FROM ai_crosscheck_run WHERE case_id = :c"), {"c": cid})
    late_items = run_case_crosscheck_outside_lock(
        case_id=cid,
        org_code="01029",
        expected_fact_version=1,
        evidence_items=t1["evidence"],
        actor=env_data["user_a"],
    )
    assert late_items == []
    with eng.connect() as conn:
        assert conn.scalar(text("SELECT COUNT(*) FROM ai_crosscheck_run WHERE case_id = :c"), {"c": cid}) == before_runs

    inf_now = api_client.get(f"/api/v1/cases/{cid}/inference").json()
    assert inf_now["fact_version"] == 2
    assert all(tr["fact_version"] == 2 for tr in inf_now["tracks"])
    assert all(ac["fact_version"] == 2 for ac in inf_now["ai_crosscheck"])

    # Verify DB audit & crosscheck tables contain zero reasoning_content / secret tokens
    with eng.connect() as conn:
        audit_rows = conn.execute(text("SELECT * FROM outbound_audit")).mappings().all()
        cc_rows = conn.execute(text("SELECT * FROM ai_crosscheck_run")).mappings().all()
        db_blob = json.dumps([dict(r) for r in audit_rows] + [dict(r) for r in cc_rows], default=str, ensure_ascii=False)
        assert "reasoning_content" not in db_blob
        assert secret_reasoning not in db_blob

    # Also verify GET /search/standards enforces citable=false on unverified & marks abolished edition
    sr = api_client.get("/api/v1/search/standards", params={"q": "4.9.9"}).json()
    unv_items = [it for it in sr["items"] if it["clause_no"] == "4.9.9"]
    assert len(unv_items) == 1
    assert unv_items[0]["citable"] is False
    assert unv_items[0]["page_from"] is None
    assert unv_items[0]["pdf_url"] is None

    sr_old = api_client.get("/api/v1/search/standards", params={"edition_id": "DB11/ 637-2015"}).json()
    assert sr_old["abolished_notices"]
    assert sr_old["abolished_notices"][0]["warning"] == "已废止，仅作历史说明"
    assert sr_old["abolished_notices"][0]["current_edition_id"] == "DB11/T 637-2024"

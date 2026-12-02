"""Isolated PG16 migration, constraint, config, and pool/async helper tests for Wave 04."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from app import config as app_config
from app import db as app_db

ROOT = Path(__file__).resolve().parents[2]
PREV_REV = "0006_wave03_fixes"
WAVE04_REV = "0007_wave04_s6_s7"


def _docker(*args: str) -> str:
    return subprocess.check_output(["docker", *args], text=True).strip()


def _wait_pg_ready(cid: str) -> None:
    for _ in range(100):
        if (
            subprocess.run(
                ["docker", "exec", cid, "pg_isready", "-h", "127.0.0.1"],
                capture_output=True,
            ).returncode
            == 0
        ):
            return
        time.sleep(0.2)
    raise RuntimeError("Ephemeral PG16 container did not become ready in time")


def _run_alembic(url: str, action: str, revision: str, *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "alembic", action, revision],
        cwd=ROOT,
        env={**os.environ, "DATABASE_URL": url},
        capture_output=True,
        text=True,
        check=check,
    )


@pytest.fixture(scope="module", params=["public", "wave01_isolated"])
def migrated_engine(request):
    if (
        not shutil.which("docker")
        or subprocess.run(["docker", "image", "inspect", "house-safety-kb-db"], capture_output=True).returncode
    ):
        pytest.skip("requires Docker and locally built house-safety-kb-db image")

    password = secrets.token_hex(16)
    cid = _docker(
        "run",
        "--rm",
        "-d",
        "-p",
        "127.0.0.1::5432",
        "-e",
        "POSTGRES_DB=wave04_mig_test",
        "-e",
        f"POSTGRES_PASSWORD={password}",
        "house-safety-kb-db",
    )
    try:
        _wait_pg_ready(cid)
        port = _docker("port", cid, "5432/tcp").removeprefix("127.0.0.1:")
        assert port.isdecimal()
        url = f"postgresql+psycopg://postgres:{password}@127.0.0.1:{port}/wave04_mig_test"

        if request.param == "wave01_isolated":
            admin = create_engine(url)
            try:
                with admin.begin() as c:
                    for ext in ("vector", "pg_jieba", "pg_trgm"):
                        c.exec_driver_sql(f"CREATE EXTENSION {ext} WITH SCHEMA public")
                    c.exec_driver_sql("CREATE SCHEMA wave01_isolated")
            finally:
                admin.dispose()
            url += "?options=--search_path=wave01_isolated"

        eng = create_engine(url)
        try:
            _run_alembic(url, "upgrade", PREV_REV)
            _run_alembic(url, "upgrade", WAVE04_REV)
            _run_alembic(url, "downgrade", PREV_REV)
            _run_alembic(url, "upgrade", WAVE04_REV)
            with eng.connect() as c:
                assert c.scalar(text("SELECT version_num FROM alembic_version")) == WAVE04_REV
            yield eng, url
        finally:
            eng.dispose()
    finally:
        _docker("rm", "-f", cid)


def test_wave04_schema_and_negative_constraints(migrated_engine):
    eng, _ = migrated_engine

    with eng.begin() as c:
        # 1. No reviewer seeded by 0007
        reviewers = c.scalar(text("SELECT COUNT(*) FROM users WHERE role = 'reviewer'"))
        assert reviewers == 0

        # 2. users.role CHECK constraint rejects non-(analyst, reviewer)
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            c.execute(
                text(
                    """
                    INSERT INTO users (username, password_hash, org_code, role)
                    VALUES ('bad_role_user', 'pbkdf2_sha256$1$aa$bb', '01029', 'admin')
                    """
                )
            )
        sp.rollback()

        # Create valid users (1 analyst, 1 test-only reviewer) & two cases A and B in same org
        analyst_id = c.scalar(
            text(
                """
                INSERT INTO users (username, password_hash, org_code, role)
                VALUES ('w04_analyst', 'pbkdf2_sha256$1$aa$bb', '01029', 'analyst')
                RETURNING user_id
                """
            )
        )
        reviewer_id = c.scalar(
            text(
                """
                INSERT INTO users (username, password_hash, org_code, role)
                VALUES ('w04_reviewer', 'pbkdf2_sha256$1$aa$bb', '01029', 'reviewer')
                RETURNING user_id
                """
            )
        )
        batch_id = c.scalar(
            text(
                """
                INSERT INTO import_batch (source_namespace, source_file, source_sha256)
                VALUES ('w04_ns', 'w04.xlsx', :sha)
                RETURNING batch_id
                """
            ),
            {"sha": "a" * 64},
        )
        publish_id = c.scalar(
            text(
                """
                INSERT INTO governance_publish (batch_id, status, mapping_version)
                VALUES (:b, 'published', '1')
                RETURNING publish_id
                """
            ),
            {"b": batch_id},
        )

        case_a = c.scalar(
            text(
                """
                INSERT INTO assessment_case (publish_id, tracks, org_code, created_by, workflow_version)
                VALUES (:p, ARRAY['repair_fund'], '01029', 'w04_analyst', 's7')
                RETURNING case_id
                """
            ),
            {"p": publish_id},
        )
        case_b = c.scalar(
            text(
                """
                INSERT INTO assessment_case (publish_id, tracks, org_code, created_by)
                VALUES (:p, ARRAY['repair_fund'], '01029', 'w04_analyst')
                RETURNING case_id
                """
            ),
            {"p": publish_id},
        )
        # Default workflow_version is 's3'
        assert (
            c.scalar(text("SELECT workflow_version FROM assessment_case WHERE case_id = :id"), {"id": case_b})
            == "s3"
        )

        conv_a = c.scalar(
            text("INSERT INTO conversation (case_id, created_by) VALUES (:c, 'w04_analyst') RETURNING conversation_id"),
            {"c": case_a},
        )
        msg_a = c.scalar(
            text(
                """
                INSERT INTO message (conversation_id, client_msg_id, role, content, request_sha256)
                VALUES (:cv, 'm1', 'user', 'crack', :sha)
                RETURNING message_id
                """
            ),
            {"cv": conv_a, "sha": "b" * 64},
        )

        # 3. Negative DB constraint: turn_snapshot with (case_b, conv_a, msg_a) MUST be rejected by composite FK
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            c.execute(
                text(
                    """
                    INSERT INTO turn_snapshot (conversation_id, message_id, case_id, fact_version, response_json)
                    VALUES (:cv, :m, :cb, 1, '{}'::jsonb)
                    """
                ),
                {"cv": conv_a, "m": msg_a, "cb": case_b},
            )
        sp.rollback()

        # Valid turn_snapshot succeeds
        turn_a = c.scalar(
            text(
                """
                INSERT INTO turn_snapshot (conversation_id, message_id, case_id, fact_version, response_json)
                VALUES (:cv, :m, :ca, 1, '{}'::jsonb)
                RETURNING turn_id
                """
            ),
            {"cv": conv_a, "m": msg_a, "ca": case_a},
        )

        # 4. evidence_token.kind allows excel_cell, clause, case_fact, neighbor_chunk; rejects others
        for idx, kind in enumerate(("excel_cell", "clause", "case_fact", "neighbor_chunk")):
            c.execute(
                text(
                    """
                    INSERT INTO evidence_token (evidence_id, org_code, case_id, kind, target_ref)
                    VALUES (:eid, '01029', :ca, :kind, '{}'::jsonb)
                    """
                ),
                {"eid": f"ev_test_{idx}", "ca": case_a, "kind": kind},
            )
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            c.execute(
                text(
                    """
                    INSERT INTO evidence_token (evidence_id, org_code, case_id, kind, target_ref)
                    VALUES ('ev_bad', '01029', :ca, 'raw_file', '{}'::jsonb)
                    """
                ),
                {"ca": case_a},
            )
        sp.rollback()

        # 5. case_inference_diagnostic uniqueness & mode check
        c.execute(
            text(
                """
                INSERT INTO case_inference_diagnostic
                    (case_id, fact_version, track, publish_id, rule_version, evidence_refs, mode, reason_code, payload)
                VALUES
                    (:ca, 1, 'repair_fund', :p, 'rules-v1', '[]'::jsonb, 'rule_only', 'no_published_backtest', '{}'::jsonb)
                """
            ),
            {"ca": case_a, "p": publish_id},
        )
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            c.execute(
                text(
                    """
                    INSERT INTO case_inference_diagnostic
                        (case_id, fact_version, track, publish_id, rule_version, evidence_refs, mode, reason_code, payload)
                    VALUES
                        (:ca, 1, 'repair_fund', :p, 'rules-v1', '[]'::jsonb, 'rule_only', 'dup', '{}'::jsonb)
                    """
                ),
                {"ca": case_a, "p": publish_id},
            )
        sp.rollback()
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            c.execute(
                text(
                    """
                    INSERT INTO case_inference_diagnostic
                        (case_id, fact_version, track, publish_id, rule_version, evidence_refs, mode, reason_code, payload)
                    VALUES
                        (:ca, 1, 'safety', :p, 'rules-v1', '[]'::jsonb, 'tendency', 'bad_mode', '{}'::jsonb)
                    """
                ),
                {"ca": case_a, "p": publish_id},
            )
        sp.rollback()

        # 6. outbound_audit & ai_crosscheck_run idempotency (NULLS NOT DISTINCT)
        audit_id = c.scalar(
            text(
                """
                INSERT INTO outbound_audit
                    (case_id, track, fact_version, publish_id, input_scope, auth_ref, recipient, policy_version, bundle_sha256, allowed, reason_code)
                VALUES
                    (:ca, 'repair_fund', 1, :p, 'synthetic', NULL, 'offline-replay', 'wave04-v1', :bsha, true, 'synthetic_allowed')
                RETURNING audit_id
                """
            ),
            {"ca": case_a, "p": publish_id, "bsha": "c" * 64},
        )
        c.execute(
            text(
                """
                INSERT INTO ai_crosscheck_run (
                    case_id, track, publish_id, fact_version, input_scope, auth_ref,
                    policy_version, outbound_audit_id, bundle_sha256,
                    model_a, prompt_version_a, digest_a, finish_reason_a,
                    model_b, prompt_version_b, digest_b, finish_reason_b,
                    comparisons, summary, status
                )
                VALUES (
                    :ca, 'repair_fund', :p, 1, 'synthetic', NULL,
                    'wave04-v1', :aid, :bsha,
                    'model-a', 'v1', :da, 'stop',
                    NULL, NULL, NULL, NULL,
                    '[]'::jsonb, '{}'::jsonb, 'not_run'
                )
                """
            ),
            {"ca": case_a, "p": publish_id, "aid": audit_id, "bsha": "c" * 64, "da": "d" * 64},
        )
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            c.execute(
                text(
                    """
                    INSERT INTO ai_crosscheck_run (
                        case_id, track, publish_id, fact_version, input_scope, auth_ref,
                        policy_version, outbound_audit_id, bundle_sha256,
                        model_a, prompt_version_a, digest_a, finish_reason_a,
                        model_b, prompt_version_b, digest_b, finish_reason_b,
                        comparisons, summary, status
                    )
                    VALUES (
                        :ca, 'repair_fund', :p, 1, 'synthetic', NULL,
                        'wave04-v1', :aid, :bsha,
                        'model-a', 'v1', :da, 'stop',
                        NULL, NULL, NULL, NULL,
                        '[]'::jsonb, '{}'::jsonb, 'not_run'
                    )
                    """
                ),
                {"ca": case_a, "p": publish_id, "aid": audit_id, "bsha": "c" * 64, "da": "d" * 64},
            )
        sp.rollback()

        # 7. field_review constraints & report_revision.review_status remains 'unreviewed'
        rev_id = c.scalar(
            text(
                """
                INSERT INTO report_revision (
                    case_id, revision_no, turn_id, publish_id, fact_version,
                    template_version, idempotency_key, request_sha256, report_json, created_by
                )
                VALUES (
                    :ca, 1, :tid, :p, 1, 's7_multitrack_v1', 'idem-1', :sha, '{}'::jsonb, 'w04_analyst'
                )
                RETURNING revision_id
                """
            ),
            {"ca": case_a, "tid": turn_a, "p": publish_id, "sha": "e" * 64},
        )
        assert (
            c.scalar(text("SELECT review_status FROM report_revision WHERE revision_id = :r"), {"r": rev_id})
            == "unreviewed"
        )
        # modify without reason rejected at DB level too
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            c.execute(
                text(
                    """
                    INSERT INTO field_review (revision_id, case_id, track, verdict, reason, review_kind, reviewer_user_id, reviewer, org_code)
                    VALUES (:r, :ca, 'repair_fund', 'modify', '   ', 'test', :uid, 'w04_reviewer', '01029')
                    """
                ),
                {"r": rev_id, "ca": case_a, "uid": reviewer_id},
            )
        sp.rollback()

        # valid agree & modify succeed; invalid review_kind rejected
        c.execute(
            text(
                """
                INSERT INTO field_review (revision_id, case_id, track, verdict, reason, review_kind, reviewer_user_id, reviewer, org_code)
                VALUES (:r, :ca, 'repair_fund', 'agree', NULL, 'test', :uid, 'w04_reviewer', '01029')
                """
            ),
            {"r": rev_id, "ca": case_a, "uid": reviewer_id},
        )
        sp = c.begin_nested()
        with pytest.raises(IntegrityError):
            c.execute(
                text(
                    """
                    INSERT INTO field_review (revision_id, case_id, track, verdict, reason, review_kind, reviewer_user_id, reviewer, org_code)
                    VALUES (:r, :ca, 'repair_fund', 'agree', NULL, 'auto', :uid, 'w04_reviewer', '01029')
                    """
                ),
                {"r": rev_id, "ca": case_a, "uid": reviewer_id},
            )
        sp.rollback()
        assert analyst_id != reviewer_id


def test_pre_migration_guards_abort_on_corrupt_data():
    if (
        not shutil.which("docker")
        or subprocess.run(["docker", "image", "inspect", "house-safety-kb-db"], capture_output=True).returncode
    ):
        pytest.skip("requires Docker and locally built house-safety-kb-db image")

    password = secrets.token_hex(16)
    cid = _docker(
        "run",
        "--rm",
        "-d",
        "-p",
        "127.0.0.1::5432",
        "-e",
        "POSTGRES_DB=wave04_guard_test",
        "-e",
        f"POSTGRES_PASSWORD={password}",
        "house-safety-kb-db",
    )
    try:
        _wait_pg_ready(cid)
        port = _docker("port", cid, "5432/tcp").removeprefix("127.0.0.1:")
        url = f"postgresql+psycopg://postgres:{password}@127.0.0.1:{port}/wave04_guard_test"
        _run_alembic(url, "upgrade", PREV_REV)

        eng = create_engine(url)
        try:
            with eng.begin() as c:
                c.execute(
                    text(
                        """
                        INSERT INTO users (username, password_hash, org_code, role)
                        VALUES ('rogue_user', 'pbkdf2_sha256$1$aa$bb', '01029', 'superuser')
                        """
                    )
                )
            res = _run_alembic(url, "upgrade", WAVE04_REV, check=False)
            assert res.returncode != 0
            assert "unexpected users.role" in res.stderr

            # Fix user role, now inject mismatched turn_snapshot.case_id
            with eng.begin() as c:
                c.execute(text("DELETE FROM users WHERE username = 'rogue_user'"))
                ca = c.scalar(
                    text(
                        """
                        INSERT INTO assessment_case (tracks, org_code, created_by)
                        VALUES (ARRAY['repair_fund'], '01029', 'org01029')
                        RETURNING case_id
                        """
                    )
                )
                cb = c.scalar(
                    text(
                        """
                        INSERT INTO assessment_case (tracks, org_code, created_by)
                        VALUES (ARRAY['repair_fund'], '01029', 'org01029')
                        RETURNING case_id
                        """
                    )
                )
                cv = c.scalar(
                    text("INSERT INTO conversation (case_id, created_by) VALUES (:c, 'org01029') RETURNING conversation_id"),
                    {"c": ca},
                )
                mid = c.scalar(
                    text(
                        """
                        INSERT INTO message (conversation_id, client_msg_id, role, content, request_sha256)
                        VALUES (:cv, 'm-bad', 'user', 'hi', :sha)
                        RETURNING message_id
                        """
                    ),
                    {"cv": cv, "sha": "f" * 64},
                )
                c.execute(
                    text(
                        """
                        INSERT INTO turn_snapshot (conversation_id, message_id, case_id, fact_version, response_json)
                        VALUES (:cv, :m, :cb, 1, '{}'::jsonb)
                        """
                    ),
                    {"cv": cv, "m": mid, "cb": cb},
                )

            res2 = _run_alembic(url, "upgrade", WAVE04_REV, check=False)
            assert res2.returncode != 0
            assert "case_id mismatched" in res2.stderr
        finally:
            eng.dispose()
    finally:
        _docker("rm", "-f", cid)


def test_config_defaults_and_async_db_pool_release(migrated_engine, monkeypatch):
    _, url = migrated_engine
    app_config.get_settings.cache_clear()
    app_db.clear_engine_cache()
    try:
        for var in (
            "WAVE04_PROTOTYPE_ENABLED",
            "FIELD_REVIEW_WRITE_ENABLED",
            "FIELD_REVIEW_KIND",
            "LLM_OUTBOUND_ENABLED",
            "LLM_GATEWAY_POLICY_VERSION",
        ):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("DATABASE_URL", url)
        monkeypatch.setenv("DB_POOL_SIZE", "2")
        monkeypatch.setenv("DB_MAX_OVERFLOW", "0")
        app_config.get_settings.cache_clear()
        app_db.clear_engine_cache()

        cfg = app_config.get_settings()
        assert cfg.wave04_prototype_enabled is False
        assert cfg.field_review_write_enabled is False
        assert cfg.field_review_kind == "test"
        assert cfg.llm_outbound_enabled is False
        assert cfg.llm_gateway_policy_version == "wave04-v1"
        assert cfg.db_pool_size == 2
        assert cfg.db_max_overflow == 0

        async def _exercise_pool() -> None:
            # Simulate 10 concurrent SSE-like short reads + sleep heartbeats exceeding pool_size=2
            async def _sse_client(idx: int) -> int:
                val = await app_db.run_db_read(lambda conn: int(conn.scalar(text("SELECT :i"), {"i": idx})))
                await asyncio.sleep(0.05)
                return val

            results = await asyncio.gather(*[_sse_client(i) for i in range(10)])
            assert results == list(range(10))
            status = app_db.get_pool_status()
            assert status["checked_out"] == 0

        asyncio.run(_exercise_pool())
    finally:
        app_config.get_settings.cache_clear()
        app_db.clear_engine_cache()

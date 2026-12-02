"""Wave 02 S3 schema: auth users, standard/clause metadata, interactive cases, and report rendering.

Revision ID: 0003_wave02_s3_schema
Revises: 0002_wave01_review_fixes
Create Date: 2026-12-01 08:06:00

"""
from __future__ import annotations

import hashlib
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003_wave02_s3_schema"
down_revision: Union[str, None] = "0002_wave01_review_fixes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PBKDF2_ITERATIONS = 260_000


def _make_deterministic_pbkdf2_hash(username: str, password: str) -> str:
    """Build deterministic ``pbkdf2_sha256$260000$<salt_hex>$<digest_hex>`` hash."""
    salt_hex = hashlib.sha256(f"wave02-s3-pilot:{username}".encode("utf-8")).hexdigest()[:32]
    digest_hex = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt_hex),
        PBKDF2_ITERATIONS,
    ).hex()
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt_hex}${digest_hex}"


def upgrade() -> None:
    # 1. Users table + idempotent pilot users
    op.execute(
        """
        CREATE TABLE users (
            user_id       BIGSERIAL PRIMARY KEY,
            username      TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            org_code      TEXT NOT NULL,
            role          TEXT NOT NULL DEFAULT 'analyst',
            active        BOOLEAN NOT NULL DEFAULT true,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX idx_users_org_code ON users (org_code);
        """
    )

    conn = op.get_bind()
    pilot_users = [
        ("org01029", "Pilot01029!", "01029", "analyst"),
        ("org01047", "Pilot01047!", "01047", "analyst"),
    ]
    for username, password, org_code, role in pilot_users:
        conn.execute(
            sa.text(
                """
                INSERT INTO users (username, password_hash, org_code, role)
                VALUES (:username, :password_hash, :org_code, :role)
                ON CONFLICT (username) DO NOTHING
                """
            ),
            {
                "username": username,
                "password_hash": _make_deterministic_pbkdf2_hash(username, password),
                "org_code": org_code,
                "role": role,
            },
        )

    # 2. Metadata columns for standard_edition & clauses
    op.execute(
        """
        ALTER TABLE standard_edition
            ADD COLUMN IF NOT EXISTS doc_sha256 TEXT,
            ADD COLUMN IF NOT EXISTS pdf_path TEXT;
        """
    )
    op.execute(
        """
        ALTER TABLE clauses
            ADD COLUMN IF NOT EXISTS text_part TEXT NOT NULL DEFAULT '正文';
        """
    )

    # 3. Four-level interactive domain (assessment_case -> conversation -> message -> turn_snapshot)
    op.execute(
        """
        CREATE TABLE assessment_case (
            case_id           BIGSERIAL PRIMARY KEY,
            building_id       BIGINT REFERENCES buildings(building_id),
            publish_id        BIGINT REFERENCES governance_publish(publish_id),
            tracks            TEXT[] NOT NULL,
            edition_overrides JSONB NOT NULL DEFAULT '[]'::jsonb,
            selected_editions JSONB NOT NULL DEFAULT '[]'::jsonb,
            status            TEXT NOT NULL DEFAULT 'draft',
            fact_version      INTEGER NOT NULL DEFAULT 1,
            org_code          TEXT NOT NULL,
            case_mode         TEXT NOT NULL DEFAULT 'new_case',
            created_by        TEXT NOT NULL,
            created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX idx_assessment_case_org_building
            ON assessment_case (org_code, building_id);
        """
    )

    op.execute(
        """
        CREATE TABLE case_event (
            event_id    BIGSERIAL PRIMARY KEY,
            case_id     BIGINT NOT NULL REFERENCES assessment_case(case_id) ON DELETE CASCADE,
            from_status TEXT,
            to_status   TEXT NOT NULL,
            actor       TEXT NOT NULL,
            detail      JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX idx_case_event_case_id ON case_event (case_id, created_at);
        """
    )

    op.execute(
        """
        CREATE TABLE conversation (
            conversation_id BIGSERIAL PRIMARY KEY,
            case_id         BIGINT NOT NULL REFERENCES assessment_case(case_id) ON DELETE CASCADE,
            status          TEXT NOT NULL DEFAULT 'active',
            created_by      TEXT NOT NULL,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX idx_conversation_case_id ON conversation (case_id);
        """
    )

    op.execute(
        """
        CREATE TABLE message (
            message_id      BIGSERIAL PRIMARY KEY,
            conversation_id BIGINT NOT NULL REFERENCES conversation(conversation_id) ON DELETE CASCADE,
            client_msg_id   TEXT NOT NULL,
            role            TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
            intent          TEXT,
            content         TEXT NOT NULL,
            request_sha256  TEXT NOT NULL,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (conversation_id, client_msg_id),
            UNIQUE (conversation_id, message_id)
        );
        CREATE INDEX idx_message_conv_created ON message (conversation_id, created_at);
        """
    )

    op.execute(
        """
        CREATE TABLE case_fact (
            fact_id       BIGSERIAL PRIMARY KEY,
            case_id       BIGINT NOT NULL REFERENCES assessment_case(case_id) ON DELETE CASCADE,
            question_id   TEXT,
            fact_key      TEXT NOT NULL,
            fact_value    JSONB NOT NULL,
            source        TEXT NOT NULL,
            verify_status TEXT NOT NULL DEFAULT 'pending'
                          CHECK (verify_status IN ('pending', 'confirmed', 'unknown', 'superseded')),
            fact_version  INTEGER NOT NULL,
            superseded_by BIGINT REFERENCES case_fact(fact_id),
            evidence_id   TEXT,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX idx_case_fact_case_ver ON case_fact (case_id, fact_version);
        CREATE INDEX idx_case_fact_case_key ON case_fact (case_id, fact_key);
        """
    )

    op.execute(
        """
        CREATE TABLE turn_snapshot (
            turn_id         BIGSERIAL PRIMARY KEY,
            conversation_id BIGINT NOT NULL,
            message_id      BIGINT NOT NULL,
            case_id         BIGINT NOT NULL REFERENCES assessment_case(case_id) ON DELETE CASCADE,
            publish_id      BIGINT,
            fact_version    INTEGER NOT NULL,
            model_name      TEXT NOT NULL DEFAULT 's3-deterministic',
            prompt_version  TEXT NOT NULL DEFAULT 's3-v1',
            evidence_ids    TEXT[] NOT NULL DEFAULT '{}'::text[],
            response_json   JSONB NOT NULL,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            FOREIGN KEY (conversation_id, message_id)
                REFERENCES message (conversation_id, message_id)
        );
        CREATE INDEX idx_turn_snapshot_case_id ON turn_snapshot (case_id, created_at);
        CREATE INDEX idx_turn_snapshot_conv_id ON turn_snapshot (conversation_id, created_at);
        """
    )

    op.execute(
        """
        CREATE TABLE evidence_token (
            evidence_id TEXT PRIMARY KEY,
            org_code    TEXT NOT NULL,
            case_id     BIGINT REFERENCES assessment_case(case_id) ON DELETE CASCADE,
            building_id BIGINT,
            kind        TEXT NOT NULL CHECK (kind IN ('excel_cell', 'clause')),
            target_ref  JSONB NOT NULL,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX idx_evidence_token_org ON evidence_token (org_code, case_id);
        """
    )

    # 4. Frozen report revisions & async LibreOffice render jobs
    op.execute(
        """
        CREATE TABLE report_revision (
            revision_id      BIGSERIAL PRIMARY KEY,
            case_id          BIGINT NOT NULL REFERENCES assessment_case(case_id) ON DELETE CASCADE,
            revision_no      INTEGER NOT NULL,
            turn_id          BIGINT NOT NULL REFERENCES turn_snapshot(turn_id),
            publish_id       BIGINT,
            fact_version     INTEGER NOT NULL,
            template_version TEXT NOT NULL,
            idempotency_key  TEXT NOT NULL,
            request_sha256   TEXT NOT NULL,
            review_status    TEXT NOT NULL DEFAULT 'unreviewed' CHECK (review_status = 'unreviewed'),
            report_json      JSONB NOT NULL,
            docx_path        TEXT,
            pdf_path         TEXT,
            pdf_sha256       TEXT,
            status           TEXT NOT NULL DEFAULT 'frozen' CHECK (status IN ('frozen', 'void')),
            created_by       TEXT NOT NULL,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (case_id, revision_no),
            UNIQUE (case_id, idempotency_key)
        );
        CREATE INDEX idx_report_revision_case ON report_revision (case_id, revision_no);
        """
    )

    op.execute(
        """
        CREATE TABLE report_render_job (
            job_id        BIGSERIAL PRIMARY KEY,
            revision_id   BIGINT NOT NULL REFERENCES report_revision(revision_id) ON DELETE CASCADE,
            status        TEXT NOT NULL DEFAULT 'pending'
                          CHECK (status IN ('pending', 'rendering', 'ready', 'failed')),
            attempt_count INTEGER NOT NULL DEFAULT 0,
            error_message TEXT,
            docx_sha256   TEXT,
            pdf_sha256    TEXT,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX idx_report_render_job_status ON report_render_job (status, created_at);
        CREATE INDEX idx_report_render_job_rev ON report_render_job (revision_id);
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS report_render_job;")
    op.execute("DROP TABLE IF EXISTS report_revision;")
    op.execute("DROP TABLE IF EXISTS evidence_token;")
    op.execute("DROP TABLE IF EXISTS turn_snapshot;")
    op.execute("DROP TABLE IF EXISTS case_fact;")
    op.execute("DROP TABLE IF EXISTS message;")
    op.execute("DROP TABLE IF EXISTS conversation;")
    op.execute("DROP TABLE IF EXISTS case_event;")
    op.execute("DROP TABLE IF EXISTS assessment_case;")
    op.execute("ALTER TABLE clauses DROP COLUMN IF EXISTS text_part;")
    op.execute(
        """
        ALTER TABLE standard_edition
            DROP COLUMN IF EXISTS pdf_path,
            DROP COLUMN IF EXISTS doc_sha256;
        """
    )
    op.execute("DROP TABLE IF EXISTS users;")

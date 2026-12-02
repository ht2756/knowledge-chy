"""Wave 04 S6+S7 schema: constraint hardening, diagnostics, outbound audit, AI crosscheck, and field review.

Revision ID: 0007_wave04_s6_s7
Revises: 0006_wave03_fixes
Create Date: 2026-12-01 15:30:00

"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0007_wave04_s6_s7"
down_revision: Union[str, None] = "0006_wave03_fixes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _table_exists(conn: sa.Connection, table_name: str) -> bool:
    return bool(
        conn.execute(
            sa.text(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM information_schema.tables
                    WHERE table_schema = current_schema()
                      AND table_name = :table_name
                )
                """
            ),
            {"table_name": table_name},
        ).scalar_one()
    )


def _column_exists(conn: sa.Connection, table_name: str, column_name: str) -> bool:
    return bool(
        conn.execute(
            sa.text(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM information_schema.columns
                    WHERE table_schema = current_schema()
                      AND table_name = :table_name
                      AND column_name = :column_name
                )
                """
            ),
            {"table_name": table_name, "column_name": column_name},
        ).scalar_one()
    )


def _drop_column_check_constraints(conn: sa.Connection, table_name: str, column_name: str) -> None:
    rows = conn.execute(
        sa.text(
            """
            SELECT c.conname
            FROM pg_constraint c
            JOIN pg_class t ON t.oid = c.conrelid
            JOIN pg_namespace n ON n.oid = t.relnamespace
            JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY(c.conkey)
            WHERE n.nspname = current_schema()
              AND t.relname = :table_name
              AND c.contype = 'c'
              AND a.attname = :column_name
            """
        ),
        {"table_name": table_name, "column_name": column_name},
    ).scalars().all()
    for conname in rows:
        quoted_table = conn.dialect.identifier_preparer.quote(table_name)
        quoted_con = conn.dialect.identifier_preparer.quote(str(conname))
        conn.exec_driver_sql(f"ALTER TABLE {quoted_table} DROP CONSTRAINT IF EXISTS {quoted_con};")


def upgrade() -> None:
    conn = op.get_bind()

    # 1. Pre-migration data inventory & guards (fail loudly, never auto-fix ownership)
    invalid_roles = conn.execute(
        sa.text(
            """
            SELECT role, COUNT(*) AS cnt
            FROM users
            WHERE role IS NULL OR role NOT IN ('analyst', 'reviewer')
            GROUP BY role
            ORDER BY role
            """
        )
    ).all()
    if invalid_roles:
        raise RuntimeError(
            f"Migration 0007 aborted: unexpected users.role values found: {[(r[0], int(r[1])) for r in invalid_roles]}"
        )

    orphan_conv = int(
        conn.execute(
            sa.text(
                """
                SELECT COUNT(*)
                FROM turn_snapshot ts
                LEFT JOIN conversation c ON c.conversation_id = ts.conversation_id
                WHERE c.conversation_id IS NULL
                """
            )
        ).scalar_one()
    )
    if orphan_conv:
        raise RuntimeError(
            f"Migration 0007 aborted: {orphan_conv} turn_snapshot rows reference missing conversation"
        )

    msg_mismatch = int(
        conn.execute(
            sa.text(
                """
                SELECT COUNT(*)
                FROM turn_snapshot ts
                LEFT JOIN message m
                  ON m.conversation_id = ts.conversation_id
                 AND m.message_id = ts.message_id
                WHERE m.message_id IS NULL
                """
            )
        ).scalar_one()
    )
    if msg_mismatch:
        raise RuntimeError(
            f"Migration 0007 aborted: {msg_mismatch} turn_snapshot rows have mismatched (conversation_id, message_id)"
        )

    has_ts_case_id = _column_exists(conn, "turn_snapshot", "case_id")
    if has_ts_case_id:
        case_mismatch = int(
            conn.execute(
                sa.text(
                    """
                    SELECT COUNT(*)
                    FROM turn_snapshot ts
                    JOIN conversation c ON c.conversation_id = ts.conversation_id
                    WHERE ts.case_id IS NULL OR ts.case_id <> c.case_id
                    """
                )
            ).scalar_one()
        )
        if case_mismatch:
            raise RuntimeError(
                f"Migration 0007 aborted: {case_mismatch} turn_snapshot rows have case_id mismatched with conversation.case_id"
            )

    # 2. Harden users.role CHECK constraint (never seed any reviewer account)
    _drop_column_check_constraints(conn, "users", "role")
    op.execute(
        """
        ALTER TABLE users
            ADD CONSTRAINT chk_users_role CHECK (role IN ('analyst', 'reviewer'));
        """
    )

    # 3. Harden conversation & turn_snapshot composite case ownership FK
    op.execute(
        """
        ALTER TABLE conversation
            ADD CONSTRAINT uq_conversation_case_conv UNIQUE (case_id, conversation_id);
        """
    )
    if not has_ts_case_id:
        op.execute("ALTER TABLE turn_snapshot ADD COLUMN case_id BIGINT;")
        op.execute(
            """
            UPDATE turn_snapshot ts
            SET case_id = c.case_id
            FROM conversation c
            WHERE c.conversation_id = ts.conversation_id;
            """
        )
        op.execute("ALTER TABLE turn_snapshot ALTER COLUMN case_id SET NOT NULL;")
    else:
        op.execute("ALTER TABLE turn_snapshot ALTER COLUMN case_id SET NOT NULL;")

    op.execute(
        """
        ALTER TABLE turn_snapshot
            ADD CONSTRAINT fk_turn_snapshot_case_conv
            FOREIGN KEY (case_id, conversation_id)
            REFERENCES conversation (case_id, conversation_id);
        """
    )

    # 4. Extend evidence_token.kind CHECK constraint
    _drop_column_check_constraints(conn, "evidence_token", "kind")
    op.execute(
        """
        ALTER TABLE evidence_token
            ADD CONSTRAINT chk_evidence_token_kind
            CHECK (kind IN ('excel_cell', 'clause', 'case_fact', 'neighbor_chunk'));
        """
    )

    # 5. Extend assessment_case with workflow_version and pending_building_clarification
    if not _column_exists(conn, "assessment_case", "workflow_version"):
        op.execute(
            """
            ALTER TABLE assessment_case
                ADD COLUMN workflow_version TEXT NOT NULL DEFAULT 's3'
                CONSTRAINT chk_assessment_case_workflow_version CHECK (btrim(workflow_version) <> '');
            """
        )
    if not _column_exists(conn, "assessment_case", "pending_building_clarification"):
        op.execute(
            """
            ALTER TABLE assessment_case
                ADD COLUMN pending_building_clarification JSONB;
            """
        )

    # 6. Prototype diagnostic store (isolated from formal inference_result & backtest_run)
    op.execute(
        """
        CREATE TABLE case_inference_diagnostic (
            diagnostic_id  BIGSERIAL PRIMARY KEY,
            case_id        BIGINT NOT NULL REFERENCES assessment_case(case_id) ON DELETE CASCADE,
            fact_version   INTEGER NOT NULL CHECK (fact_version > 0),
            track          TEXT NOT NULL CHECK (track IN ('safety', 'repair_fund')),
            publish_id     BIGINT REFERENCES governance_publish(publish_id),
            rule_version   TEXT NOT NULL CHECK (btrim(rule_version) <> ''),
            evidence_refs  JSONB NOT NULL DEFAULT '[]'::jsonb,
            mode           TEXT NOT NULL CHECK (mode IN ('rule_only', 'rejected_unverified')),
            reason_code    TEXT NOT NULL CHECK (btrim(reason_code) <> ''),
            payload        JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_case_inf_diag_case_ver_track UNIQUE (case_id, fact_version, track)
        );
        CREATE INDEX idx_case_inf_diag_case_ver
            ON case_inference_diagnostic (case_id, fact_version);
        """
    )

    # 7. Outbound gateway audit log (no raw prompt, sensitive content, or reasoning_content)
    op.execute(
        """
        CREATE TABLE outbound_audit (
            audit_id       BIGSERIAL PRIMARY KEY,
            case_id        BIGINT REFERENCES assessment_case(case_id) ON DELETE SET NULL,
            track          TEXT,
            fact_version   INTEGER,
            publish_id     BIGINT,
            input_scope    TEXT NOT NULL CHECK (btrim(input_scope) <> ''),
            auth_ref       TEXT,
            recipient      TEXT NOT NULL CHECK (btrim(recipient) <> ''),
            policy_version TEXT NOT NULL CHECK (btrim(policy_version) <> ''),
            bundle_sha256  TEXT,
            allowed        BOOLEAN NOT NULL,
            reason_code    TEXT NOT NULL CHECK (btrim(reason_code) <> ''),
            created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX idx_outbound_audit_case
            ON outbound_audit (case_id, created_at DESC);
        CREATE INDEX idx_outbound_audit_bundle
            ON outbound_audit (bundle_sha256)
            WHERE bundle_sha256 IS NOT NULL;
        """
    )

    # 8. AI A/B crosscheck run table (idempotent per input + model/prompt + output digests)
    op.execute(
        """
        CREATE TABLE ai_crosscheck_run (
            run_id            BIGSERIAL PRIMARY KEY,
            case_id           BIGINT NOT NULL REFERENCES assessment_case(case_id) ON DELETE CASCADE,
            track             TEXT NOT NULL CHECK (track IN ('safety', 'repair_fund')),
            publish_id        BIGINT REFERENCES governance_publish(publish_id),
            fact_version      INTEGER NOT NULL CHECK (fact_version > 0),
            input_scope       TEXT NOT NULL CHECK (btrim(input_scope) <> ''),
            auth_ref          TEXT,
            policy_version    TEXT NOT NULL CHECK (btrim(policy_version) <> ''),
            outbound_audit_id BIGINT REFERENCES outbound_audit(audit_id) ON DELETE SET NULL,
            bundle_sha256     TEXT NOT NULL CHECK (btrim(bundle_sha256) <> ''),
            model_a           TEXT,
            prompt_version_a  TEXT,
            digest_a          TEXT,
            finish_reason_a   TEXT,
            model_b           TEXT,
            prompt_version_b  TEXT,
            digest_b          TEXT,
            finish_reason_b   TEXT,
            comparisons       JSONB NOT NULL DEFAULT '[]'::jsonb,
            summary           JSONB NOT NULL DEFAULT '{}'::jsonb,
            status            TEXT NOT NULL CHECK (btrim(status) <> ''),
            created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_ai_crosscheck_idempotent UNIQUE NULLS NOT DISTINCT (
                case_id,
                fact_version,
                track,
                bundle_sha256,
                model_a,
                prompt_version_a,
                digest_a,
                model_b,
                prompt_version_b,
                digest_b
            )
        );
        CREATE INDEX idx_ai_crosscheck_case_ver
            ON ai_crosscheck_run (case_id, fact_version, track, created_at DESC);
        """
    )

    # 9. Field review table (append-only; report_revision.review_status='unreviewed' stays unchanged)
    if not _table_exists(conn, "field_review"):
        op.execute(
            """
            CREATE TABLE field_review (
                review_id        BIGSERIAL PRIMARY KEY,
                revision_id      BIGINT NOT NULL REFERENCES report_revision(revision_id) ON DELETE CASCADE,
                case_id          BIGINT NOT NULL REFERENCES assessment_case(case_id) ON DELETE CASCADE,
                track            TEXT NOT NULL CHECK (track IN ('safety', 'repair_fund')),
                verdict          TEXT NOT NULL CHECK (verdict IN ('agree', 'modify')),
                final_grade      TEXT,
                reason           TEXT,
                review_kind      TEXT NOT NULL DEFAULT 'test' CHECK (review_kind IN ('test', 'real')),
                reviewer_user_id BIGINT NOT NULL REFERENCES users(user_id),
                reviewer         TEXT NOT NULL CHECK (btrim(reviewer) <> ''),
                org_code         TEXT NOT NULL CHECK (btrim(org_code) <> ''),
                reviewed_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
                CONSTRAINT chk_field_review_modify_reason CHECK (
                    verdict <> 'modify' OR (reason IS NOT NULL AND btrim(reason) <> '')
                )
            );
            CREATE INDEX idx_field_review_rev_track
                ON field_review (revision_id, track, reviewed_at DESC);
            CREATE INDEX idx_field_review_case_kind
                ON field_review (case_id, revision_id, review_kind, track);
            """
        )

    # 10. Indexes for SSE event replay and report render job claiming/lookup
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_case_event_case_event_id
            ON case_event (case_id, event_id);
        CREATE INDEX IF NOT EXISTS idx_report_render_job_rev_job
            ON report_render_job (revision_id, job_id DESC);
        CREATE INDEX IF NOT EXISTS idx_report_render_job_pending
            ON report_render_job (job_id)
            WHERE status = 'pending';
        CREATE INDEX IF NOT EXISTS idx_report_revision_case_rev_desc
            ON report_revision (case_id, revision_no DESC);
        """
    )


def downgrade() -> None:
    conn = op.get_bind()

    op.execute("DROP INDEX IF EXISTS idx_report_revision_case_rev_desc;")
    op.execute("DROP INDEX IF EXISTS idx_report_render_job_pending;")
    op.execute("DROP INDEX IF EXISTS idx_report_render_job_rev_job;")
    op.execute("DROP INDEX IF EXISTS idx_case_event_case_event_id;")

    op.execute("DROP TABLE IF EXISTS field_review;")
    op.execute("DROP TABLE IF EXISTS ai_crosscheck_run;")
    op.execute("DROP TABLE IF EXISTS outbound_audit;")
    op.execute("DROP TABLE IF EXISTS case_inference_diagnostic;")

    op.execute(
        """
        ALTER TABLE assessment_case
            DROP CONSTRAINT IF EXISTS chk_assessment_case_workflow_version,
            DROP COLUMN IF EXISTS pending_building_clarification,
            DROP COLUMN IF EXISTS workflow_version;
        """
    )

    _drop_column_check_constraints(conn, "evidence_token", "kind")
    op.execute(
        """
        ALTER TABLE evidence_token
            ADD CONSTRAINT evidence_token_kind_check
            CHECK (kind IN ('excel_cell', 'clause'));
        """
    )

    op.execute(
        """
        ALTER TABLE turn_snapshot
            DROP CONSTRAINT IF EXISTS fk_turn_snapshot_case_conv;
        """
    )
    op.execute(
        """
        ALTER TABLE conversation
            DROP CONSTRAINT IF EXISTS uq_conversation_case_conv;
        """
    )

    _drop_column_check_constraints(conn, "users", "role")

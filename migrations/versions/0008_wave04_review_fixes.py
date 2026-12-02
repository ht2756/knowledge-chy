"""Bind online standard citations to retained human-review ledgers.

Revision ID: 0008_wave04_review_fixes
Revises: 0007_wave04_s6_s7
"""
from alembic import op

revision = "0008_wave04_review_fixes"
down_revision = "0007_wave04_s6_s7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE standard_review_ledger (
            ledger_sha256 TEXT PRIMARY KEY CHECK (ledger_sha256 ~ '^[0-9a-f]{64}$'),
            ledger_raw TEXT NOT NULL,
            edition_id TEXT NOT NULL REFERENCES standard_edition(edition_id),
            edition_version TEXT NOT NULL CHECK (btrim(edition_version) <> ''),
            standard_code TEXT NOT NULL CHECK (btrim(standard_code) <> ''),
            doc_sha256 TEXT NOT NULL CHECK (doc_sha256 ~ '^[0-9a-f]{64}$'),
            review_kind TEXT NOT NULL CHECK (review_kind IN ('human', 'synthetic')),
            imported_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            revoked_at TIMESTAMPTZ,
            CONSTRAINT chk_standard_review_digest CHECK (
                ledger_sha256 = encode(sha256(convert_to(ledger_raw, 'UTF8')), 'hex')
            )
        );
        CREATE FUNCTION protect_standard_review_ledger() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF ROW(NEW.ledger_sha256, NEW.ledger_raw, NEW.edition_id, NEW.edition_version,
                   NEW.standard_code, NEW.doc_sha256, NEW.review_kind, NEW.imported_at)
               IS DISTINCT FROM
               ROW(OLD.ledger_sha256, OLD.ledger_raw, OLD.edition_id, OLD.edition_version,
                   OLD.standard_code, OLD.doc_sha256, OLD.review_kind, OLD.imported_at)
               OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at)
            THEN
                RAISE EXCEPTION 'review ledger is immutable; register a new approved ledger';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER protect_standard_review_ledger
            BEFORE UPDATE ON standard_review_ledger
            FOR EACH ROW EXECUTE FUNCTION protect_standard_review_ledger();
        ALTER TABLE clauses
            ADD COLUMN review_ledger_sha256 TEXT REFERENCES standard_review_ledger(ledger_sha256),
            ADD COLUMN review_text_sha256 TEXT CHECK (review_text_sha256 ~ '^[0-9a-f]{64}$');

        -- Existing booleans do not establish human review. Frozen revisions and
        -- their stored files remain historical artifacts and are never rewritten.
        UPDATE standard_edition SET review_status = 'pending'
        WHERE edition_id IN (SELECT edition_id FROM clauses WHERE transcription_verified);
        UPDATE clauses SET transcription_verified = false WHERE transcription_verified;
        ALTER TABLE clauses ADD CONSTRAINT chk_clause_review_required CHECK (
            NOT transcription_verified OR
            (review_ledger_sha256 IS NOT NULL AND review_text_sha256 IS NOT NULL)
        );
    """)


def downgrade() -> None:
    op.execute("""
        UPDATE clauses SET transcription_verified = false WHERE transcription_verified;
        ALTER TABLE clauses DROP CONSTRAINT chk_clause_review_required,
            DROP COLUMN review_ledger_sha256, DROP COLUMN review_text_sha256;
        DROP TABLE standard_review_ledger;
        DROP FUNCTION protect_standard_review_ledger();
    """)

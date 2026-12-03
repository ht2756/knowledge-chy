"""Standards full pipeline schema: clause metadata, tables, citations, diffs, topic map, and kb_chunk table view.

Revision ID: 0010_standards_full_pipeline
Revises: 0009_building_address
Create Date: 2026-12-03 14:30:00

"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0010_standards_full_pipeline"
down_revision: Union[str, None] = "0009_building_address"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _find_kb_chunk_corpus_view_constraints(conn: sa.Connection) -> list[str]:
    return [
        str(name)
        for name in conn.execute(
            sa.text(
                """
                SELECT c.conname
                FROM pg_constraint c
                JOIN pg_class t ON t.oid = c.conrelid
                JOIN pg_namespace n ON n.oid = t.relnamespace
                WHERE n.nspname = current_schema()
                  AND t.relname = 'kb_chunk'
                  AND c.contype = 'c'
                  AND pg_get_constraintdef(c.oid) ILIKE '%case%'
                  AND pg_get_constraintdef(c.oid) ILIKE '%standard%'
                  AND pg_get_constraintdef(c.oid) ILIKE '%clause%'
                """
            )
        ).scalars().all()
    ]


def upgrade() -> None:
    conn = op.get_bind()

    # 1. Extend clauses (preserving 0008 standard_review_ledger, protect_standard_review_ledger(),
    #    and chk_clause_review_required intact)
    op.execute(
        """
        ALTER TABLE clauses
            ADD COLUMN IF NOT EXISTS text_part TEXT NOT NULL DEFAULT '正文',
            ADD COLUMN IF NOT EXISTS source_pdf_sha256 TEXT,
            ADD COLUMN IF NOT EXISTS clause_text_sha256 TEXT,
            ADD COLUMN IF NOT EXISTS book_page_from TEXT,
            ADD COLUMN IF NOT EXISTS book_page_to TEXT,
            ADD COLUMN IF NOT EXISTS page_spans JSONB NOT NULL DEFAULT '[]'::jsonb,
            ADD COLUMN IF NOT EXISTS synthetic_id BOOLEAN NOT NULL DEFAULT false,
            ADD COLUMN IF NOT EXISTS verification_tier TEXT NOT NULL DEFAULT 'nav_only',
            ADD COLUMN IF NOT EXISTS extractor_version TEXT;
        """
    )
    op.execute(
        """
        ALTER TABLE clauses
            DROP CONSTRAINT IF EXISTS chk_clauses_verification_tier,
            ADD CONSTRAINT chk_clauses_verification_tier
                CHECK (verification_tier IN ('nav_only', 'verified_citable'));
        UPDATE clauses
        SET verification_tier = 'verified_citable'
        WHERE transcription_verified = true;
        """
    )
    op.execute(
        """
        DO $$
        DECLARE
            dup_summary TEXT;
        BEGIN
            SELECT string_agg(
                format('(%s, %s, %s) count=%s', edition_id, clause_no, text_part, cnt),
                '; '
                ORDER BY edition_id, clause_no, text_part
            )
            INTO dup_summary
            FROM (
                SELECT edition_id, clause_no, text_part, COUNT(*) AS cnt
                FROM clauses
                GROUP BY 1, 2, 3
                HAVING COUNT(*) > 1
            ) dups;

            IF dup_summary IS NOT NULL THEN
                RAISE EXCEPTION
                    'Migration 0010 aborted: duplicate (edition_id, clause_no, text_part) rows in clauses: %',
                    dup_summary;
            END IF;
        END
        $$;
        ALTER TABLE clauses
            ADD CONSTRAINT uq_clauses_edition_no_part
                UNIQUE (edition_id, clause_no, text_part);
        """
    )

    # 2. New standards pipeline tables
    op.execute(
        """
        CREATE TABLE clause_tables (
            table_id          TEXT PRIMARY KEY,
            edition_id        TEXT NOT NULL REFERENCES standard_edition(edition_id),
            clause_id         TEXT REFERENCES clauses(clause_id),
            parent_clause_no  TEXT,
            table_no          TEXT NOT NULL,
            title             TEXT,
            text_part         TEXT NOT NULL DEFAULT '正文',
            page_from         INTEGER,
            page_to           INTEGER,
            headers_json      JSONB NOT NULL DEFAULT '[]'::jsonb,
            rows_json         JSONB NOT NULL DEFAULT '[]'::jsonb,
            markdown          TEXT NOT NULL,
            units             JSONB NOT NULL DEFAULT '[]'::jsonb,
            footnotes         JSONB NOT NULL DEFAULT '[]'::jsonb,
            bbox              JSONB,
            source_pdf_sha256 TEXT,
            needs_review      BOOLEAN NOT NULL DEFAULT false,
            extractor_version TEXT,
            CONSTRAINT uq_clause_tables_edition_part_no_page
                UNIQUE NULLS NOT DISTINCT (edition_id, text_part, table_no, page_from)
        );
        CREATE INDEX idx_clause_tables_edition_id ON clause_tables (edition_id);
        CREATE INDEX idx_clause_tables_edition_no ON clause_tables (edition_id, table_no);
        CREATE INDEX idx_clause_tables_clause_id
            ON clause_tables (clause_id) WHERE clause_id IS NOT NULL;
        """
    )

    op.execute(
        """
        CREATE TABLE inspection_clause_citations (
            id                BIGSERIAL PRIMARY KEY,
            inspection_id     TEXT NOT NULL REFERENCES inspections(inspection_id) ON DELETE CASCADE,
            source_column     TEXT NOT NULL,
            edition_id        TEXT REFERENCES standard_edition(edition_id),
            clause_no         TEXT,
            table_no          TEXT,
            cite_kind         TEXT NOT NULL
                              CONSTRAINT chk_icc_cite_kind CHECK (cite_kind IN ('clause', 'section', 'table')),
            raw_snippet       TEXT NOT NULL,
            match_status      TEXT NOT NULL
                              CONSTRAINT chk_icc_match_status CHECK (
                                  match_status IN ('matched', 'ambiguous', 'edition_missing', 'clause_not_in_db')
                              ),
            extractor_version TEXT NOT NULL,
            created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_icc_dedupe UNIQUE NULLS NOT DISTINCT (
                inspection_id, source_column, edition_id, clause_no, table_no, cite_kind, raw_snippet
            )
        );
        CREATE INDEX idx_icc_inspection_id ON inspection_clause_citations (inspection_id);
        CREATE INDEX idx_icc_edition_clause ON inspection_clause_citations (edition_id, clause_no);
        """
    )

    op.execute(
        """
        CREATE TABLE standard_version_diff (
            id             BIGSERIAL PRIMARY KEY,
            old_edition_id TEXT NOT NULL REFERENCES standard_edition(edition_id),
            new_edition_id TEXT NOT NULL REFERENCES standard_edition(edition_id),
            old_clause_no  TEXT,
            new_clause_no  TEXT,
            diff_type      TEXT NOT NULL
                           CONSTRAINT chk_svd_diff_type CHECK (
                               diff_type IN ('added', 'deleted', 'modified', 'renumbered', 'unchanged', 'unavailable')
                           ),
            summary        TEXT,
            similarity     NUMERIC,
            review_status  TEXT NOT NULL DEFAULT 'pending'
        );
        CREATE INDEX idx_svd_editions ON standard_version_diff (old_edition_id, new_edition_id);
        """
    )

    op.execute(
        """
        CREATE TABLE standard_topic_map (
            id                BIGSERIAL PRIMARY KEY,
            topic_key         TEXT NOT NULL,
            edition_id        TEXT NOT NULL REFERENCES standard_edition(edition_id),
            clause_id         TEXT REFERENCES clauses(clause_id),
            clause_no         TEXT,
            grade_system      TEXT,
            applies_condition JSONB NOT NULL DEFAULT '{}'::jsonb,
            review_status     TEXT NOT NULL DEFAULT 'pending',
            CONSTRAINT uq_standard_topic_map_key
                UNIQUE NULLS NOT DISTINCT (topic_key, edition_id, clause_no)
        );
        CREATE INDEX idx_stm_topic_edition ON standard_topic_map (topic_key, edition_id);
        """
    )

    # 3. Dynamically replace 0005 anonymous kb_chunk corpus/view CHECK constraint
    #    to also allow corpus='standard' with view='table' and nullable clause_id/clause_no.
    constraint_names = _find_kb_chunk_corpus_view_constraints(conn)
    if not constraint_names:
        raise RuntimeError(
            "Migration 0010 aborted: expected kb_chunk corpus/view CHECK constraint not found"
        )
    for conname in constraint_names:
        quoted_con = conn.dialect.identifier_preparer.quote(conname)
        conn.exec_driver_sql(f"ALTER TABLE kb_chunk DROP CONSTRAINT {quoted_con};")

    op.execute(
        """
        ALTER TABLE kb_chunk
            ADD CONSTRAINT chk_kb_chunk_corpus_view CHECK (
                (
                    corpus = 'case'
                    AND view IN ('summary', 'observation', 'suggestion')
                    AND inspection_id IS NOT NULL
                    AND track IS NOT NULL
                    AND building_id IS NOT NULL
                    AND org_code IS NOT NULL
                    AND btrim(org_code) <> ''
                    AND NOT citable
                    AND clause_id IS NULL
                    AND edition_id IS NULL
                    AND text_part IS NULL
                )
                OR (
                    corpus = 'standard'
                    AND view IN ('clause', 'table')
                    AND edition_id IS NOT NULL
                    AND text_part IS NOT NULL
                    AND (NOT citable OR text_part = '正文')
                    AND building_id IS NULL
                    AND track IS NULL
                    AND inspection_id IS NULL
                    AND org_code IS NULL
                    AND (
                        view = 'table'
                        OR (clause_id IS NOT NULL AND clause_no IS NOT NULL)
                    )
                )
            );
        """
    )


def downgrade() -> None:
    conn = op.get_bind()

    # Restore original 0005 kb_chunk corpus/view CHECK constraint
    op.execute(
        """
        DELETE FROM kb_embedding
        WHERE chunk_id IN (
            SELECT chunk_id FROM kb_chunk WHERE corpus = 'standard' AND view = 'table'
        );
        DELETE FROM kb_chunk WHERE corpus = 'standard' AND view = 'table';
        """
    )
    op.execute("ALTER TABLE kb_chunk DROP CONSTRAINT IF EXISTS chk_kb_chunk_corpus_view;")
    for conname in _find_kb_chunk_corpus_view_constraints(conn):
        quoted_con = conn.dialect.identifier_preparer.quote(conname)
        conn.exec_driver_sql(f"ALTER TABLE kb_chunk DROP CONSTRAINT IF EXISTS {quoted_con};")

    op.execute(
        """
        ALTER TABLE kb_chunk
            ADD CHECK (
                (
                    corpus = 'case'
                    AND view IN ('summary', 'observation', 'suggestion')
                    AND inspection_id IS NOT NULL
                    AND track IS NOT NULL
                    AND building_id IS NOT NULL
                    AND org_code IS NOT NULL
                    AND btrim(org_code) <> ''
                    AND NOT citable
                    AND clause_id IS NULL
                    AND edition_id IS NULL
                    AND text_part IS NULL
                )
                OR (
                    corpus = 'standard'
                    AND view = 'clause'
                    AND edition_id IS NOT NULL
                    AND clause_id IS NOT NULL
                    AND clause_no IS NOT NULL
                    AND text_part IS NOT NULL
                    AND (NOT citable OR text_part = '正文')
                    AND building_id IS NULL
                    AND track IS NULL
                    AND inspection_id IS NULL
                    AND org_code IS NULL
                )
            );
        """
    )

    op.execute("DROP TABLE IF EXISTS standard_topic_map;")
    op.execute("DROP TABLE IF EXISTS standard_version_diff;")
    op.execute("DROP TABLE IF EXISTS inspection_clause_citations;")
    op.execute("DROP TABLE IF EXISTS clause_tables;")

    op.execute(
        """
        ALTER TABLE clauses
            DROP CONSTRAINT IF EXISTS uq_clauses_edition_no_part,
            DROP CONSTRAINT IF EXISTS chk_clauses_verification_tier,
            DROP COLUMN IF EXISTS extractor_version,
            DROP COLUMN IF EXISTS verification_tier,
            DROP COLUMN IF EXISTS synthetic_id,
            DROP COLUMN IF EXISTS page_spans,
            DROP COLUMN IF EXISTS book_page_to,
            DROP COLUMN IF EXISTS book_page_from,
            DROP COLUMN IF EXISTS clause_text_sha256,
            DROP COLUMN IF EXISTS source_pdf_sha256;
        """
    )

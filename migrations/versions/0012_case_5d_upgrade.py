"""Case 5D upgrade: five-dimension inspection profile, conclusion votes, conflict audit, and case-scoped retrieval.

Revision ID: 0012_case_5d_upgrade
Revises: 0011_standards_retrieval_v2
Create Date: 2026-12-04 16:00:00

Purely additive upgrade with a fully reversible downgrade. The ``vector``
extension schema is resolved dynamically (never hardcoded) so that projects
whose extensions live outside ``public`` keep working; every table and
constraint lookup is scoped to ``current_schema()``.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0012_case_5d_upgrade"
down_revision: Union[str, None] = "0011_standards_retrieval_v2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Tables that carried the narrow ``track IN ('safety','repair_fund')`` check.
TRACK_TABLES = (
    "backtest_run",
    "case_inference_diagnostic",
    "ai_crosscheck_run",
    "field_review",
)

TRACK_VALUES_5D = (
    "'safety'",
    "'seismic'",
    "'comprehensive'",
    "'dangerous'",
    "'repair_fund'",
    "'repair_scope'",
    "'safety_assessment'",
    "'condition_grade'",
    "'unified'",
)

INSPECTIONS_ADDED_COLUMNS = (
    "ingest_status",
    "usage_status",
    "return_date",
    "zhuang_id",
    "unique_code",
    "structure_type",
    "build_year",
    "build_year_era",
    "floors_count",
    "building_category",
    "building_area",
    "actual_use",
    "design_use",
    "history_status",
    "appraisal_slug",
    "effective_date",
    "detection_year",
    "basis_raw",
    "seismic_basis_raw",
    "standard_edition_ids",
    "edition_era",
    "has_mapped_conclusion",
    "damage_desc_clean",
    "damage_leakage_stripped",
    "damage_pointer_stripped",
    "defect_tags",
    "suggestion_text",
    "conclusion_explain",
    "check_rating_raw",
)

KB_CHUNK_ADDED_COLUMNS = (
    "org_scope",
    "effective_date",
    "detection_year",
    "appraisal_slug",
    "display_content",
)

KB_CHUNK_CASE_INVALID_PREDICATE = """
    corpus = 'case'
    AND (
        inspection_id IS NULL
        OR track IS NULL
        OR building_id IS NULL
        OR org_code IS NULL
        OR btrim(org_code) = ''
        OR view NOT IN ('summary', 'observation', 'suggestion')
    )
"""


def _vector_schema(conn: sa.Connection) -> str:
    """Return the quoted schema holding the vector extension."""
    vec_schema = conn.execute(
        sa.text(
            """
            SELECT quote_ident(n.nspname)
            FROM pg_catalog.pg_extension e
            JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
            WHERE e.extname = 'vector'
            """
        )
    ).scalar_one_or_none()
    if vec_schema is None:
        raise RuntimeError(
            "Migration 0012 aborted: pgvector extension 'vector' is not installed"
        )
    return str(vec_schema)


def _table_exists(conn: sa.Connection, table_name: str) -> bool:
    return bool(
        conn.execute(
            sa.text(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM pg_catalog.pg_class c
                    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = current_schema()
                      AND c.relname = :table_name
                      AND c.relkind IN ('r', 'p')
                )
                """
            ),
            {"table_name": table_name},
        ).scalar_one()
    )


def _find_track_constraints(conn: sa.Connection, table_name: str) -> list[str]:
    """Find anonymous/legacy track CHECK constraints containing old track values."""
    return [
        str(name)
        for name in conn.execute(
            sa.text(
                """
                SELECT c.conname
                FROM pg_catalog.pg_constraint c
                JOIN pg_catalog.pg_class t ON t.oid = c.conrelid
                JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace
                WHERE n.nspname = current_schema()
                  AND t.relname = :table_name
                  AND c.contype = 'c'
                  AND pg_get_constraintdef(c.oid) ILIKE '%track%'
                  AND pg_get_constraintdef(c.oid) ILIKE '%safety%'
                  AND pg_get_constraintdef(c.oid) ILIKE '%repair_fund%'
                """
            ),
            {"table_name": table_name},
        ).scalars().all()
    ]


def _find_kb_chunk_snapshot_fks(conn: sa.Connection) -> list[str]:
    """Find the FK(s) from kb_chunk to published_timeline_snapshot."""
    return [
        str(name)
        for name in conn.execute(
            sa.text(
                """
                SELECT c.conname
                FROM pg_catalog.pg_constraint c
                JOIN pg_catalog.pg_class t ON t.oid = c.conrelid
                JOIN pg_catalog.pg_class ft ON ft.oid = c.confrelid
                JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace
                WHERE n.nspname = current_schema()
                  AND t.relname = 'kb_chunk'
                  AND ft.relname = 'published_timeline_snapshot'
                  AND c.contype = 'f'
                """
            )
        ).scalars().all()
    ]


def _find_kb_embedding_chunk_fks(conn: sa.Connection) -> list[str]:
    """Find the FK(s) from kb_embedding to kb_chunk."""
    return [
        str(name)
        for name in conn.execute(
            sa.text(
                """
                SELECT c.conname
                FROM pg_catalog.pg_constraint c
                JOIN pg_catalog.pg_class t ON t.oid = c.conrelid
                JOIN pg_catalog.pg_class ft ON ft.oid = c.confrelid
                JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace
                WHERE n.nspname = current_schema()
                  AND t.relname = 'kb_embedding'
                  AND ft.relname = 'kb_chunk'
                  AND c.contype = 'f'
                """
            )
        ).scalars().all()
    ]


def _drop_constraint(conn: sa.Connection, table_name: str, conname: str) -> None:
    quoted_table = conn.dialect.identifier_preparer.quote(table_name)
    quoted_con = conn.dialect.identifier_preparer.quote(conname)
    conn.exec_driver_sql(
        f"ALTER TABLE {quoted_table} DROP CONSTRAINT IF EXISTS {quoted_con};"
    )


def upgrade() -> None:
    vec_schema = _vector_schema(op.get_bind())
    conn = op.get_bind()

    # ------------------------------------------------------------------
    # A. Extend inspections in place with the 5D profile and gate columns.
    # ------------------------------------------------------------------
    op.execute(
        """
        ALTER TABLE inspections
            ADD COLUMN IF NOT EXISTS ingest_status TEXT NOT NULL DEFAULT 'active',
            ADD COLUMN IF NOT EXISTS usage_status TEXT,
            ADD COLUMN IF NOT EXISTS return_date DATE,
            ADD COLUMN IF NOT EXISTS zhuang_id TEXT,
            ADD COLUMN IF NOT EXISTS unique_code TEXT,
            ADD COLUMN IF NOT EXISTS structure_type TEXT,
            ADD COLUMN IF NOT EXISTS build_year INTEGER,
            ADD COLUMN IF NOT EXISTS build_year_era TEXT,
            ADD COLUMN IF NOT EXISTS floors_count INTEGER,
            ADD COLUMN IF NOT EXISTS building_category TEXT,
            ADD COLUMN IF NOT EXISTS building_area NUMERIC,
            ADD COLUMN IF NOT EXISTS actual_use TEXT,
            ADD COLUMN IF NOT EXISTS design_use TEXT,
            ADD COLUMN IF NOT EXISTS history_status TEXT,
            ADD COLUMN IF NOT EXISTS appraisal_slug TEXT,
            ADD COLUMN IF NOT EXISTS effective_date DATE,
            ADD COLUMN IF NOT EXISTS detection_year INTEGER,
            ADD COLUMN IF NOT EXISTS basis_raw TEXT,
            ADD COLUMN IF NOT EXISTS seismic_basis_raw TEXT,
            ADD COLUMN IF NOT EXISTS standard_edition_ids TEXT[] NOT NULL DEFAULT '{}'::text[],
            ADD COLUMN IF NOT EXISTS edition_era TEXT,
            ADD COLUMN IF NOT EXISTS has_mapped_conclusion BOOLEAN NOT NULL DEFAULT false,
            ADD COLUMN IF NOT EXISTS damage_desc_clean TEXT,
            ADD COLUMN IF NOT EXISTS damage_leakage_stripped BOOLEAN NOT NULL DEFAULT false,
            ADD COLUMN IF NOT EXISTS damage_pointer_stripped BOOLEAN NOT NULL DEFAULT false,
            ADD COLUMN IF NOT EXISTS defect_tags TEXT[] NOT NULL DEFAULT '{}'::text[],
            ADD COLUMN IF NOT EXISTS suggestion_text TEXT,
            ADD COLUMN IF NOT EXISTS conclusion_explain TEXT,
            ADD COLUMN IF NOT EXISTS check_rating_raw TEXT;
        """
    )
    op.execute(
        """
        ALTER TABLE inspections
            DROP CONSTRAINT IF EXISTS chk_inspections_ingest_status,
            ADD CONSTRAINT chk_inspections_ingest_status
                CHECK (ingest_status IN (
                    'active',
                    'excluded_shell',
                    'excluded_inactive',
                    'excluded_returned'
                ));
        """
    )
    op.execute(
        """
        COMMENT ON COLUMN inspections.ingest_status IS
            'M1b reclassifies the pre-existing 4,000 rows; the schema default active is not a classification';
        """
    )
    op.execute(
        """
        UPDATE inspections
        SET effective_date = COALESCE(detection_end, detection_date);
        """
    )
    op.execute(
        """
        UPDATE inspections
        SET detection_year = EXTRACT(YEAR FROM effective_date)::int
        WHERE effective_date IS NOT NULL;
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_inspections_ingest_scope_org
            ON inspections (ingest_status, org_scope, org_code);
        CREATE INDEX IF NOT EXISTS idx_inspections_zhuang_date
            ON inspections (zhuang_id, detection_date);
        CREATE INDEX IF NOT EXISTS idx_inspections_defect_tags
            ON inspections USING gin (defect_tags);
        """
    )

    # ------------------------------------------------------------------
    # B. Conflict audit and per-axis conclusion votes.
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS case_conflict_audit (
            conflict_group_id BIGSERIAL PRIMARY KEY,
            batch_id          BIGINT REFERENCES import_batch(batch_id),
            conflict_type     TEXT NOT NULL
                              CONSTRAINT chk_case_conflict_audit_type CHECK (
                                  conflict_type IN ('same_day_axis_conflict', 'identity_conflict')
                              ),
            building_key      TEXT NOT NULL,
            detection_date    DATE,
            axis              TEXT,
            inspection_ids    TEXT[] NOT NULL,
            grades            TEXT[] NOT NULL DEFAULT '{}'::text[],
            detail            JSONB NOT NULL DEFAULT '{}'::jsonb,
            review_status     TEXT NOT NULL DEFAULT 'pending'
                              CONSTRAINT chk_case_conflict_audit_review_status CHECK (
                                  review_status IN ('pending', 'resolved', 'ignored')
                              ),
            created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX IF NOT EXISTS idx_case_conflict_audit_building_axis
            ON case_conflict_audit (building_key, detection_date, axis);
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS inspection_conclusions (
            inspection_id     TEXT NOT NULL REFERENCES inspections(inspection_id) ON DELETE CASCADE,
            axis              TEXT NOT NULL
                              CONSTRAINT chk_inspection_conclusions_axis CHECK (
                                  axis IN (
                                      'safety',
                                      'seismic',
                                      'comprehensive',
                                      'dangerous',
                                      'repair_fund',
                                      'repair_scope',
                                      'safety_assessment',
                                      'condition_grade'
                                  )
                              ),
            status            TEXT NOT NULL
                              CONSTRAINT chk_inspection_conclusions_status CHECK (
                                  status IN ('mapped', 'unmapped', 'missing', 'conflict')
                              ),
            grade_code        TEXT,
            grade_level       TEXT,
            grade_raw         TEXT,
            source_column     TEXT,
            edition_id        TEXT,
            edition_freshness TEXT NOT NULL DEFAULT 'unknown'
                              CONSTRAINT chk_inspection_conclusions_freshness CHECK (
                                  edition_freshness IN ('current', 'legacy', 'unknown')
                              ),
            vote_eligible     BOOLEAN NOT NULL DEFAULT false,
            conflict_group_id BIGINT REFERENCES case_conflict_audit(conflict_group_id)
                              ON DELETE SET NULL,
            mapping_version   TEXT NOT NULL,
            updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (inspection_id, axis)
        );
        CREATE INDEX IF NOT EXISTS idx_inspection_conclusions_axis_status
            ON inspection_conclusions (
                axis,
                status,
                vote_eligible,
                edition_freshness,
                grade_code
            );
        """
    )

    # ------------------------------------------------------------------
    # C. Relax the track CHECK constraints to the 5D axis vocabulary.
    # ------------------------------------------------------------------
    track_values = ", ".join(TRACK_VALUES_5D)
    for table_name in TRACK_TABLES:
        if not _table_exists(conn, table_name):
            continue
        for conname in _find_track_constraints(conn, table_name):
            _drop_constraint(conn, table_name, conname)
        _drop_constraint(conn, table_name, f"chk_{table_name}_track_5d")
        op.execute(
            f"""
            ALTER TABLE {table_name}
                ADD CONSTRAINT chk_{table_name}_track_5d
                CHECK (track IN ({track_values}));
            """
        )

    # ------------------------------------------------------------------
    # D. Upgrade kb_chunk in place: case scope columns, new inspection FK,
    #    and an extended corpus/view CHECK.
    # ------------------------------------------------------------------
    op.execute(
        """
        ALTER TABLE kb_chunk
            ADD COLUMN IF NOT EXISTS org_scope TEXT,
            ADD COLUMN IF NOT EXISTS effective_date DATE,
            ADD COLUMN IF NOT EXISTS detection_year INTEGER,
            ADD COLUMN IF NOT EXISTS appraisal_slug TEXT,
            ADD COLUMN IF NOT EXISTS display_content TEXT;
        """
    )
    op.execute(
        """
        UPDATE kb_chunk c
        SET org_scope = i.org_scope,
            effective_date = i.effective_date,
            detection_year = i.detection_year,
            appraisal_slug = i.appraisal_slug
        FROM inspections i
        WHERE c.inspection_id = i.inspection_id
          AND c.corpus = 'case';
        """
    )
    op.execute(
        """
        UPDATE kb_chunk
        SET display_content = content
        WHERE display_content IS NULL;
        """
    )

    snapshot_fks = _find_kb_chunk_snapshot_fks(conn)
    if not snapshot_fks:
        raise RuntimeError(
            "Migration 0012 aborted: expected kb_chunk -> published_timeline_snapshot "
            "foreign key not found"
        )
    for conname in snapshot_fks:
        _drop_constraint(conn, "kb_chunk", conname)

    # Fail fast with a countable reason instead of a generic FK violation when
    # legacy case chunks point at inspections that were never loaded.
    op.execute(
        """
        DO $$
        DECLARE
            orphan_count BIGINT;
        BEGIN
            SELECT count(*) INTO orphan_count
            FROM kb_chunk c
            WHERE c.corpus = 'case'
              AND c.inspection_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM inspections i
                  WHERE i.inspection_id = c.inspection_id
              );
            IF orphan_count > 0 THEN
                RAISE EXCEPTION
                    'Migration 0012 aborted: % case kb_chunk rows reference missing inspections',
                    orphan_count;
            END IF;
        END
        $$;
        """
    )

    op.execute(
        """
        ALTER TABLE kb_chunk
            DROP CONSTRAINT IF EXISTS fk_kb_chunk_inspection_id,
            ADD CONSTRAINT fk_kb_chunk_inspection_id
                FOREIGN KEY (inspection_id) REFERENCES inspections(inspection_id)
                ON DELETE CASCADE;
        """
    )

    # The inspection -> kb_chunk cascade can only complete if the chunk's
    # embeddings are removed first.  Without this, deleting an inspection
    # aborts on kb_embedding's no-action FK.
    embedding_fks = _find_kb_embedding_chunk_fks(conn)
    if not embedding_fks:
        raise RuntimeError(
            "Migration 0012 aborted: expected kb_embedding -> kb_chunk "
            "foreign key not found"
        )
    for conname in embedding_fks:
        _drop_constraint(conn, "kb_embedding", conname)
    op.execute(
        """
        ALTER TABLE kb_embedding
            ADD CONSTRAINT fk_kb_embedding_chunk_corpus
            FOREIGN KEY (chunk_id, corpus) REFERENCES kb_chunk(chunk_id, corpus)
            ON DELETE CASCADE;
        """
    )

    op.execute(
        """
        ALTER TABLE kb_chunk DROP CONSTRAINT IF EXISTS chk_kb_chunk_corpus_view;
        ALTER TABLE kb_chunk
            ADD CONSTRAINT chk_kb_chunk_corpus_view CHECK (
                (
                    corpus = 'case'
                    AND view IN ('summary', 'observation', 'suggestion', 'profile')
                    AND inspection_id IS NOT NULL
                    AND NOT citable
                    AND clause_id IS NULL
                    AND edition_id IS NULL
                    AND text_part IS NULL
                    AND (org_scope IS NULL OR org_scope IN ('assigned', 'unassigned'))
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

    # ------------------------------------------------------------------
    # E. Corpus-partitioned HNSW indexes replace the global embedding index.
    # ------------------------------------------------------------------
    op.execute(
        f"""
        CREATE INDEX IF NOT EXISTS ix_kb_embedding_case_hnsw
            ON kb_embedding
            USING hnsw (emb {vec_schema}.halfvec_cosine_ops)
            WITH (m = 16, ef_construction = 64)
            WHERE corpus = 'case';
        CREATE INDEX IF NOT EXISTS ix_kb_embedding_standard_hnsw
            ON kb_embedding
            USING hnsw (emb {vec_schema}.halfvec_cosine_ops)
            WITH (m = 16, ef_construction = 64)
            WHERE corpus = 'standard';
        DROP INDEX IF EXISTS ix_kb_embedding_emb_hnsw;
        """
    )


def downgrade() -> None:
    vec_schema = _vector_schema(op.get_bind())
    conn = op.get_bind()

    # ------------------------------------------------------------------
    # E (reverse). Restore the global HNSW embedding index.
    # ------------------------------------------------------------------
    op.execute(
        f"""
        DROP INDEX IF EXISTS ix_kb_embedding_case_hnsw;
        DROP INDEX IF EXISTS ix_kb_embedding_standard_hnsw;
        CREATE INDEX IF NOT EXISTS ix_kb_embedding_emb_hnsw
            ON kb_embedding
            USING hnsw (emb {vec_schema}.halfvec_cosine_ops)
            WITH (m = 16, ef_construction = 64);
        """
    )

    # ------------------------------------------------------------------
    # D (reverse). Drop only rows the 0010 case CHECK rejects (and their
    # embeddings), then remove case rows absent from the snapshot so the
    # original composite FK validates.
    # ------------------------------------------------------------------
    op.execute(
        f"""
        DELETE FROM kb_embedding
        WHERE chunk_id IN (
            SELECT chunk_id FROM kb_chunk WHERE {KB_CHUNK_CASE_INVALID_PREDICATE}
        );
        DELETE FROM kb_chunk WHERE {KB_CHUNK_CASE_INVALID_PREDICATE};
        """
    )
    op.execute(
        """
        DELETE FROM kb_embedding
        WHERE chunk_id IN (
            SELECT c.chunk_id
            FROM kb_chunk c
            WHERE c.corpus = 'case'
              AND NOT EXISTS (
                  SELECT 1
                  FROM published_timeline_snapshot s
                  WHERE s.publish_id = c.publish_id
                    AND s.building_id = c.building_id
                    AND s.track = c.track
                    AND s.inspection_id = c.inspection_id
              )
        );
        DELETE FROM kb_chunk c
        WHERE c.corpus = 'case'
          AND NOT EXISTS (
              SELECT 1
              FROM published_timeline_snapshot s
              WHERE s.publish_id = c.publish_id
                AND s.building_id = c.building_id
                AND s.track = c.track
                AND s.inspection_id = c.inspection_id
          );
        """
    )

    op.execute(
        """
        ALTER TABLE kb_chunk DROP CONSTRAINT IF EXISTS chk_kb_chunk_corpus_view;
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

    op.execute(
        """
        ALTER TABLE kb_chunk
            DROP CONSTRAINT IF EXISTS fk_kb_chunk_inspection_id,
            DROP COLUMN IF EXISTS display_content,
            DROP COLUMN IF EXISTS appraisal_slug,
            DROP COLUMN IF EXISTS detection_year,
            DROP COLUMN IF EXISTS effective_date,
            DROP COLUMN IF EXISTS org_scope;
        """
    )

    op.execute(
        """
        ALTER TABLE kb_chunk
            ADD CONSTRAINT kb_chunk_publish_id_building_id_track_inspection_id_fkey
            FOREIGN KEY (publish_id, building_id, track, inspection_id)
            REFERENCES published_timeline_snapshot;
        """
    )

    embedding_fks = _find_kb_embedding_chunk_fks(conn)
    for conname in embedding_fks:
        _drop_constraint(conn, "kb_embedding", conname)
    op.execute(
        """
        ALTER TABLE kb_embedding
            ADD CONSTRAINT kb_embedding_chunk_id_corpus_fkey
                FOREIGN KEY (chunk_id, corpus) REFERENCES kb_chunk(chunk_id, corpus);
        """
    )

    # ------------------------------------------------------------------
    # C (reverse). Restore the original narrow track CHECK constraints.
    #
    # Downgrade is a schema rollback: rows whose track value the 0011 schema
    # cannot represent are removed, mirroring the kb_chunk policy above.  This
    # must run before the narrow CHECKs are re-added, otherwise a single
    # 'seismic' backtest row would abort the whole downgrade.
    # ------------------------------------------------------------------
    if _table_exists(conn, "inference_result"):
        op.execute(
            """
            DELETE FROM inference_result
            WHERE track NOT IN ('safety', 'repair_fund');
            """
        )
    for table_name in TRACK_TABLES:
        if not _table_exists(conn, table_name):
            continue
        op.execute(
            f"""
            DELETE FROM {table_name}
            WHERE track NOT IN ('safety', 'repair_fund');
            """
        )
        _drop_constraint(conn, table_name, f"chk_{table_name}_track_5d")
        op.execute(
            f"""
            ALTER TABLE {table_name}
                ADD CHECK (track IN ('safety', 'repair_fund'));
            """
        )

    # ------------------------------------------------------------------
    # B (reverse). Drop the new tables in dependency order.
    # ------------------------------------------------------------------
    op.execute("DROP TABLE IF EXISTS inspection_conclusions;")
    op.execute("DROP TABLE IF EXISTS case_conflict_audit;")

    # ------------------------------------------------------------------
    # A (reverse). Drop the new inspections indexes, CHECK, and columns.
    # ------------------------------------------------------------------
    op.execute(
        """
        DROP INDEX IF EXISTS idx_inspections_defect_tags;
        DROP INDEX IF EXISTS idx_inspections_zhuang_date;
        DROP INDEX IF EXISTS idx_inspections_ingest_scope_org;
        """
    )
    drop_columns = ",\n            ".join(
        f"DROP COLUMN IF EXISTS {column}" for column in reversed(INSPECTIONS_ADDED_COLUMNS)
    )
    op.execute(
        f"""
        ALTER TABLE inspections
            DROP CONSTRAINT IF EXISTS chk_inspections_ingest_status,
            {drop_columns};
        """
    )

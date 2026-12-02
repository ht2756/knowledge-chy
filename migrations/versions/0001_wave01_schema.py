"""Wave 01 S1/S2 frozen schema and PG16 extensions.

Revision ID: 0001_wave01_schema
Revises:
Create Date: 2026-11-30 15:20:00

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0001_wave01_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. PostgreSQL 16 extensions (Master Plan §2.1, §4.2, Wave-01 §3)
    op.execute("CREATE EXTENSION IF NOT EXISTS vector;")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm;")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_jieba;")

    # 2. Raw ingestion layer (v1.1 §4.1 + Wave-01 §3.1)
    op.execute(
        """
        CREATE TABLE import_batch (
            batch_id         BIGSERIAL PRIMARY KEY,
            source_file      TEXT NOT NULL,
            source_namespace TEXT NOT NULL,
            source_sha256    TEXT NOT NULL,
            source_size      BIGINT,
            row_count        INTEGER,
            mapping_version  TEXT,
            status           TEXT NOT NULL DEFAULT 'loading'
                             CHECK (status IN ('loading', 'loaded', 'reconciled', 'governed', 'failed')),
            error_count      INTEGER NOT NULL DEFAULT 0,
            imported_by      TEXT,
            imported_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            governed_at      TIMESTAMPTZ
        );
        CREATE UNIQUE INDEX uq_import_batch_ns_sha_map
            ON import_batch (source_namespace, source_sha256, COALESCE(mapping_version, ''));
        CREATE INDEX idx_import_batch_ns_sha
            ON import_batch (source_namespace, source_sha256);
        """
    )

    op.execute(
        """
        CREATE TABLE raw_rows (
            raw_id           TEXT PRIMARY KEY,
            batch_id         BIGINT NOT NULL REFERENCES import_batch(batch_id) ON DELETE CASCADE,
            sheet            TEXT NOT NULL,
            row_no           INTEGER NOT NULL,
            payload          JSONB NOT NULL,
            reconcile_status TEXT NOT NULL DEFAULT 'pending'
                             CHECK (reconcile_status IN ('pending', 'linked', 'pending_review', 'rejected')),
            reconcile_reason TEXT,
            conflict_id      BIGINT,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (batch_id, sheet, row_no)
        );
        CREATE INDEX idx_raw_rows_batch_status ON raw_rows (batch_id, reconcile_status);
        """
    )

    # 3. Building identity & conflict layer (v1.1 §4.2 + Master Plan §4.1/§4.2 + Wave-01 §3.1/§3.2)
    op.execute(
        """
        CREATE TABLE buildings (
            building_id       BIGSERIAL PRIMARY KEY,
            zhuang_id         TEXT NOT NULL,
            unique_code       TEXT,
            source_namespace  TEXT,
            org_code          TEXT,
            structure_type    TEXT,
            build_year        INTEGER,
            build_year_raw    TEXT,
            floors_count      INTEGER,
            floors_raw        TEXT,
            building_category TEXT,
            building_area     NUMERIC,
            design_use        TEXT,
            actual_use        TEXT,
            seismic_intensity TEXT,
            seismic_category  TEXT,
            identity_conflict BOOLEAN NOT NULL DEFAULT false,
            props             JSONB NOT NULL DEFAULT '{}'::jsonb,
            first_seen_at     DATE,
            last_seen_at      DATE,
            created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
            deleted_at        TIMESTAMPTZ,
            CONSTRAINT uq_buildings_zhuang_code UNIQUE NULLS NOT DISTINCT (zhuang_id, unique_code)
        );
        CREATE INDEX idx_buildings_zhuang_id ON buildings (zhuang_id);
        CREATE INDEX idx_buildings_struct_year ON buildings (structure_type, build_year);
        CREATE INDEX idx_buildings_ns_zhuang ON buildings (source_namespace, zhuang_id);
        """
    )

    op.execute(
        """
        CREATE TABLE building_attribute_history (
            id            BIGSERIAL PRIMARY KEY,
            building_id   BIGINT NOT NULL REFERENCES buildings(building_id),
            field         TEXT NOT NULL,
            old_value     TEXT,
            value         TEXT,
            change_type   TEXT NOT NULL DEFAULT 'observed',
            observed_at   DATE,
            source_raw_id TEXT REFERENCES raw_rows(raw_id),
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX idx_bah_building_id ON building_attribute_history (building_id);
        """
    )

    op.execute(
        """
        CREATE TABLE building_conflict_queue (
            id            BIGSERIAL PRIMARY KEY,
            raw_id        TEXT NOT NULL REFERENCES raw_rows(raw_id),
            batch_id      BIGINT REFERENCES import_batch(batch_id),
            zhuang_id     TEXT NOT NULL,
            unique_code   TEXT,
            conflict_type TEXT NOT NULL,
            detail        JSONB NOT NULL,
            status        TEXT NOT NULL DEFAULT 'pending',
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX idx_bcq_batch_status ON building_conflict_queue (batch_id, status);
        CREATE INDEX idx_bcq_zhuang_id ON building_conflict_queue (zhuang_id);
        CREATE UNIQUE INDEX uq_bcq_raw_type ON building_conflict_queue (raw_id, conflict_type);
        """
    )

    # 4. Inspections, multi-source tracking & revisions (v1.1 §4.2 + Wave-01 §3.1/§4)
    op.execute(
        """
        CREATE TABLE inspections (
            inspection_id      TEXT PRIMARY KEY,
            building_id        BIGINT REFERENCES buildings(building_id),
            batch_id           BIGINT REFERENCES import_batch(batch_id),
            source_namespace   TEXT NOT NULL DEFAULT 'legacy',
            source_record_id   TEXT,
            detection_date     DATE,
            detection_end      DATE,
            appraisal_type     TEXT,
            appraisal_name     TEXT,
            project_type       TEXT,
            appraisal_area     NUMERIC,
            damage_desc        TEXT,
            damage_boilerplate BOOLEAN NOT NULL DEFAULT false,
            conclusion_raw     TEXT,
            has_conclusion     BOOLEAN NOT NULL DEFAULT false,
            status             TEXT NOT NULL DEFAULT 'active',
            superseded_by      TEXT,
            supersede_reason   TEXT,
            org_code           TEXT,
            org_scope          TEXT NOT NULL DEFAULT 'unassigned'
                               CHECK (org_scope IN ('assigned', 'unassigned')),
            raw_id             TEXT REFERENCES raw_rows(raw_id),
            created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at         TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX idx_inspections_building_id ON inspections (building_id);
        CREATE INDEX idx_inspections_detection_date ON inspections (detection_date);
        CREATE INDEX idx_inspections_appraisal_date ON inspections (appraisal_name, detection_date);
        CREATE INDEX idx_inspections_org_code ON inspections (org_code);
        CREATE INDEX idx_inspections_org_scope ON inspections (org_scope);
        """
    )

    op.execute(
        """
        CREATE TABLE inspection_source (
            id               BIGSERIAL PRIMARY KEY,
            source_namespace TEXT NOT NULL,
            source_record_id TEXT NOT NULL,
            inspection_id    TEXT NOT NULL REFERENCES inspections(inspection_id),
            raw_id           TEXT NOT NULL REFERENCES raw_rows(raw_id),
            batch_id         BIGINT REFERENCES import_batch(batch_id),
            created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (source_namespace, source_record_id)
        );
        CREATE INDEX idx_inspection_source_insp ON inspection_source (inspection_id);
        """
    )

    op.execute(
        """
        CREATE TABLE inspection_revision (
            revision_id    BIGSERIAL PRIMARY KEY,
            inspection_id  TEXT NOT NULL REFERENCES inspections(inspection_id),
            batch_id       BIGINT NOT NULL REFERENCES import_batch(batch_id),
            raw_id         TEXT REFERENCES raw_rows(raw_id),
            content_sha256 TEXT NOT NULL,
            diff_summary   JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (inspection_id, batch_id, content_sha256)
        );
        CREATE INDEX idx_inspection_revision_insp ON inspection_revision (inspection_id);
        """
    )

    op.execute(
        """
        CREATE TABLE repair_suggestions (
            id               BIGSERIAL PRIMARY KEY,
            inspection_id    TEXT NOT NULL REFERENCES inspections(inspection_id),
            conclusion       TEXT,
            suggestion       TEXT,
            repair_category  TEXT,
            is_fund_eligible BOOLEAN,
            raw_id           TEXT REFERENCES raw_rows(raw_id),
            created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (inspection_id)
        );
        """
    )

    op.execute(
        """
        CREATE TABLE defects (
            defect_id                 BIGSERIAL PRIMARY KEY,
            inspection_id             TEXT NOT NULL REFERENCES inspections(inspection_id),
            component_id              BIGINT,
            part                      TEXT,
            defect_type               TEXT,
            severity                  TEXT,
            width_mm                  NUMERIC,
            length_m                  NUMERIC,
            tilt_rate                 NUMERIC,
            settlement_rate_mm_months NUMERIC,
            is_through                BOOLEAN,
            is_load_bearing           BOOLEAN,
            description               TEXT,
            raw_start                 INTEGER,
            raw_end                   INTEGER,
            extracted_by              TEXT,
            extractor_version         TEXT,
            confidence                NUMERIC CHECK (confidence BETWEEN 0 AND 1),
            dedupe_key                TEXT GENERATED ALWAYS AS (
                md5(
                    inspection_id || '|' || coalesce(part, '') || '|' ||
                    coalesce(defect_type, '') || '|' || coalesce(description, '')
                )
            ) STORED,
            UNIQUE (dedupe_key)
        );
        CREATE INDEX idx_defects_inspection_id ON defects (inspection_id);
        """
    )

    # 5. Knowledge & standards layer (v1.1 §4.3 + Master Plan §4.2 + Wave-01 §4)
    op.execute(
        """
        CREATE TABLE grade_ontology (
            grade_id     TEXT PRIMARY KEY,
            system       TEXT NOT NULL,
            level        TEXT NOT NULL,
            code         TEXT NOT NULL,
            name         TEXT NOT NULL,
            level_rank   INTEGER,
            definition   TEXT,
            standard_ref TEXT,
            UNIQUE (system, level, code)
        );

        CREATE TABLE grade_alias (
            system    TEXT NOT NULL,
            raw_value TEXT NOT NULL,
            grade_id  TEXT NOT NULL REFERENCES grade_ontology(grade_id),
            PRIMARY KEY (system, raw_value)
        );
        """
    )

    op.execute(
        """
        CREATE TABLE standards (
            standard_id TEXT PRIMARY KEY,
            code        TEXT NOT NULL,
            name        TEXT NOT NULL,
            level       TEXT,
            mandatory   BOOLEAN NOT NULL DEFAULT false,
            scope       TEXT,
            doc_path    TEXT
        );

        CREATE TABLE standard_edition (
            edition_id     TEXT PRIMARY KEY,
            standard_id    TEXT NOT NULL REFERENCES standards(standard_id),
            version        TEXT NOT NULL,
            effective_from DATE,
            effective_to   DATE,
            status         TEXT NOT NULL,
            supersedes     TEXT,
            doc_path       TEXT,
            review_status  TEXT NOT NULL DEFAULT 'pending'
        );

        CREATE TABLE standard_aliases (
            alias       TEXT PRIMARY KEY,
            standard_id TEXT NOT NULL REFERENCES standards(standard_id),
            edition_id  TEXT REFERENCES standard_edition(edition_id)
        );

        CREATE TABLE clauses (
            clause_id              TEXT PRIMARY KEY,
            edition_id             TEXT NOT NULL REFERENCES standard_edition(edition_id),
            clause_no              TEXT NOT NULL,
            parent_id              TEXT,
            level                  TEXT,
            text                   TEXT NOT NULL,
            applies_to             TEXT,
            normativity            TEXT,
            mandatory              BOOLEAN NOT NULL DEFAULT false,
            condition              JSONB,
            grade_id               TEXT REFERENCES grade_ontology(grade_id),
            page_from              INTEGER,
            page_to                INTEGER,
            download_verified      BOOLEAN NOT NULL DEFAULT false,
            transcription_verified BOOLEAN NOT NULL DEFAULT false,
            applicability_status   TEXT NOT NULL DEFAULT 'unconfirmed'
        );
        CREATE INDEX idx_clauses_edition_no ON clauses (edition_id, clause_no);

        CREATE TABLE standard_page_audit (
            edition_id  TEXT NOT NULL REFERENCES standard_edition(edition_id),
            page_no     INTEGER NOT NULL,
            readability TEXT NOT NULL CHECK (readability IN ('readable', 'ocr_suspect', 'unreadable')),
            PRIMARY KEY (edition_id, page_no)
        );

        CREATE TABLE track_standard_rule (
            id            BIGSERIAL PRIMARY KEY,
            track         TEXT NOT NULL,
            edition_id    TEXT NOT NULL REFERENCES standard_edition(edition_id),
            role          TEXT NOT NULL,
            valid_from    DATE NOT NULL,
            valid_to      DATE,
            scope         JSONB NOT NULL DEFAULT '{}'::jsonb,
            source_note   TEXT NOT NULL,
            review_status TEXT NOT NULL DEFAULT 'pending',
            UNIQUE (track, edition_id, valid_from)
        );
        CREATE INDEX idx_tsr_track_dates ON track_standard_rule (track, valid_from, valid_to);
        """
    )

    op.execute(
        """
        CREATE TABLE inspection_standards (
            id              BIGSERIAL PRIMARY KEY,
            inspection_id   TEXT NOT NULL REFERENCES inspections(inspection_id),
            standard_id     TEXT REFERENCES standards(standard_id),
            edition_id      TEXT REFERENCES standard_edition(edition_id),
            role            TEXT,
            raw_segment     TEXT NOT NULL,
            mapping_status  TEXT NOT NULL DEFAULT 'mapped'
                            CHECK (mapping_status IN ('mapped', 'unmapped', 'missing', 'conflict')),
            mapping_version TEXT
        );
        CREATE UNIQUE INDEX uq_inspection_standards_insp_seg
            ON inspection_standards (inspection_id, COALESCE(standard_id, ''), raw_segment);
        CREATE INDEX idx_inspection_standards_insp ON inspection_standards (inspection_id);
        """
    )

    # 6. Governed timeline & atomic publish tracking (Master Plan §4.2 + Wave-01 §3.1/§4)
    op.execute(
        """
        CREATE TABLE building_track_timeline (
            building_id            BIGINT NOT NULL REFERENCES buildings(building_id),
            track                  TEXT NOT NULL,
            inspection_id          TEXT NOT NULL REFERENCES inspections(inspection_id),
            detection_date         DATE,
            editions_raw           TEXT[],
            editions               TEXT[],
            edition_era            TEXT,
            grade_code             TEXT,
            grade_raw              TEXT,
            source_column          TEXT,
            mapping_status         TEXT NOT NULL DEFAULT 'mapped'
                                   CHECK (mapping_status IN ('mapped', 'unmapped', 'missing', 'conflict')),
            defect_tags            TEXT[] NOT NULL DEFAULT '{}'::text[],
            suggestion             TEXT,
            edition_matches_matrix BOOLEAN,
            mapping_version        TEXT NOT NULL DEFAULT 'wave01-v1',
            batch_id               BIGINT REFERENCES import_batch(batch_id),
            updated_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (building_id, track, inspection_id)
        );
        CREATE INDEX idx_btt_track_date ON building_track_timeline (track, detection_date);
        CREATE INDEX idx_btt_mapping_version ON building_track_timeline (mapping_version);

        CREATE TABLE governance_publish (
            publish_id      BIGSERIAL PRIMARY KEY,
            batch_id        BIGINT NOT NULL REFERENCES import_batch(batch_id),
            mapping_version TEXT NOT NULL,
            status          TEXT NOT NULL CHECK (status IN ('published', 'superseded', 'failed')),
            stats           JSONB NOT NULL DEFAULT '{}'::jsonb,
            published_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE UNIQUE INDEX uq_governance_publish_current
            ON governance_publish (batch_id) WHERE status = 'published';

        CREATE VIEW published_building_track_timeline AS
        SELECT
            t.building_id,
            b.zhuang_id,
            b.unique_code,
            t.track,
            t.inspection_id,
            t.detection_date,
            t.editions_raw,
            t.editions,
            t.edition_era,
            t.grade_code,
            t.grade_raw,
            t.source_column,
            t.mapping_status,
            t.defect_tags,
            t.suggestion,
            t.edition_matches_matrix,
            t.mapping_version,
            t.batch_id,
            i.org_code,
            i.org_scope,
            i.raw_id,
            i.appraisal_name,
            i.appraisal_type,
            i.project_type,
            i.damage_desc,
            i.conclusion_raw,
            t.updated_at
        FROM building_track_timeline t
        JOIN inspections i ON i.inspection_id = t.inspection_id
        JOIN buildings b ON b.building_id = t.building_id
        WHERE i.building_id IS NOT NULL;
        """
    )


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS published_building_track_timeline;")
    op.execute("DROP TABLE IF EXISTS governance_publish;")
    op.execute("DROP TABLE IF EXISTS building_track_timeline;")
    op.execute("DROP TABLE IF EXISTS inspection_standards;")
    op.execute("DROP TABLE IF EXISTS track_standard_rule;")
    op.execute("DROP TABLE IF EXISTS standard_page_audit;")
    op.execute("DROP TABLE IF EXISTS clauses;")
    op.execute("DROP TABLE IF EXISTS standard_aliases;")
    op.execute("DROP TABLE IF EXISTS standard_edition;")
    op.execute("DROP TABLE IF EXISTS standards;")
    op.execute("DROP TABLE IF EXISTS grade_alias;")
    op.execute("DROP TABLE IF EXISTS grade_ontology;")
    op.execute("DROP TABLE IF EXISTS defects;")
    op.execute("DROP TABLE IF EXISTS repair_suggestions;")
    op.execute("DROP TABLE IF EXISTS inspection_revision;")
    op.execute("DROP TABLE IF EXISTS inspection_source;")
    op.execute("DROP TABLE IF EXISTS inspections;")
    op.execute("DROP TABLE IF EXISTS building_conflict_queue;")
    op.execute("DROP TABLE IF EXISTS building_attribute_history;")
    op.execute("DROP TABLE IF EXISTS buildings;")
    op.execute("DROP TABLE IF EXISTS raw_rows;")
    op.execute("DROP TABLE IF EXISTS import_batch;")
    op.execute("DROP EXTENSION IF EXISTS pg_jieba;")
    op.execute("DROP EXTENSION IF EXISTS pg_trgm;")
    op.execute("DROP EXTENSION IF EXISTS vector;")

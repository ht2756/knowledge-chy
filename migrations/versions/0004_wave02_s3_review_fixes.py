"""Wave 02 S3 review fixes: immutable published_timeline_snapshot per publish_id.

Revision ID: 0004_wave02_s3_review_fixes
Revises: 0003_wave02_s3_schema
Create Date: 2026-12-01 08:50:00

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0004_wave02_s3_review_fixes"
down_revision: Union[str, None] = "0003_wave02_s3_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE published_timeline_snapshot (
            publish_id             BIGINT NOT NULL REFERENCES governance_publish(publish_id) ON DELETE CASCADE,
            building_id            BIGINT NOT NULL,
            track                  TEXT NOT NULL,
            inspection_id          TEXT NOT NULL,
            detection_date         DATE,
            editions_raw           TEXT[],
            editions               TEXT[],
            edition_era            TEXT,
            grade_code             TEXT,
            grade_raw              TEXT,
            source_column          TEXT,
            mapping_status         TEXT NOT NULL,
            defect_tags            TEXT[] NOT NULL DEFAULT '{}'::text[],
            suggestion             TEXT,
            edition_matches_matrix BOOLEAN,
            mapping_version        TEXT NOT NULL,
            batch_id               BIGINT NOT NULL,
            org_code               TEXT,
            org_scope              TEXT NOT NULL,
            raw_id                 TEXT,
            payload                JSONB NOT NULL,
            source_file            TEXT NOT NULL,
            source_sha256          TEXT NOT NULL,
            appraisal_name         TEXT,
            appraisal_type         TEXT,
            project_type           TEXT,
            damage_desc            TEXT,
            conclusion_raw         TEXT,
            sheet                  TEXT NOT NULL,
            row_no                 INTEGER NOT NULL,
            PRIMARY KEY (publish_id, building_id, track, inspection_id)
        );
        CREATE INDEX idx_pts_pub_org_bldg
            ON published_timeline_snapshot (publish_id, org_scope, org_code, building_id, track);
        """
    )

    op.execute(
        """
        INSERT INTO published_timeline_snapshot (
            publish_id,
            building_id,
            track,
            inspection_id,
            detection_date,
            editions_raw,
            editions,
            edition_era,
            grade_code,
            grade_raw,
            source_column,
            mapping_status,
            defect_tags,
            suggestion,
            edition_matches_matrix,
            mapping_version,
            batch_id,
            org_code,
            org_scope,
            raw_id,
            payload,
            source_file,
            source_sha256,
            appraisal_name,
            appraisal_type,
            project_type,
            damage_desc,
            conclusion_raw,
            sheet,
            row_no
        )
        SELECT
            gp.publish_id,
            t.building_id,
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
            t.org_code,
            t.org_scope,
            t.raw_id,
            r.payload,
            ib.source_file,
            ib.source_sha256,
            t.appraisal_name,
            t.appraisal_type,
            t.project_type,
            t.damage_desc,
            t.conclusion_raw,
            r.sheet,
            r.row_no
        FROM governance_publish gp
        JOIN published_building_track_timeline t ON t.batch_id = gp.batch_id
        JOIN raw_rows r ON r.raw_id = t.raw_id
        JOIN import_batch ib ON ib.batch_id = gp.batch_id
        WHERE gp.status = 'published'
        ON CONFLICT (publish_id, building_id, track, inspection_id) DO NOTHING;
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS published_timeline_snapshot;")

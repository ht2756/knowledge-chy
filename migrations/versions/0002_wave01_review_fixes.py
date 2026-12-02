"""Wave 01 review fixes: namespace-isolated buildings & multi-file inspection_source provenance.

Revision ID: 0002_wave01_review_fixes
Revises: 0001_wave01_schema
Create Date: 2026-11-30 17:00:00

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0002_wave01_review_fixes"
down_revision: Union[str, None] = "0001_wave01_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # P1-1: Isolate building unique identity by source_namespace
    op.execute("ALTER TABLE buildings DROP CONSTRAINT IF EXISTS uq_buildings_zhuang_code;")
    op.execute(
        """
        ALTER TABLE buildings
            ADD CONSTRAINT uq_buildings_ns_zhuang_code
            UNIQUE NULLS NOT DISTINCT (source_namespace, zhuang_id, unique_code);
        """
    )

    # P2-1: Allow multi-file provenance links per (source_namespace, source_record_id)
    # while deduplicating identical (inspection_id, raw_id) links.
    op.execute(
        """
        ALTER TABLE inspection_source
            DROP CONSTRAINT IF EXISTS inspection_source_source_namespace_source_record_id_key;
        """
    )
    op.execute(
        """
        ALTER TABLE inspection_source
            ADD CONSTRAINT uq_inspection_source_insp_raw
            UNIQUE (inspection_id, raw_id);
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_inspection_source_ns_rec
            ON inspection_source (source_namespace, source_record_id);
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_inspection_source_ns_rec;")
    op.execute(
        """
        ALTER TABLE inspection_source
            DROP CONSTRAINT IF EXISTS uq_inspection_source_insp_raw;
        """
    )
    op.execute(
        """
        ALTER TABLE inspection_source
            ADD CONSTRAINT inspection_source_source_namespace_source_record_id_key
            UNIQUE (source_namespace, source_record_id);
        """
    )

    op.execute("ALTER TABLE buildings DROP CONSTRAINT IF EXISTS uq_buildings_ns_zhuang_code;")
    op.execute(
        """
        ALTER TABLE buildings
            ADD CONSTRAINT uq_buildings_zhuang_code
            UNIQUE NULLS NOT DISTINCT (zhuang_id, unique_code);
        """
    )

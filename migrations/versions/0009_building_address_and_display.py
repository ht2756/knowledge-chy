"""Add optional building address fields for internal matching and display.

Revision ID: 0009_building_address
Revises: 0008_wave04_review_fixes
Create Date: 2026-12-02 13:40:00

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0009_building_address"
down_revision: Union[str, None] = "0008_wave04_review_fixes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE buildings
            ADD COLUMN IF NOT EXISTS address TEXT,
            ADD COLUMN IF NOT EXISTS address_norm TEXT;
        CREATE INDEX IF NOT EXISTS idx_buildings_address_norm
            ON buildings (address_norm);
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_buildings_address_norm;")
    op.execute(
        """
        ALTER TABLE buildings
            DROP COLUMN IF EXISTS address_norm,
            DROP COLUMN IF EXISTS address;
        """
    )

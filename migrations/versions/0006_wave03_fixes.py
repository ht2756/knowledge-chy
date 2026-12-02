"""Wave 03 review fixes: non-dev pilot credential deactivation & inference_result edition_era."""

from __future__ import annotations

import os
from typing import Sequence, Union

from alembic import op

revision: str = "0006_wave03_fixes"
down_revision: Union[str, None] = "0005_wave03_store"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE inference_result
            ADD COLUMN IF NOT EXISTS edition_era TEXT;
        """
    )

    app_env = (os.environ.get("APP_ENV") or "dev").strip().lower()
    if app_env not in {"dev", "development", "test"}:
        op.execute(
            """
            UPDATE users
            SET active = false
            WHERE active = true
              AND split_part(password_hash, '$', 1) = 'pbkdf2_sha256'
              AND split_part(password_hash, '$', 3) = substr(
                  encode(sha256(convert_to('wave02-s3-pilot:' || username, 'UTF8')), 'hex'),
                  1,
                  32
              );
            """
        )


def downgrade() -> None:
    op.execute("ALTER TABLE inference_result DROP COLUMN IF EXISTS edition_era;")

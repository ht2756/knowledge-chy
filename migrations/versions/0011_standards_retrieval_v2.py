"""Standards retrieval v2: native halfvec HNSW index and persistent embedding cache.

Adds ``ix_kb_embedding_emb_hnsw`` on ``kb_embedding.emb`` using the pgvector
halfvec cosine operator class, and creates ``embedding_cache`` so that resume
after an interrupted bulk load or an OCR second-wave re-embed only pays for
content that actually changed.

Revision ID: 0011_standards_retrieval_v2
Revises: 0010_standards_full_pipeline
Create Date: 2026-12-04 09:00:00

"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0011_standards_retrieval_v2"
down_revision: Union[str, None] = "0010_standards_full_pipeline"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _vector_schema(conn: sa.Connection) -> str:
    """Return the quoted schema holding the vector extension.

    Extension namespaces need not be visible on the application's search_path,
    so every halfvec type and operator-class reference below is qualified with
    this value instead of assuming ``public``.
    """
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
            "Migration 0011 aborted: pgvector extension 'vector' is not installed"
        )
    return str(vec_schema)


def upgrade() -> None:
    vec_schema = _vector_schema(op.get_bind())

    op.execute(
        f"""
        CREATE INDEX ix_kb_embedding_emb_hnsw
            ON kb_embedding
            USING hnsw (emb {vec_schema}.halfvec_cosine_ops)
            WITH (m = 16, ef_construction = 64);
        """
    )

    op.execute(
        f"""
        CREATE TABLE embedding_cache (
            content_sha256 CHAR(64) NOT NULL
                CONSTRAINT chk_embedding_cache_content_sha256
                CHECK (content_sha256 ~ '^[0-9a-f]{{64}}$'),
            model_sha256 CHAR(64) NOT NULL
                CONSTRAINT chk_embedding_cache_model_sha256
                CHECK (model_sha256 ~ '^[0-9a-f]{{64}}$'),
            dims SMALLINT NOT NULL DEFAULT 1024
                CONSTRAINT chk_embedding_cache_dims CHECK (dims = 1024),
            emb {vec_schema}.halfvec(1024) NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (content_sha256, model_sha256)
        );
        """
    )
    op.execute(
        """
        COMMENT ON TABLE embedding_cache IS
            '持久化向量缓存：按内容与模型摘要幂等复用，支持灌库中断续跑与 OCR 回灌零重复计算';
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS embedding_cache;")
    op.execute("DROP INDEX IF EXISTS ix_kb_embedding_emb_hnsw;")

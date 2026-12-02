"""Wave 03 offline index, extraction and evaluation snapshots."""

from alembic import op
import sqlalchemy as sa

revision = "0005_wave03_store"
down_revision = "0004_wave02_s3_review_fixes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Extension namespaces need not be visible on the application's search_path.
    schemas = dict(op.get_bind().execute(sa.text("""
        SELECT e.extname, quote_ident(n.nspname) FROM pg_catalog.pg_extension e
        JOIN pg_catalog.pg_namespace n ON n.oid=e.extnamespace
        WHERE e.extname IN ('vector','pg_trgm','pg_jieba')
    """)).all())
    config = op.get_bind().execute(sa.text('SELECT quote_literal(:name)'),
                                  {'name': schemas['pg_jieba'] + '.jiebacfg'}).scalar_one()
    ddl = """
        CREATE TABLE wave03_index (
            index_version text PRIMARY KEY CHECK (btrim(index_version) <> ''),
            publish_id bigint NOT NULL REFERENCES governance_publish,
            model text NOT NULL CHECK (btrim(model) <> ''),
            fingerprints jsonb NOT NULL CHECK (jsonb_typeof(fingerprints) = 'object'
                AND fingerprints ?& ARRAY['extractor','dictionary','clauses','model','manifest']),
            status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','ready','retired')),
            UNIQUE (index_version, publish_id)
        );
        CREATE TABLE kb_chunk (
            chunk_id bigserial PRIMARY KEY,
            index_version text NOT NULL,
            publish_id bigint NOT NULL,
            corpus text NOT NULL CHECK (corpus IN ('case','standard')),
            source_id text NOT NULL,
            view text NOT NULL,
            fragment_no integer NOT NULL CHECK (fragment_no >= 0),
            inspection_id text, track text, building_id bigint, org_code text,
            detection_date date, edition_era text, structure_type text, build_year integer,
            floors_count integer, defect_tags text[] NOT NULL DEFAULT '{}',
            edition_id text REFERENCES standard_edition, clause_id text REFERENCES clauses,
            clause_no text, parent_id text, text_part text, citable boolean NOT NULL DEFAULT false,
            content text NOT NULL CHECK (btrim(content) <> ''),
            content_sha256 text NOT NULL CHECK (content_sha256 = encode(sha256(convert_to(content,'UTF8')), 'hex')),
            locator jsonb NOT NULL CHECK (jsonb_typeof(locator) = 'object' AND locator <> '{}'),
            active boolean NOT NULL DEFAULT true,
            tsv tsvector GENERATED ALWAYS AS (to_tsvector(__JIEBA__::regconfig, content)) STORED,
            FOREIGN KEY (index_version,publish_id) REFERENCES wave03_index(index_version,publish_id),
            FOREIGN KEY (publish_id,building_id,track,inspection_id) REFERENCES published_timeline_snapshot,
            UNIQUE (index_version,corpus,source_id,view,fragment_no), UNIQUE (chunk_id,corpus),
            CHECK ((corpus='case' AND view IN ('summary','observation','suggestion')
                AND inspection_id IS NOT NULL AND track IS NOT NULL AND building_id IS NOT NULL
                AND org_code IS NOT NULL AND btrim(org_code) <> '' AND NOT citable
                AND clause_id IS NULL AND edition_id IS NULL AND text_part IS NULL)
                OR (corpus='standard' AND view='clause' AND edition_id IS NOT NULL
                AND clause_id IS NOT NULL AND clause_no IS NOT NULL AND text_part IS NOT NULL
                AND (NOT citable OR text_part='正文') AND building_id IS NULL AND track IS NULL
                AND inspection_id IS NULL AND org_code IS NULL))
        );
        CREATE INDEX kbc_case_filter ON kb_chunk(index_version,org_code,track,detection_date,building_id)
            WHERE active AND corpus='case';
        CREATE INDEX kbc_standard_filter ON kb_chunk(index_version,edition_id,clause_no)
            WHERE active AND corpus='standard';
        CREATE INDEX kbc_tags ON kb_chunk USING gin(defect_tags) WHERE corpus='case';
        CREATE TABLE kb_embedding (
            chunk_id bigint NOT NULL, corpus text NOT NULL, model text NOT NULL, emb __VECTOR__.halfvec(1024) NOT NULL,
            PRIMARY KEY(chunk_id,model), FOREIGN KEY(chunk_id,corpus) REFERENCES kb_chunk(chunk_id,corpus)
        );
        CREATE TABLE wave03_extraction (
            index_version text NOT NULL, publish_id bigint NOT NULL, building_id bigint NOT NULL,
            track text NOT NULL, inspection_id text NOT NULL, source_cell text NOT NULL,
            source_text text NOT NULL, findings jsonb NOT NULL CHECK (jsonb_typeof(findings)='array'),
            quality text NOT NULL CHECK (quality IN ('ok','degraded','skipped','failed')), reason text,
            CHECK (quality='ok' OR (reason IS NOT NULL AND btrim(reason) <> '')),
            PRIMARY KEY(index_version,building_id,track,inspection_id,source_cell),
            FOREIGN KEY(index_version,publish_id) REFERENCES wave03_index(index_version,publish_id),
            FOREIGN KEY(publish_id,building_id,track,inspection_id) REFERENCES published_timeline_snapshot
        );
        CREATE TABLE backtest_run (
            backtest_run_id bigserial PRIMARY KEY, index_version text NOT NULL REFERENCES wave03_index,
            track text NOT NULL CHECK (track IN ('safety','repair_fund')), run_key text NOT NULL,
            split jsonb NOT NULL, params jsonb NOT NULL, metrics jsonb NOT NULL, predictions jsonb NOT NULL,
            code_sha256 text NOT NULL CHECK (code_sha256 ~ '^[0-9a-f]{64}$'),
            status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','published')),
            created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(index_version,track,run_key),
            UNIQUE(backtest_run_id,track)
        );
        CREATE TABLE inference_result (
            id bigserial PRIMARY KEY, case_id bigint NOT NULL REFERENCES assessment_case,
            fact_version integer NOT NULL CHECK (fact_version > 0), track text NOT NULL,
            backtest_run_id bigint NOT NULL, outcome text NOT NULL
                CHECK (outcome IN ('tendency','divergent','insufficient','blocked')),
            tendency_grade text, distribution jsonb NOT NULL, n_eff numeric NOT NULL CHECK (n_eff >= 0),
            neighbors jsonb NOT NULL, params jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY(backtest_run_id,track) REFERENCES backtest_run(backtest_run_id,track),
            CHECK ((outcome='tendency') = (tendency_grade IS NOT NULL)),
            UNIQUE(case_id,fact_version,track,backtest_run_id)
        );
    """
    op.get_bind().exec_driver_sql(ddl.replace('__JIEBA__', config).replace('__VECTOR__', schemas['vector']))
    for corpus in ('case', 'standard'):
        for name, expr in [('fts', 'tsv'), ('trgm', f"content {schemas['pg_trgm']}.gin_trgm_ops")]:
            op.execute(f"CREATE INDEX kbc_{corpus}_{name} ON kb_chunk USING gin ({expr}) WHERE corpus='{corpus}'")


def downgrade() -> None:
    for table in ('inference_result', 'backtest_run', 'wave03_extraction', 'kb_embedding', 'kb_chunk', 'wave03_index'):
        op.execute(f'DROP TABLE {table}')

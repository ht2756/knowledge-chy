"""Session-private PG16 comparator on the designated loopback disposable only."""

from contextlib import contextmanager
from ipaddress import ip_address
import os
from urllib.parse import unquote, urlsplit

import psycopg
from psycopg import sql

from core.retrieval.contracts import digest


def _literal(vec):
    return '[' + ','.join(map(str, vec)) + ']'


class PostgresRanks:
    name = 'pg16-jiebacfg-trgm-halfvec-exact-v1'

    def __init__(self, conn, index):
        self.conn = conn
        self.index = index
        self.case_ids = {id(s) for s in index.cases}
        self.loaded = set()
        # All route ties use the reference slice key, independent of input order or SQL collation.
        slices = sorted((*index.cases, *index.clauses), key=lambda s: s.key)
        self.ids = {id(s): i for i, s in enumerate(slices)}
        self.keys = [s.key for s in slices]
        self.metadata = dict(server_version_num=conn.info.server_version, extensions=dict(conn.execute(
            "SELECT extname, extversion FROM pg_extension WHERE extname IN ('pg_jieba','pg_trgm','vector')")))
        if (conn.info.server_version // 10000 != 16 or conn.info.dbname != 'wave03_disposable'
                or self.metadata['extensions'].keys() != {'pg_jieba', 'pg_trgm', 'vector'}):
            raise ValueError('disposable PG16 with pg_jieba, pg_trgm and vector required')
        conn.execute("""CREATE TEMP TABLE s4_ranking (
            id integer NOT NULL, content text NOT NULL, emb public.halfvec(1024),
            tsv tsvector GENERATED ALWAYS AS (to_tsvector('public.jiebacfg', content)) STORED
        ) ON COMMIT DROP""")

    def rank(self, index, pool, text, query_vec, routes):
        root = self.index
        if index is not root:
            ids = {id(s) for s in index.cases}
            if (index.binding != root.binding or index.fingerprint != root.fingerprint or index.model != root.model
                    or index.rules is not root.rules or index.vectors is not root.vectors or index.clauses is not root.clauses
                    or len(ids) != len(index.cases) or not ids <= self.case_ids):
                raise ValueError('PG session requires an original case subset of its frozen index')
        ids = []
        pending = []
        for s in pool:
            i = self.ids[id(s)]
            ids.append(i)
            vec = index.vectors.get(digest(s.text))
            if 'vector' in routes and vec is None:
                raise ValueError('incomplete candidate embeddings')
            if i not in self.loaded:
                pending.append((i, s.text, _literal(vec) if vec is not None else None))
        if pending:
            with self.conn.cursor() as cur, cur.copy('COPY pg_temp.s4_ranking (id, content, emb) FROM STDIN') as cp:
                for row in pending:
                    cp.write_row(row)
            self.loaded.update(r[0] for r in pending)
        expressions = {'text': "ts_rank_cd(tsv, plainto_tsquery('public.jiebacfg', %s))",
                       'trgm': 'public.similarity(content, %s)',
                       'vector': '1 - (emb OPERATOR(public.<=>) %s::public.halfvec(1024))'}
        result = {}
        for route in routes:
            if route == 'tags':
                continue
            stmt = sql.SQL('''SELECT id FROM (SELECT id, {} AS score FROM pg_temp.s4_ranking
                              WHERE id = ANY(%s::integer[])) AS scoped
                              WHERE score > 0 ORDER BY score DESC, id LIMIT 50''').format(sql.SQL(expressions[route]))
            rows = self.conn.execute(stmt, (_literal(query_vec) if route == 'vector' else text, ids))
            result[route] = [self.keys[i] for (i,) in rows]
        return result


def _connection_params():
    raw = os.environ.get('WAVE03_PG_URL', '')
    if not raw:
        raise ValueError('WAVE03_PG_URL is required for the pg16 backend')
    # Never pass the original URL to libpq. Its URI options and service files can redirect connections.
    try:
        u = urlsplit(raw)
        host = ip_address(u.hostname or '')
        port = u.port
        user, password = (unquote(v or '', errors='strict') for v in (u.username, u.password))
        valid = (u.scheme in ('postgresql', 'postgres', 'postgresql+psycopg') and host.is_loopback
                 and '%' not in str(host) and port and u.path == '/wave03_disposable' and user and password
                 and not any(c in raw for c in '?#') and not any(ord(c) <= 32 for c in raw)
                 and '\x00' not in user + password)
    except (ValueError, UnicodeError):
        valid = False
    if not valid:
        raise ValueError('invalid WAVE03_PG_URL: require explicit credentials, loopback IP, port and /wave03_disposable; no options')
    env_options = {opt.envvar.decode() for opt in psycopg.pq.Conninfo.get_defaults() if opt.envvar}
    if os.environ.keys() & (env_options | {'PGSERVICEFILE', 'PGSYSCONFDIR'}):
        raise ValueError('unset ambient libpq connection settings before using WAVE03_PG_URL')
    return dict(host=str(host), hostaddr=str(host), port=port, dbname='wave03_disposable', user=user, password=password)


@contextmanager
def pg_backend(index):
    with psycopg.connect(**_connection_params(), connect_timeout=4,
                         options='-c search_path=pg_catalog,public -c statement_timeout=30000') as conn:
        yield PostgresRanks(conn, index)

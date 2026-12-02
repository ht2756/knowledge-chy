"""Offline Wave 03 persistence. Supply a transaction-bound SQLAlchemy Connection.

No engine, environment lookup, publish-pointer updates or implicit commits. Commit
one batch at a time; identical records resume, changed records require a new version.
"""

import hashlib
import json
import re
import unicodedata
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PyPdfError
from sqlalchemy import text

from core.inference import CLASSES
from core.retrieval.contracts import Query, Snapshot, digest
from core.retrieval.offline import EDITIONS, MODES, _jaccard, _soft


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _put(conn, table, values, keys, result, casts=None):
    # Identifiers and casts are private constants; every input value is bound.
    casts = casts or {}
    args = dict(values)
    expressions = {}
    for key in values:
        expressions[key] = f'CAST(:{key} AS {casts[key]})' if key in casts else f':{key}'
        if casts.get(key) == 'jsonb':
            args[key] = json.dumps(args[key], allow_nan=False, ensure_ascii=False)
    names = ','.join(values)
    params = ','.join(expressions.values())
    inserted = conn.execute(text(f'INSERT INTO {table} ({names}) VALUES ({params}) '
                                 f'ON CONFLICT ({keys}) DO NOTHING RETURNING {result}'), args).scalar_one_or_none()
    if inserted is not None:
        return inserted
    # halfvec equality is an extension operator, not visible on isolated search paths.
    same = ' AND '.join(f'CAST({k} AS text) = CAST({v} AS text)' if k == 'emb'
                        else f'{k} IS NOT DISTINCT FROM {v}' for k, v in expressions.items())
    existing = conn.execute(text(f'SELECT {result} FROM {table} WHERE {same}'), args).scalar_one_or_none()
    if existing is None:
        raise ValueError(f'{table}: identity already bound to different data')
    return existing


def create_index(conn, index_version, publish_id, model, fingerprints):
    required = {'extractor', 'dictionary', 'clauses', 'model', 'manifest'}
    if model == 'none' and 'model' in fingerprints and fingerprints['model'] is None:
        required.remove('model')
    if not all(isinstance(fingerprints.get(k), str) and re.fullmatch(r'[0-9a-f]{64}', fingerprints[k]) for k in required):
        raise ValueError('missing input fingerprint')
    if not conn.execute(text("SELECT 1 FROM governance_publish WHERE publish_id=:p AND status='published' FOR SHARE"),
                        {'p': publish_id}).scalar():
        raise ValueError('not a published baseline')
    return _put(conn, 'wave03_index', dict(index_version=index_version, publish_id=publish_id, model=model,
                fingerprints=fingerprints), 'index_version', 'index_version', {'fingerprints': 'jsonb'})


def _draft(conn, version):
    r = conn.execute(text("""SELECT i.* FROM wave03_index i JOIN governance_publish p USING(publish_id)
        WHERE i.index_version=:v AND i.status='draft' AND p.status='published' FOR SHARE"""), {'v': version}).mappings().one_or_none()
    if not r:
        raise ValueError('index is not a writable draft')
    return r


def _source(conn, version, org_code, building_id, track, inspection_id, column):
    index = _draft(conn, version)
    row = conn.execute(text("""SELECT * FROM published_timeline_snapshot WHERE publish_id=:p AND
        building_id=:b AND inspection_id=:i AND track=:t AND org_scope='assigned' AND org_code=:o
        AND btrim(org_code)<>'' AND raw_id IS NOT NULL"""), dict(p=index['publish_id'], b=building_id,
        i=inspection_id, t=track, o=org_code)).mappings().one_or_none()
    if not row or not re.fullmatch('[A-Z]+', column):
        raise ValueError('source outside authorized snapshot')
    cells = [c['value'] for c in row['payload'] if c['col_letter'] == column]
    if len(cells) != 1 or not isinstance(cells[0], str):
        raise ValueError('missing or ambiguous text cell')
    locator = dict(raw_id=row['raw_id'], sheet=row['sheet'], cell=f"{column}{row['row_no']}",
                   source_sha256=row['source_sha256'], text_sha256=_hash(cells[0].encode()))
    return row, locator, cells[0]


def save_extraction(conn, version, org_code, building_id, track, inspection_id, column, findings,
                    quality='ok', reason=None):
    row, loc, original = _source(conn, version, org_code, building_id, track, inspection_id, column)
    for f in findings:
        if not (type(f['start']) is int and type(f['end']) is int and 0 <= f['start'] < f['end'] <= len(original)
                and f['polarity'] in ('positive', 'negative', 'unknown')):
            raise ValueError('invalid finding span or polarity')
    values = dict(index_version=version, publish_id=row['publish_id'], building_id=building_id, track=track,
                  inspection_id=inspection_id, source_cell=loc['cell'], source_text=original,
                  findings=findings, quality=quality, reason=reason)
    return _put(conn, 'wave03_extraction', values, 'index_version,building_id,track,inspection_id,source_cell',
                'source_cell', {'findings': 'jsonb'})


def _chunk(conn, version, corpus, source, view, fragment_no, content, locator, **fields):
    values = dict(index_version=version, corpus=corpus, source_id=json.dumps(source, separators=(',', ':')),
                  view=view, fragment_no=fragment_no, content=content, content_sha256=_hash(content.encode()),
                  locator=locator, **fields)
    return _put(conn, 'kb_chunk', values, 'index_version,corpus,source_id,view,fragment_no', 'chunk_id',
                {'locator': 'jsonb', 'defect_tags': 'text[]'})


def project_defects(conn, version, org_code, building_id, inspection_id):
    """Explicit offline projection of a completed event; retain other extractors' rows.

    Use the same transaction as the last extraction batch for this event. The mutable
    Wave 01 projection is never an input to historical retrieval or replay.
    """
    if not conn.in_transaction():
        raise ValueError('projection requires an open transaction')
    with conn.begin_nested():
        return _project_event(conn, version, org_code, building_id, inspection_id)


def _project_event(conn, version, org_code, building_id, inspection_id):
    index = _draft(conn, version)
    args = dict(v=version, p=index['publish_id'], b=building_id, o=org_code, i=inspection_id)
    current = conn.execute(text("""SELECT r.*, batch.source_sha256 FROM inspections i JOIN raw_rows r USING(raw_id)
        JOIN import_batch batch ON batch.batch_id=r.batch_id WHERE i.inspection_id=:i
        AND i.building_id=:b AND i.org_scope='assigned' AND i.org_code=:o AND i.status='active'
        FOR UPDATE OF i FOR SHARE OF r,batch"""), args).mappings().one_or_none()
    rows = conn.execute(text("""SELECT x.*, s.raw_id,s.payload,s.source_sha256,s.sheet,s.row_no FROM wave03_extraction x JOIN published_timeline_snapshot s
        USING(publish_id,building_id,track,inspection_id) WHERE index_version=:v AND publish_id=:p
        AND building_id=:b AND inspection_id=:i AND org_scope='assigned' AND org_code=:o
        ORDER BY track,source_cell FOR SHARE"""), args).mappings().all()
    if not current or not rows or any(r['quality']=='failed' for r in rows):
        raise ValueError('current event does not match completed extraction')
    for r in rows:
        if any(r[k] != current[k] for k in ('raw_id','source_sha256','sheet','row_no','payload')):
            raise ValueError('source row differs from published snapshot')
        cells = [cell['value'] for cell in r['payload'] if f"{cell['col_letter']}{r['row_no']}" == r['source_cell']]
        if cells != [r['source_text']]:
            raise ValueError('extraction cell differs from source')
        for f in r['findings']:
            if (not isinstance(f, dict) or set(f) - {'start','end','part','defect','severity','polarity','temporal','width_mm','length_m'}
                    or not isinstance(f.get('defect'), str) or not f['defect'].strip()
                    or type(f.get('start')) is not int or type(f.get('end')) is not int
                    or not 0 <= f['start'] < f['end'] <= len(r['source_text'])
                    or f.get('polarity') not in ('positive','negative','unknown')
                    or f.get('temporal', 'unspecified') not in ('current','historical','unspecified')
                    or any(f.get(k) is not None and not isinstance(f[k], str) for k in ('part','severity'))
                    or any(f.get(k) is not None and not re.fullmatch(r'\d+(?:\.\d+)?', str(f[k]))
                           for k in ('width_mm','length_m'))):
                raise ValueError('invalid persisted finding')
    conn.execute(text("DELETE FROM defects WHERE inspection_id=:i AND extracted_by='wave03'"), args)
    count = 0
    for row in rows:
        if row['quality'] == 'skipped':
            continue
        for f in row['findings']:
            if f['polarity'] != 'positive' or f.get('temporal') == 'historical':
                continue
            count += conn.execute(text("""INSERT INTO defects(inspection_id,part,defect_type,severity,description,
                raw_start,raw_end,width_mm,length_m,extracted_by,extractor_version)
                VALUES (:i,:part,:defect,:severity,:quote,:start,:end,:width,:length,'wave03',:extractor)
                ON CONFLICT(dedupe_key) DO NOTHING"""), dict(i=inspection_id, part=f.get('part'), defect=f['defect'],
                severity=f.get('severity'), quote=row['source_text'][f['start']:f['end']], start=f['start'], end=f['end'],
                width=f.get('width_mm'), length=f.get('length_m'), extractor=index['fingerprints']['extractor'])).rowcount
    return count


def save_case_chunk(conn, version, org_code, building_id, track, inspection_id, column, view, content,
                    fragment_no=0, defect_tags=(), *, structure_type=None, build_year=None, floors_count=None):
    row, loc, original = _source(conn, version, org_code, building_id, track, inspection_id, column)
    if row['mapping_status'] != 'mapped' or row['grade_code'] not in CLASSES.get(track, ()):
        raise ValueError('missing mapped label')
    if view != 'summary' and content not in original:
        raise ValueError('fragment not in source cell')
    return _chunk(conn, version, 'case', [inspection_id, track], view, fragment_no, content, loc,
                  publish_id=row['publish_id'], track=track, building_id=building_id, inspection_id=inspection_id,
                  org_code=org_code, detection_date=row['detection_date'], edition_era=row['edition_era'],
                  structure_type=structure_type, build_year=build_year, floors_count=floors_count,
                  defect_tags=sorted(set(defect_tags)))


def save_embedding(conn, version, chunk_id, corpus, model, vector):
    index = _draft(conn, version)
    if index['model'] != model or not conn.execute(text('SELECT 1 FROM kb_chunk WHERE chunk_id=:c AND index_version=:v'),
                                                   dict(c=chunk_id, v=version)).scalar():
        raise ValueError('embedding version mismatch')
    halfvec = conn.scalar(text("""SELECT format('%I.halfvec(1024)', n.nspname) FROM pg_catalog.pg_extension e
        JOIN pg_catalog.pg_namespace n ON n.oid=e.extnamespace WHERE e.extname='vector'"""))
    return _put(conn, 'kb_embedding', dict(chunk_id=chunk_id, corpus=corpus, model=model,
                emb=json.dumps(list(vector), allow_nan=False)), 'chunk_id,model', 'chunk_id', {'emb': halfvec})


def case_candidates(conn, version, publish_id, org_code, track, target_building, *, before=None):
    """Authorized offline ranking inputs; suggestions are display-only. Supply before for backtests."""
    sql = """SELECT c.* FROM kb_chunk c JOIN wave03_index i USING(index_version,publish_id)
        JOIN governance_publish p USING(publish_id) WHERE c.corpus='case' AND c.active AND i.status='ready'
        AND p.status='published' AND i.index_version=:v AND i.publish_id=:p AND c.org_code=:o
        AND c.track=:t AND c.building_id<>:b AND c.view IN ('summary','observation')"""
    if before is not None:
        sql += ' AND c.detection_date < :before'
    return conn.execute(text(sql+' ORDER BY c.source_id,c.view,c.fragment_no'),
                        dict(v=version, p=publish_id, o=org_code, t=track, b=target_building, before=before)).mappings().all()


def _save_backtest(conn, version, track, run_key, split, params, metrics, predictions, code_sha256):
    """Persist a draft only. This module never approves a run or enables inference."""
    return _put(conn, 'backtest_run', dict(index_version=version, track=track, run_key=run_key, split=split,
                params=params, metrics=metrics, predictions=predictions, code_sha256=code_sha256, status='draft'),
                'index_version,track,run_key', 'backtest_run_id',
                dict.fromkeys(('split', 'params', 'metrics', 'predictions'), 'jsonb'))


_CLAUSES = """SELECT c.*, e.doc_sha256, e.pdf_path FROM clauses c JOIN standard_edition e USING(edition_id)
    WHERE c.download_verified AND c.transcription_verified AND c.applicability_status='confirmed' AND c.text_part='正文'
    AND e.status='现行' AND c.page_from>=1 AND c.page_to>=c.page_from
    AND (SELECT count(*) FROM standard_page_audit a WHERE a.edition_id=c.edition_id
         AND a.page_no BETWEEN c.page_from AND c.page_to AND a.readability='readable') = c.page_to::bigint-c.page_from+1"""


def _verified_locator(row, pdf_root):
    if not row['pdf_path'] or not row['doc_sha256']:
        return None
    root = Path(pdf_root).resolve()
    try:
        path = (root / row['pdf_path']).resolve()
        if not path.is_relative_to(root):
            return None
        data = path.read_bytes()
        if _hash(data) != row['doc_sha256']:
            return None
        pages = PdfReader(BytesIO(data)).pages
        if row['page_to'] > len(pages):
            return None
        def normalized(value):
            return ''.join(unicodedata.normalize('NFC', value).split())
        parts = [normalized(pages[i].extract_text() or '') for i in range(row['page_from']-1, row['page_to'])]
        if not all(parts) or not normalized(row['text']):
            return None
        # The clause must actually start on the first and end on the last cited page.
        needle = normalized(row['clause_no'] + row['text'])
        joined = ''.join(parts)
        start = joined.find(needle, max(0, len(joined)-len(parts[-1])-len(needle)+1))
        if start < 0 or start >= len(parts[0]):
            return None
    except (OSError, PyPdfError, ValueError, RecursionError):
        return None
    return dict(doc_sha256=row['doc_sha256'], page_from=row['page_from'], page_to=row['page_to'])


def save_standard_chunk(conn, version, edition_id, clause_id, pdf_root):
    index = _draft(conn, version)
    row = conn.execute(text(_CLAUSES + ' AND c.edition_id=:e AND c.clause_id=:c'),
                       dict(e=edition_id, c=clause_id)).mappings().one_or_none()
    locator = _verified_locator(row, pdf_root) if row else None
    if not locator:
        raise ValueError('clause not verified against readable physical pages')
    return _chunk(conn, version, 'standard', [edition_id, clause_id], 'clause', 0, row['text'], locator,
                  publish_id=index['publish_id'], edition_id=edition_id, clause_id=clause_id,
                  clause_no=row['clause_no'], parent_id=row['parent_id'], text_part=row['text_part'], citable=True)


def standard_candidates(conn, version, publish_id, track, editions, as_of, pdf_root):
    allowed = EDITIONS.get(track, set())
    if editions is not None:
        allowed = allowed.intersection(editions)
    rows = conn.execute(text(f"""WITH verified AS ({_CLAUSES})
        SELECT k.*, v.text,v.pdf_path,v.doc_sha256,v.page_from,v.page_to FROM kb_chunk k
        JOIN wave03_index i USING(index_version,publish_id) JOIN governance_publish p USING(publish_id)
        JOIN verified v USING(edition_id,clause_id) WHERE k.corpus='standard' AND k.citable AND k.active
        AND k.text_part=v.text_part AND k.content=v.text AND k.clause_no=v.clause_no
        AND k.index_version=:v AND k.publish_id=:p AND i.status='ready' AND p.status='published'
        AND k.edition_id=ANY(CAST(:editions AS text[])) AND EXISTS (SELECT 1 FROM track_standard_rule r
            WHERE r.edition_id=k.edition_id AND r.track=:t AND r.review_status='confirmed'
            AND r.valid_from<=:d AND r.valid_to IS NULL)
        ORDER BY k.edition_id,k.clause_no,k.chunk_id"""), dict(v=version, p=publish_id, t=track,
            editions=sorted(allowed), d=as_of)).mappings()
    return [r for r in rows if _verified_locator(r, pdf_root) == r['locator']]


def _resolve_jieba_and_vector_types(conn):
    schemas = dict(conn.execute(text("""
        SELECT e.extname, n.nspname FROM pg_catalog.pg_extension e
        JOIN pg_catalog.pg_namespace n ON n.oid=e.extnamespace
        WHERE e.extname IN ('vector','pg_trgm','pg_jieba')
    """)).all())
    if schemas.keys() != {'vector', 'pg_trgm', 'pg_jieba'}:
        raise ValueError('PG16 extensions vector, pg_trgm, pg_jieba are required')
    return schemas


def ingest_snapshot(conn, version, snapshot_raw: bytes, expected_sha256: str, pdf_root: Path,
                    *, corpus_sha256: str | None = None, predictions_raw: bytes | None = None) -> dict:
    """Idempotently ingest a frozen S4 Snapshot (+ optional enrich predictions) into PG16 and mark index ready."""
    if not conn.in_transaction():
        raise ValueError('ingest_snapshot requires an open transaction')
    actual_sha = _hash(snapshot_raw)
    if actual_sha != expected_sha256:
        raise ValueError('snapshot digest mismatch')
    snap = Snapshot.model_validate_json(snapshot_raw, strict=True)
    if snap.index_version != version:
        raise ValueError('snapshot index_version mismatch')
    publish_id = int(snap.publish_id)
    model_name = snap.model or 'none'
    fingerprints = {
        'extractor': snap.extractor,
        'dictionary': snap.dictionary,
        'clauses': snap.clause_ledger,
        'model': snap.model,
        'manifest': corpus_sha256 or actual_sha,
        'index': actual_sha,
    }
    with conn.begin_nested():
        existing = conn.execute(
            text("SELECT status, fingerprints FROM wave03_index WHERE index_version=:v FOR UPDATE"),
            {'v': version},
        ).mappings().one_or_none()
        if existing is None:
            create_index(conn, version, publish_id, model_name, fingerprints)
        elif existing['status'] == 'retired':
            raise ValueError('cannot ingest into retired index_version')
        else:
            for k, v in fingerprints.items():
                if existing['fingerprints'].get(k) != v:
                    raise ValueError('index_version already bound to different fingerprints')
            if existing['status'] == 'ready':
                return {'index_version': version, 'status': 'ready', 'already_ready': True}

        extractions_saved = 0
        if predictions_raw is not None:
            for line in predictions_raw.splitlines():
                if not line.strip():
                    continue
                pred = json.loads(line)
                if str(pred.get('publish_id')) != str(publish_id):
                    raise ValueError('prediction publish_id mismatch')
                sc = str(pred.get('source_cell') or '')
                parts = sc.split(':', 2)
                if len(parts) != 3:
                    raise ValueError('invalid source_cell locator')
                src_sha, sheet, coord = parts
                m = re.fullmatch(r'([A-Z]+)(\d+)', coord)
                if not m:
                    raise ValueError('invalid coordinate in source_cell')
                col, row_no = m.group(1), int(m.group(2))
                snap_row = conn.execute(text("""
                    SELECT building_id, org_code FROM published_timeline_snapshot
                    WHERE publish_id=:p AND track=:t AND source_sha256=:s AND sheet=:sh AND row_no=:rn
                      AND org_scope='assigned' AND btrim(org_code)<>''
                    LIMIT 1
                """), {'p': publish_id, 't': pred['track'], 's': src_sha, 'sh': sheet, 'rn': row_no}).mappings().first()
                if not snap_row:
                    continue
                insp_id = conn.scalar(text("""
                    SELECT inspection_id FROM published_timeline_snapshot
                    WHERE publish_id=:p AND building_id=:b AND track=:t AND source_sha256=:s AND sheet=:sh AND row_no=:rn
                    LIMIT 1
                """), {'p': publish_id, 'b': snap_row['building_id'], 't': pred['track'],
                       's': src_sha, 'sh': sheet, 'rn': row_no})
                q_map = {'high': 'ok', 'degraded': 'degraded', 'review': 'failed'}
                quality = 'skipped' if pred.get('is_template') else q_map.get(pred.get('quality'), 'failed')
                reason = None
                if quality != 'ok':
                    issues = [str(i.get('reason') or '') for i in (pred.get('issues') or []) if i.get('reason')]
                    reason = ','.join(issues) or ('template' if quality == 'skipped' else quality)
                save_extraction(conn, version, snap_row['org_code'], int(snap_row['building_id']),
                                pred['track'], insp_id, col, pred.get('findings') or [],
                                quality=quality, reason=reason)
                extractions_saved += 1

        case_chunks = 0
        embeddings_saved = 0
        for c in snap.cases:
            if not (c.active and c.identity_confirmed and not c.boilerplate and c.mapped_label in CLASSES[c.track]):
                continue
            b_id = int(c.building)
            pts = conn.execute(text("""
                SELECT raw_id, sheet, row_no, source_sha256, detection_date, edition_era
                FROM published_timeline_snapshot
                WHERE publish_id=:p AND building_id=:b AND track=:t AND inspection_id=:i
                  AND org_scope='assigned' AND org_code=:o AND raw_id IS NOT NULL
            """), dict(p=publish_id, b=b_id, t=c.track, i=c.inspection_id, o=c.org)).mappings().one_or_none()
            if pts is None:
                raise ValueError('snapshot case missing from published_timeline_snapshot')
            tags = sorted(set(c.tags.triples or (*c.tags.part, *c.tags.defect, *c.tags.severity)))
            summary_fields = [c.structure, c.year, c.floors, c.track, c.edition_era,
                              *c.tags.part, *c.tags.defect, *c.tags.severity, *c.tags.triples]
            summary_text = ' '.join(str(x) for x in summary_fields if x is not None).strip()
            base_loc = dict(raw_id=pts['raw_id'], sheet=pts['sheet'], row_no=int(pts['row_no']),
                            source_sha256=pts['source_sha256'])
            if summary_text:
                cid = _chunk(conn, version, 'case', [c.inspection_id, c.track], 'summary', 0, summary_text,
                             {**base_loc, 'summary_cells': list(c.summary_cells)},
                             publish_id=publish_id, track=c.track, building_id=b_id,
                             inspection_id=c.inspection_id, org_code=c.org,
                             detection_date=c.inspected, edition_era=c.edition_era,
                             structure_type=c.structure, build_year=c.year, floors_count=c.floors,
                             defect_tags=tags)
                case_chunks += 1
                if snap.model and digest(summary_text) in snap.vectors:
                    save_embedding(conn, version, cid, 'case', snap.model, snap.vectors[digest(summary_text)])
                    embeddings_saved += 1

            frag = 0
            for obs in c.observations:
                for a, b in obs.spans:
                    piece = obs.raw[a:b]
                    if not piece.strip():
                        continue
                    cid = _chunk(conn, version, 'case', [c.inspection_id, c.track], 'observation', frag, piece,
                                 {**base_loc, 'cell': obs.cell, 'start': a, 'end': b},
                                 publish_id=publish_id, track=c.track, building_id=b_id,
                                 inspection_id=c.inspection_id, org_code=c.org,
                                 detection_date=c.inspected, edition_era=c.edition_era,
                                 structure_type=c.structure, build_year=c.year, floors_count=c.floors,
                                 defect_tags=tags)
                    frag += 1
                    case_chunks += 1
                    if snap.model and digest(piece) in snap.vectors:
                        save_embedding(conn, version, cid, 'case', snap.model, snap.vectors[digest(piece)])
                        embeddings_saved += 1

            if c.suggestion.strip():
                _chunk(conn, version, 'case', [c.inspection_id, c.track], 'suggestion', 0, c.suggestion.strip(),
                       {**base_loc, 'suggestion_cell': c.suggestion_cell},
                       publish_id=publish_id, track=c.track, building_id=b_id,
                       inspection_id=c.inspection_id, org_code=c.org,
                       detection_date=c.inspected, edition_era=c.edition_era,
                       structure_type=c.structure, build_year=c.year, floors_count=c.floors,
                       defect_tags=tags)
                case_chunks += 1

        standard_chunks = 0
        for cl in snap.clauses:
            if not (cl.active and cl.citable and cl.text_part == '正文' and cl.reviewed_by and cl.reviewed_on):
                continue
            clause_id = conn.scalar(text("""
                SELECT clause_id FROM clauses
                WHERE edition_id=:e AND clause_no=:n AND text_part='正文'
                LIMIT 1
            """), {'e': cl.edition, 'n': cl.number})
            if clause_id is None:
                raise ValueError(f'missing DB clause for {cl.edition} {cl.number}')
            cid = save_standard_chunk(conn, version, cl.edition, clause_id, pdf_root)
            standard_chunks += 1
            if snap.model and digest(cl.text) in snap.vectors:
                save_embedding(conn, version, cid, 'standard', snap.model, snap.vectors[digest(cl.text)])
                embeddings_saved += 1

        conn.execute(text("UPDATE wave03_index SET status='ready' WHERE index_version=:v"), {'v': version})
    return {
        'index_version': version,
        'publish_id': publish_id,
        'status': 'ready',
        'extractions_saved': extractions_saved,
        'case_chunks': case_chunks,
        'standard_chunks': standard_chunks,
        'embeddings_saved': embeddings_saved,
    }


def search_persisted_chunks(conn, version: str, publish_id: int, query: Query, *,
                            query_vector: list[float] | None = None,
                            mode: str = 'hybrid', limit: int = 10) -> list[dict]:
    """Query persisted kb_chunk & kb_embedding tables directly in PG16 using RRF fusion."""
    q = Query.model_validate(query.model_dump(), strict=True)
    if mode not in MODES[q.channel] or not 1 <= limit <= 50:
        raise ValueError('invalid ranking mode or limit')
    routes = MODES[q.channel][mode]
    schemas = _resolve_jieba_and_vector_types(conn)
    jieba_cfg = f"{schemas['pg_jieba']}.jiebacfg"
    vec_ns = schemas['vector']
    trgm_ns = schemas['pg_trgm']

    idx = conn.execute(text("""
        SELECT i.model FROM wave03_index i
        JOIN governance_publish p USING (publish_id)
        WHERE i.index_version=:v AND i.publish_id=:p AND i.status='ready' AND p.status='published'
    """), {'v': version, 'p': int(publish_id)}).mappings().one_or_none()
    if idx is None:
        raise ValueError('ready wave03_index for published snapshot not found')
    if 'vector' in routes and (idx['model'] == 'none' or query_vector is None):
        raise ValueError('missing query embedding for vector route')

    ranks: dict[int, dict[str, int]] = {}
    meta: dict[int, dict] = {}
    exact_ids: set[int] = set()

    if q.channel == 'A':
        before_sql = ' AND c.detection_date < :before' if q.before is not None else ''
        view_sql = " AND c.view = 'summary'" if mode == 'summary_only' else " AND c.view IN ('summary','observation')"
        base_where = f"""c.index_version=:v AND c.publish_id=:p AND c.corpus='case' AND c.active
            AND c.org_code=:org AND c.track=:track AND c.building_id<>:bldg
            AND (c.detection_date IS NULL OR c.detection_date <= :as_of) {before_sql} {view_sql}"""
        params = dict(v=version, p=int(publish_id), org=q.org, track=q.track,
                      bldg=int(q.building), as_of=q.as_of, before=q.before, qtext=q.text)
        rows = conn.execute(text(f"SELECT c.* FROM kb_chunk c WHERE {base_where}"), params).mappings().all()
        for r in rows:
            meta[int(r['chunk_id'])] = dict(r)
        if not meta:
            return []

        if 'text' in routes:
            fts_rows = conn.execute(text(f"""
                SELECT c.chunk_id, ts_rank_cd(c.tsv, plainto_tsquery(:jcfg, :qtext)) AS score
                FROM kb_chunk c
                WHERE {base_where} AND c.tsv @@ plainto_tsquery(:jcfg, :qtext)
                ORDER BY score DESC, c.source_id ASC, c.view ASC, c.fragment_no ASC
                LIMIT 50
            """), {**params, 'jcfg': jieba_cfg}).all()
            for rnk, (cid, _) in enumerate(fts_rows, 1):
                ranks.setdefault(int(cid), {})['text'] = rnk

        if 'vector' in routes:
            vec_lit = '[' + ','.join(map(str, query_vector)) + ']'
            vec_rows = conn.execute(text(f"""
                SELECT c.chunk_id, (1 - (e.emb OPERATOR({vec_ns}.<=>) CAST(:qvec AS {vec_ns}.halfvec(1024)))) AS score
                FROM kb_chunk c
                JOIN kb_embedding e ON e.chunk_id=c.chunk_id AND e.corpus=c.corpus AND e.model=:m
                WHERE {base_where}
                ORDER BY score DESC, c.source_id ASC, c.view ASC, c.fragment_no ASC
                LIMIT 50
            """), {**params, 'm': idx['model'], 'qvec': vec_lit}).all()
            for rnk, (cid, sc) in enumerate(vec_rows, 1):
                if sc and sc > 0:
                    ranks.setdefault(int(cid), {})['vector'] = rnk

        if 'tags' in routes:
            q_tags = sorted(set(q.tags.triples or (*q.tags.part, *q.tags.defect, *q.tags.severity)))
            if q_tags:
                scored = []
                for cid, r in meta.items():
                    if r['view'] != 'summary':
                        continue
                    sc = _jaccard(q_tags, r['defect_tags'] or [])
                    if sc > 0:
                        scored.append((-sc, r['source_id'], cid))
                for rnk, (_, _, cid) in enumerate(sorted(scored)[:50], 1):
                    ranks.setdefault(cid, {})['tags'] = rnk

        class _Cand:
            def __init__(self, r):
                self.structure = r['structure_type']
                self.year = r['build_year']
                self.floors = r['floors_count']

        # Merge view ranks per inspection_id (Master Plan §3.2 step 4), then deduplicate by building_id.
        insp_ranks: dict[str, dict[str, int]] = {}
        insp_rep: dict[str, tuple[float, int]] = {}
        for cid, rmap in ranks.items():
            r = meta[cid]
            iid = r['inspection_id']
            merged = insp_ranks.setdefault(iid, {})
            for route_name, rnk in rmap.items():
                if route_name not in merged or rnk < merged[route_name]:
                    merged[route_name] = rnk
            slice_sc = sum(1 / (60 + val) for val in rmap.values())
            prev = insp_rep.get(iid)
            if prev is None or slice_sc > prev[0] or (slice_sc == prev[0] and r['view'] == 'summary' and meta[prev[1]]['view'] != 'summary'):
                insp_rep[iid] = (slice_sc, cid)

        scores = {}
        for iid, rmap in insp_ranks.items():
            rep_cid = insp_rep[iid][1]
            sc = sum(1 / (60 + val) for val in rmap.values())
            if mode != 'no_soft':
                sc *= 1 + 0.02 * _soft(q, _Cand(meta[rep_cid]))
            scores[iid] = sc

        hits, seen_buildings = [], set()
        for iid in sorted(scores, key=lambda k: (-scores[k], k)):
            cid = insp_rep[iid][1]
            r = meta[cid]
            bid = int(r['building_id'])
            if bid in seen_buildings:
                continue
            seen_buildings.add(bid)
            hits.append(dict(chunk_id=cid, building_id=bid, inspection_id=iid,
                             view=r['view'], score=scores[iid], ranks=insp_ranks[iid],
                             content=r['content'], locator=r['locator'], defect_tags=list(r['defect_tags'] or [])))
            if len(hits) == limit:
                break
        return hits

    # Channel B: Standard Clauses
    allowed_editions = sorted(EDITIONS.get(q.track, set()))
    base_where = """k.index_version=:v AND k.publish_id=:p AND k.corpus='standard'
        AND k.citable AND k.active AND k.text_part='正文'
        AND k.edition_id=ANY(CAST(:editions AS text[]))
        AND EXISTS (SELECT 1 FROM track_standard_rule r
                    WHERE r.edition_id=k.edition_id AND r.track=:track
                      AND r.review_status='confirmed' AND r.valid_from<=:as_of AND r.valid_to IS NULL)
        AND EXISTS (SELECT 1 FROM clauses cl JOIN standard_edition se USING(edition_id)
                    WHERE cl.clause_id=k.clause_id AND cl.download_verified AND cl.transcription_verified
                      AND cl.applicability_status='confirmed' AND se.status='现行'
                      AND (SELECT count(*) FROM standard_page_audit a
                           WHERE a.edition_id=cl.edition_id AND a.page_no BETWEEN cl.page_from AND cl.page_to
                             AND a.readability='readable') = cl.page_to::bigint - cl.page_from + 1)"""
    params = dict(v=version, p=int(publish_id), editions=allowed_editions, track=q.track,
                  as_of=q.as_of, qtext=q.text, qno=q.number, qstd=q.standard_no)
    rows = conn.execute(text(f"SELECT k.* FROM kb_chunk k WHERE {base_where}"), params).mappings().all()
    for r in rows:
        cid = int(r['chunk_id'])
        meta[cid] = dict(r)
        if (q.number or q.standard_no) and (not q.number or r['clause_no'] == q.number) and (
            not q.standard_no or r['edition_id'] == q.standard_no
        ):
            exact_ids.add(cid)
    if not meta:
        return []

    if 'text' in routes:
        fts_rows = conn.execute(text(f"""
            SELECT k.chunk_id, ts_rank_cd(k.tsv, plainto_tsquery(:jcfg, :qtext)) AS score
            FROM kb_chunk k
            WHERE {base_where} AND k.tsv @@ plainto_tsquery(:jcfg, :qtext)
            ORDER BY score DESC, k.edition_id ASC, k.clause_no ASC
            LIMIT 50
        """), {**params, 'jcfg': jieba_cfg}).all()
        for rnk, (cid, _) in enumerate(fts_rows, 1):
            ranks.setdefault(int(cid), {})['text'] = rnk

    if 'trgm' in routes:
        trgm_rows = conn.execute(text(f"""
            SELECT k.chunk_id, {trgm_ns}.similarity(k.content, :qtext) AS score
            FROM kb_chunk k
            WHERE {base_where} AND {trgm_ns}.similarity(k.content, :qtext) > 0
            ORDER BY score DESC, k.edition_id ASC, k.clause_no ASC
            LIMIT 50
        """), params).all()
        for rnk, (cid, _) in enumerate(trgm_rows, 1):
            ranks.setdefault(int(cid), {})['trgm'] = rnk

    if 'vector' in routes:
        vec_lit = '[' + ','.join(map(str, query_vector)) + ']'
        vec_rows = conn.execute(text(f"""
            SELECT k.chunk_id, (1 - (e.emb OPERATOR({vec_ns}.<=>) CAST(:qvec AS {vec_ns}.halfvec(1024)))) AS score
            FROM kb_chunk k
            JOIN kb_embedding e ON e.chunk_id=k.chunk_id AND e.corpus=k.corpus AND e.model=:m
            WHERE {base_where}
            ORDER BY score DESC, k.edition_id ASC, k.clause_no ASC
            LIMIT 50
        """), {**params, 'm': idx['model'], 'qvec': vec_lit}).all()
        for rnk, (cid, sc) in enumerate(vec_rows, 1):
            if sc and sc > 0:
                ranks.setdefault(int(cid), {})['vector'] = rnk

    scores = {cid: sum(1 / (60 + r) for r in ranks.get(cid, {}).values()) for cid in ranks.keys() | exact_ids}
    hits = []
    for cid in sorted(scores, key=lambda k: (k not in exact_ids, -scores[k], meta[k]['edition_id'], meta[k]['clause_no'])):
        r = meta[cid]
        hits.append(dict(chunk_id=cid, edition_id=r['edition_id'], clause_no=r['clause_no'],
                         exact=cid in exact_ids, score=scores[cid], ranks=ranks.get(cid, {}),
                         content=r['content'], locator=r['locator']))
        if len(hits) == limit:
            break
    return hits

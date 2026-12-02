"""Runs against its own randomly port-mapped PG16 container, never DATABASE_URL."""

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from pipeline import wave03_store as store

ROOT = Path(__file__).resolve().parents[2]
OLD = '0004_wave02_s3_review_fixes'
NEW = '0006_wave03_fixes'
FP = dict.fromkeys(('extractor', 'dictionary', 'clauses', 'model', 'manifest'), 'a'*64)


def docker(*args):
    return subprocess.check_output(['docker', *args], text=True).strip()


@pytest.fixture(scope='module', params=['public','wave01_isolated'])
def engine(request):
    if not shutil.which('docker') or subprocess.run(['docker', 'image', 'inspect', 'house-safety-kb-db'],
                                                     capture_output=True).returncode:
        pytest.skip('requires Docker and locally built house-safety-kb-db image')
    password = secrets.token_hex(16)
    cid = docker('run', '--rm', '-d', '-p', '127.0.0.1::5432', '-e', 'POSTGRES_DB=wave03_test',
                 '-e', f'POSTGRES_PASSWORD={password}', 'house-safety-kb-db')
    try:
        port = docker('port', cid, '5432/tcp').removeprefix('127.0.0.1:')
        assert port.isdecimal()
        url = f'postgresql+psycopg://postgres:{password}@127.0.0.1:{port}/wave03_test'
        for _ in range(100):
            if subprocess.run(['docker', 'exec', cid, 'pg_isready', '-h', '127.0.0.1'], capture_output=True).returncode == 0:
                break
            time.sleep(.2)
        if request.param == 'wave01_isolated':
            admin = create_engine(url)
            try:
                with admin.begin() as c:
                    for ext in ('vector','pg_jieba','pg_trgm'):
                        c.exec_driver_sql(f'CREATE EXTENSION {ext} WITH SCHEMA public')
                    c.exec_driver_sql('CREATE SCHEMA wave01_isolated')
            finally:
                admin.dispose()
            url += '?options=--search_path=wave01_isolated'
        db = create_engine(url)
        try:
            def migrate(action, revision):
                subprocess.run([sys.executable, '-m', 'alembic', action, revision], cwd=ROOT,
                               env={**os.environ, 'DATABASE_URL': url}, check=True)
                with db.connect() as c:
                    assert c.scalar(text('SELECT version_num FROM alembic_version')) == revision
            migrate('upgrade', OLD)
            migrate('upgrade', NEW)
            migrate('downgrade', OLD)
            migrate('upgrade', NEW)
            yield db
        finally:
            db.dispose()
    finally:
        docker('rm', '-f', cid)


@pytest.fixture
def baseline(engine):
    with engine.begin() as c:
        b = c.scalar(text("INSERT INTO import_batch(source_namespace,source_file,source_sha256) VALUES ('fixture','anon',:s) RETURNING batch_id"), {'s': secrets.token_hex(32)})
        p = c.scalar(text("INSERT INTO governance_publish(batch_id,status,mapping_version) VALUES (:b,'published','1') RETURNING publish_id"), {'b': b})
        v = f'index-{p}'
        store.create_index(c, v, p, 'm', FP)
        for building, track, event, org, day in [(1,'safety','both','A',1), (1,'repair_fund','both','A',1),
                (2,'safety','self','A',1), (3,'safety','other','B',1), (4,'safety','today','A',2),
                (5,'safety','future','A',3)]:
            c.execute(text("""INSERT INTO published_timeline_snapshot(publish_id,building_id,track,inspection_id,
                detection_date,mapping_status,grade_code,mapping_version,batch_id,org_code,org_scope,raw_id,payload,
                source_file,source_sha256,sheet,row_no) VALUES (:p,:b,:t,:i,:d,'mapped',:grade,'1',:batch,:o,
                'assigned','raw',CAST(:cells AS jsonb),'anon',:sha,'sheet',2)"""), dict(p=p,b=building,t=track,i=event,
                d=date(2020,1,day),batch=b,o=org,grade='Bsu' if track=='safety' else 'eligible',
                sha='a'*64,cells=json.dumps([dict(col_letter='H',value='wall crack')])))
    return v,p


def test_resume_and_candidate_boundaries(engine, baseline):
    v,p = baseline
    def write(c, org='A', building=1, track='safety', event='both', content='summary'):
        return store.save_case_chunk(c,v,org,building,track,event,'H','summary',content)
    def read(c, org='A', track='safety', version=v):
        return store.case_candidates(c,version,p,org,track,2,before=date(2020,1,2))
    with engine.begin() as c:
        for bad in ('g', 'eligible', 'Bu', None):
            sp = c.begin_nested()
            c.execute(text("UPDATE published_timeline_snapshot SET grade_code=:g WHERE publish_id=:p AND track='safety'"),dict(g=bad,p=p))
            with pytest.raises(ValueError, match='missing mapped label'):
                write(c)
            assert c.scalar(text('SELECT count(*) FROM kb_chunk WHERE index_version=:v'), dict(v=v)) == 0
            sp.rollback()
        chunk = write(c)
        store.save_embedding(c,v,chunk,'case','m',[.1]*1024)
        assert not read(c)
    with engine.begin() as c:
        assert write(c) == chunk
        assert store.save_embedding(c,v,chunk,'case','m',[.1]*1024) == chunk
        second = write(c,track='repair_fund')
        assert write(c,track='repair_fund') == second != chunk
        with pytest.raises(ValueError, match='different data'):
            write(c,content='changed')
        with pytest.raises(ValueError, match='outside authorized'):
            write(c,org='B')
        for org,b,event in [('A',2,'self'),('B',3,'other'),('A',4,'today'),('A',5,'future')]:
            write(c,org,b,event=event)
        finding = dict(start=5,end=10,defect='crack',polarity='positive')
        for _ in range(2):
            store.save_extraction(c,v,'A',1,'safety','both','H',[finding])
        with pytest.raises(ValueError, match='invalid finding'):
            store.save_extraction(c,v,'A',1,'safety','both','H',[dict(finding,end=20)])
        assert c.scalar(text('SELECT count(*) FROM wave03_extraction WHERE index_version=:v'),{'v':v}) == 1
        with pytest.raises(IntegrityError), c.begin_nested():
            store.save_embedding(c,v,second,'standard','m',[1]*1024)
        c.execute(text("UPDATE wave03_index SET status='ready' WHERE index_version=:v"),{'v':v})
        assert [(r['chunk_id'],r['content_sha256']) for r in read(c)] == [(chunk,hashlib.sha256(b'summary').hexdigest())]
        assert [r['chunk_id'] for r in read(c,track='repair_fund')] == [second]
        assert not read(c,org='') and not read(c,version='unknown')
        c.execute(text("UPDATE governance_publish SET status='superseded' WHERE publish_id=:p"),{'p':p})
        assert not read(c)


def test_verified_pages_only(engine, baseline, tmp_path):
    v,p = baseline
    pdf = tmp_path/'fixture.pdf'
    writer = PdfWriter()
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'),
                             NameObject('/BaseFont'): NameObject('/Helvetica')})
    for fragment in ('1', 'bo', 'dy'):
        page = writer.add_blank_page(width=100,height=100)
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
        stream = DecodedStreamObject()
        stream.set_data(f'BT /F1 10 Tf 10 50 Td ({fragment}) Tj ET'.encode())
        page[NameObject('/Contents')] = writer._add_object(stream)
    writer.write(pdf)
    with engine.begin() as c:
        c.execute(text("INSERT INTO standards(standard_id,code,name) VALUES ('std','code','name')"))
        ed = 'GB 50292-2015'
        for edition in (ed,'outside-matrix'):
            args = dict(e=edition,h=hashlib.sha256(pdf.read_bytes()).hexdigest())
            c.execute(text("INSERT INTO standard_edition(edition_id,standard_id,version,status,pdf_path,doc_sha256) VALUES (:e,'std','1','现行','fixture.pdf',:h)"),args)
            c.execute(text("INSERT INTO clauses(clause_id,edition_id,clause_no,text,page_from,page_to,download_verified,transcription_verified,applicability_status) VALUES (:e,:e,'1','body',1,3,true,true,'confirmed')"),args)
            c.execute(text("INSERT INTO track_standard_rule(track,edition_id,role,valid_from,source_note,review_status) VALUES ('safety',:e,'primary','2000-01-01','fixture','confirmed')"),args)
            c.execute(text("INSERT INTO standard_page_audit SELECT :e,x,'readable' FROM generate_series(1,4) x"),args)
            store.save_standard_chunk(c,v,edition,edition,tmp_path)
        save = lambda: store.save_standard_chunk(c,v,ed,ed,tmp_path)
        sp = c.begin_nested()
        c.execute(text("UPDATE clauses SET text='forged text'"))
        with pytest.raises(ValueError, match='not verified'):
            save()
        sp.rollback()
        chunk = save()
        assert save() == chunk
        c.execute(text("UPDATE wave03_index SET status='ready' WHERE index_version=:v"),{'v':v})
        def read(track='safety', editions=(ed,)):
            return store.standard_candidates(c,v,p,track,editions,date(2020,1,1),tmp_path)
        assert [r['chunk_id'] for r in read()] == [chunk]
        assert not read('repair_fund') and not read(editions=('outside-matrix',))
        assert [r['chunk_id'] for r in read(editions=None)] == [chunk]
        for mutation in ["UPDATE standard_page_audit SET readability='unreadable' WHERE page_no=2",
                         "UPDATE clauses SET page_to=4", "UPDATE clauses SET text_part='条文说明'",
                         "UPDATE clauses SET applicability_status='unconfirmed'",
                         "UPDATE track_standard_rule SET review_status='pending'",
                         "UPDATE track_standard_rule SET valid_to='2099-12-31'",
                         "UPDATE track_standard_rule SET valid_from='2099-12-31'"]:
            sp = c.begin_nested()
            c.execute(text(mutation))
            assert not read()
            sp.rollback()
        pdf.write_bytes(b'replacement')
        assert not read()


def test_projection_verifies_persisted_source_and_fields(engine, baseline):
    v,p = baseline
    with engine.begin() as c:
        c.execute(text("INSERT INTO buildings(building_id,zhuang_id) VALUES (1,'anon')"))
        c.execute(text("""INSERT INTO raw_rows(raw_id,batch_id,sheet,row_no,payload) SELECT raw_id,batch_id,sheet,row_no,payload
            FROM published_timeline_snapshot WHERE inspection_id='both' AND track='safety' AND publish_id=:p"""), dict(p=p))
        c.execute(text("""UPDATE published_timeline_snapshot s SET source_sha256=b.source_sha256 FROM import_batch b
            WHERE s.batch_id=b.batch_id AND s.publish_id=:p"""),dict(p=p))
        c.execute(text("INSERT INTO inspections(inspection_id,building_id,raw_id,org_scope,org_code) VALUES ('both',1,'raw','assigned','A')"))
        for _ in range(2):
            store.save_extraction(c,v,'A',1,'safety','both','H',[
                dict(start=5,end=10,defect='crack',polarity='positive'),
                dict(start=0,end=4,defect='other',polarity='negative')])
            assert store.project_defects(c,v,'A',1,'both') == 1
        assert c.execute(text('SELECT description,raw_start,raw_end FROM defects')).all() == [('crack',5,10)]
        for mutation, error in [
            ("UPDATE raw_rows SET payload='[]'", 'source row differs from published snapshot'),
            ("UPDATE import_batch SET source_sha256='wrong' WHERE batch_id=(SELECT batch_id FROM raw_rows WHERE raw_id='raw')",
             'source row differs from published snapshot'),
            ("UPDATE wave03_extraction SET source_cell='B8'", 'extraction cell differs from source'),
            ("UPDATE wave03_extraction SET source_text='changed'", 'extraction cell differs from source'),
            ("UPDATE wave03_extraction SET findings='[{\"made_up_field\":true}]'", 'invalid persisted finding')]:
            sp = c.begin_nested()
            c.exec_driver_sql(mutation)
            with pytest.raises(ValueError, match=error):
                store.project_defects(c,v,'A',1,'both')
            assert c.scalar(text('SELECT description FROM defects')) == 'crack'
            sp.rollback()


def test_persist_frozen_tracks(engine, baseline, tmp_path):
    from pipeline.backtest.retrieve import run_frozen
    from pipeline.wave03_persist import persist_frozen
    from test_backtest_retrieve import inputs, pack, checksum

    _,p = baseline
    v = f's5-{p}'
    snap, data, ledger = inputs()
    snap.update(index_version=v,publish_id=str(p),extractor=FP['extractor'],dictionary=FP['dictionary'],clause_ledger=FP['clauses'])
    data.update(publish_id=str(p),index_sha256=checksum(pack(snap)))
    ledger.update(index_version=v,publish_id=str(p),index_sha256=data['index_sha256'],export_sha256=checksum(pack(data)))
    def artifacts():
        return dict(export_raw=pack(data),snapshot_raw=pack(snap),ledger_raw=pack(ledger),
                    ledger_sha256=checksum(pack(ledger)),pdf_root=tmp_path)
    fp = dict(FP,model=None,manifest=data['corpus_sha256'],index=data['index_sha256'])
    report = json.loads(pack(run_frozen(**artifacts())))
    with engine.begin() as c:
        store.create_index(c,v,p,'none',fp)
        with pytest.raises(ValueError, match='binding'):
            persist_frozen(c,v,**artifacts())
        c.execute(text("UPDATE wave03_index SET status='ready' WHERE index_version=:v"),dict(v=v))
        for key in fp:
            sp = c.begin_nested()
            c.execute(text('UPDATE wave03_index SET fingerprints=CAST(:f AS jsonb) WHERE index_version=:v'),
                      dict(f=json.dumps(dict(fp, **{key:'e'*64})),v=v))
            with pytest.raises(ValueError, match='binding'):
                persist_frozen(c,v,**artifacts())
            sp.rollback()
        with pytest.raises(ValueError, match='binding'):
            persist_frozen(c,'wrong',**artifacts())
        with pytest.raises(ValueError, match='replay'):
            persist_frozen(c,v,report=dict(report,retrieval={'source':'external_hits'}),**artifacts())
        sp = c.begin_nested()
        c.exec_driver_sql("ALTER TABLE backtest_run ADD CHECK (track <> 'safety')")
        with pytest.raises(IntegrityError):
            persist_frozen(c,v,**artifacts())
        assert c.scalar(text('SELECT count(*) FROM backtest_run')) == 0
        sp.rollback()
        ids = persist_frozen(c,v,report=report,**artifacts())
    with engine.begin() as c:
        assert ids == persist_frozen(c,v,**artifacts())
        rows = c.execute(text('SELECT * FROM backtest_run WHERE index_version=:v'),dict(v=v)).mappings().all()
        assert len(rows) == 2
        for r in rows:
            track = report['tracks'][r['track']]
            assert r['status']=='draft' and r['code_sha256']==report['code_sha256']
            assert r['split']['manifest']==report['split'] and r['split']['sha256']==report['split_sha256']
            assert r['params']['binding']==report['binding'] and r['params']['fingerprints']==fp
            assert r['params']['parameters']==report['parameters'] and r['params']['retrieval']==report['retrieval']
            assert r['predictions']==track['predictions'] and r['metrics']==track['metrics']
        data['rows'][-1]['hits'] = [dict(inspection_id='z',score=.001)]
        ledger['export_sha256'] = checksum(pack(data))
        with pytest.raises(ValueError, match='external hits'):
            persist_frozen(c,v,**artifacts())


def test_ingest_snapshot_and_persisted_search(engine, baseline, tmp_path):
    from pipeline.wave03_persist import main as persist_main
    from test_backtest_retrieve import inputs, pack, checksum

    _, p = baseline
    v = f'pg-ingest-{p}'
    snap, data, ledger = inputs()
    snap.update(
        index_version=v,
        publish_id=str(p),
        model='b' * 64,
        extractor=FP['extractor'],
        dictionary=FP['dictionary'],
        clause_ledger=FP['clauses'],
    )
    # Use matching rows from baseline (building 1/2/4/5) with real published_timeline_snapshot entries
    snap['cases'] = [
        dict(
            track='safety',
            inspection_id='both',
            org='A',
            building='1',
            inspected='2020-01-01',
            active=True,
            identity_confirmed=True,
            boilerplate=False,
            mapped_label='Bsu',
            edition_era='637-2015',
            summary_cells=['H'],
            observations=[dict(cell='H', raw='wall crack', spans=[[0, 10]])],
            suggestion='display suggestion',
            suggestion_cell='H',
            structure='brick',
            year=2000,
            floors=2,
            tags=dict(part=['外墙'], defect=['裂缝'], triples=['外墙:裂缝']),
        ),
    ]
    vec = [1.0] + [0.0] * 1023
    from core.retrieval.contracts import digest as str_digest
    summary_str = 'brick 2000 2 safety 637-2015 外墙 裂缝 外墙:裂缝'
    snap['vectors'] = {
        str_digest(summary_str): vec,
        str_digest('wall crack'): vec,
    }
    snap_bytes = pack(snap)
    snap_sha = checksum(snap_bytes)
    snap_path = tmp_path / 'snapshot.json'
    snap_path.write_bytes(snap_bytes)
    q_path = tmp_path / 'query.json'
    q_path.write_text(json.dumps(dict(
        publish_id=str(p),
        index_version=v,
        channel='A',
        track='safety',
        org='A',
        building='2',
        text='wall',
        as_of='2025-01-01',
        tags=dict(triples=['外墙:裂缝']),
    )))
    vec_path = tmp_path / 'qvec.json'
    vec_path.write_text(json.dumps({str_digest('wall'): vec}))
    url = str(engine.url.render_as_string(hide_password=False))

    assert persist_main([
        'ingest-s4',
        '--index-version', v,
        '--snapshot', str(snap_path),
        '--snapshot-sha256', snap_sha,
        '--pdf-root', str(tmp_path),
        '--database-url', url,
    ]) == 0
    # Idempotent re-ingest succeeds cleanly
    assert persist_main([
        'ingest-s4',
        '--index-version', v,
        '--snapshot', str(snap_path),
        '--snapshot-sha256', snap_sha,
        '--pdf-root', str(tmp_path),
        '--database-url', url,
    ]) == 0

    with engine.connect() as c:
        assert c.scalar(text("SELECT status FROM wave03_index WHERE index_version=:v"), {'v': v}) == 'ready'
        assert c.scalar(text("SELECT count(*) FROM kb_chunk WHERE index_version=:v"), {'v': v}) == 3
        assert c.scalar(text("SELECT count(*) FROM kb_embedding e JOIN kb_chunk k USING(chunk_id) WHERE k.index_version=:v"), {'v': v}) == 2
        from core.retrieval.contracts import Query
        q_obj = Query.model_validate_json(q_path.read_bytes(), strict=True)
        hits = store.search_persisted_chunks(c, v, p, q_obj, query_vector=vec, mode='hybrid')
        assert len(hits) == 1 and hits[0]['building_id'] == 1
        assert set(hits[0]['ranks']) >= {'text', 'tags', 'vector'}
    assert persist_main([
        'query-s4',
        '--index-version', v,
        '--publish-id', str(p),
        '--query', str(q_path),
        '--vectors', str(vec_path),
        '--mode', 'hybrid',
        '--database-url', url,
    ]) == 0

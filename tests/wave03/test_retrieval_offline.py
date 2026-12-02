import json
import os
import sys
from dataclasses import replace
from hashlib import sha256

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from core.retrieval.contracts import Query, digest
from core.retrieval.offline import search
from pipeline.indexing.ablation import evaluate
from pipeline.indexing.offline import build
from pipeline.indexing.postgres import _connection_params, pg_backend


def packed(obj):
    raw = json.dumps(obj).encode()
    return raw, sha256(raw).hexdigest()


def case(**kw):
    return dict(dict(track='safety', inspection_id='e1', org='org', building='other', active=True,
                     identity_confirmed=True, boilerplate=False, mapped_label='Bsu', inspected='2020-01-01',
                     edition_era=None, summary_cells=['F1'], observations=[dict(raw='  裂缝;Bsu',
                     cell='G1', spans=[[2, 4]])], suggestion='displayonly', suggestion_cell='H1'), **kw)


def snapshot(**kw):
    return dict(dict(publish_id='p', index_version='i', state='published', extractor='x', dictionary='d',
                     clause_ledger='v', model='fixture-model', cases=[case()], clauses=[], rules=[]), **kw)


def query(**kw):
    return Query.model_validate(dict(dict(publish_id='p', index_version='i', channel='A', track='safety',
                                org='org', building='self', text='裂缝', as_of='2025-01-01'), **kw))


def test_scope_final_grouping_and_untrimmed_source(tmp_path):
    variants = [dict(org='wrong'), dict(building='self'), dict(inspected='2021-01-01'),
                dict(inspected='2022-01-01'), dict(inspected=None), dict(boilerplate=True),
                dict(identity_confirmed=False), dict(active=False), dict(mapped_label='unknown'),
                dict(track='repair_fund', mapped_label='eligible')]
    cases = [case(), case(inspection_id='e2')]
    cases += [case(**(dict(inspection_id=f'x{i}', building=f'b{i}') | v)) for i, v in enumerate(variants)]
    args = packed(snapshot(cases=cases))
    q = query(before='2021-01-01')
    hits = search(build(*args, tmp_path), q, 'text')
    assert hits == search(build(*args, tmp_path), q, 'text')
    assert [(h['inspection_id'], h['text'], h['cells']) for h in hits] == [('e1', '裂缝', (('G1', 2, 4),))]
    for text in ['displayonly', 'Bsu']:
        assert not search(build(*args, tmp_path), query(text=text), 'text')


def test_bindings_and_dependencies_fail_closed(tmp_path):
    raw, checksum = packed(snapshot())
    with pytest.raises(ValueError):
        build(raw, '0'*64, tmp_path)
    idx = build(raw, checksum, tmp_path)
    for q in [query(index_version='old'), query(publish_id='other')]:
        with pytest.raises(ValueError):
            search(idx, q, 'text')
    with pytest.raises(ValueError, match='query embedding'):
        search(idx, query())
    idx = build(*packed(snapshot(vectors={digest('裂缝'): [1]*1024})), tmp_path)
    with pytest.raises(ValueError, match='candidate embeddings'):
        search(idx, query())
    for attrs in [dict(state='draft'), dict(cases=[case(), case()]), dict(vectors={digest('x'): [0]*1024})]:
        with pytest.raises(ValueError):
            build(*packed(snapshot(**attrs)), tmp_path)


@pytest.fixture
def standard(tmp_path):
    pdf = PdfWriter()
    page = pdf.add_blank_page(width=120, height=120)
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'),
                             NameObject('/BaseFont'): NameObject('/Helvetica')})
    page['/Resources'][NameObject('/Font')] = DictionaryObject({NameObject('/F1'): font})
    stream = DecodedStreamObject()
    stream.set_data(b'BT /F1 12 Tf (3.1 crack wall 3.2 other clause) Tj ET')
    page[NameObject('/Contents')] = pdf._add_object(stream)
    path = tmp_path / 'review.pdf'
    pdf.write(path)
    edition = 'GB 55021-2021'
    clause = dict(edition=edition, standard_no=edition, number='3.1', text_part='正文', text='crack wall',
                  parent='chapter', tables=[], pdf=path.name, pdf_sha256=sha256(path.read_bytes()).hexdigest(),
                  first=1, last=1, pages=['readable'], reviewed_by='r', reviewed_on='2022-01-01', active=True,
                  citable=True)
    rule = dict(edition=edition, current=True, valid_from='2022-01-01', valid_to=None, status='confirmed', track='safety')
    return clause, rule


def test_clause_exact_and_evidence_boundary(tmp_path, standard):
    c, r = standard
    q = query(channel='B', text='unrelated', number='3.1')
    for rule, expected in [(r, True), (r | {'status': 'pending'}, False), (r | {'current': False}, False),
                           (r | {'valid_from': '2026-05-01'}, False), (r | {'track': 'repair_fund'}, False)]:
        idx = build(*packed(snapshot(clauses=[c, c | {'text_part': '条文说明'}], rules=[rule])), tmp_path)
        hits = search(idx, q, 'text')
        assert bool(hits) == expected
        if expected:
            assert hits[0]['exact'] and hits[0]['pdf_sha256'] == c['pdf_sha256'] and hits[0]['first'] == 1
        assert not search(idx, query(channel='B', text='裂缝'), 'text')


@pytest.mark.parametrize('change', [dict(last=2, pages=['readable']*2), dict(pages=['ocr_suspect']),
                                    dict(number='3.2'), dict(pdf='../outside.pdf'), dict(pdf_sha256='0'*64), dict(text='not in PDF')])
def test_invalid_citable_clause_aborts_build(tmp_path, standard, change):
    c, r = standard
    with pytest.raises(ValueError):
        build(*packed(snapshot(clauses=[c | change], rules=[r])), tmp_path)


def test_frozen_ablation_denominator_and_quotas(tmp_path):
    idx = build(*packed(snapshot(vectors={digest(k): [1]*1024 for k in ('裂缝', 'safety')})), tmp_path)
    q = dict(id='q', query=query().model_dump(mode='json'), candidates=[['other'], ['missing']],
             relevant=[['other'], ['missing']], excluded={'template': 'boilerplate'})
    ledger = dict(snapshot_sha256=idx.fingerprint, questions=[q])
    with pytest.raises(ValueError, match='quotas'):
        evaluate(idx, *packed(ledger))
    report = evaluate(idx, *packed(ledger), formal=False)
    assert len(report['rows']) == 7
    assert all(r['recall'] == .5 and ('missing',) in r['missing'] for r in report['rows'])
    q.update(candidates=[['missing']], relevant=[['missing']])
    with pytest.raises(ValueError, match='outside'):
        evaluate(idx, *packed(ledger), formal=False)


@pytest.mark.skipif('WAVE03_PG_URL' not in os.environ, reason='requires explicit WAVE03_PG_URL')
def test_pg16_actual_routes_shared_scope_and_ablation(tmp_path, standard):
    c, r = standard
    unit = [1, 0] + [0]*1022
    orthogonal = [0, 1] + [0]*1022
    vectors = {digest(k): unit for k in ('裂缝', 'crack wall', 'crack', 'crak')}
    vectors[digest('safety')] = orthogonal
    idx = build(*packed(snapshot(cases=[case(), case(org='other-org', inspection_id='e2', building='b2')],
                                 clauses=[c], rules=[r], vectors=vectors)), tmp_path)
    with pg_backend(idx) as backend:
        a = query()
        hits = search(idx, a, backend=backend)
        assert [(h['id'], h['ranks']) for h in hits] == [(('other',), {'text': 1, 'vector': 1})]
        assert hits[0]['score'] == pytest.approx(2/61)
        subset = replace(idx, cases=tuple(s for s in idx.cases if s.key[1] == 'summary'))
        assert not search(subset, a, backend=backend)
        assert not search(replace(idx, cases=()), a, backend=backend)
        assert search(replace(idx, cases=(idx.cases[1],)), a, backend=backend) == hits
        for invalid in [replace(subset, fingerprint='0'*64), replace(subset, vectors=dict(idx.vectors)),
                        replace(subset, cases=(replace(idx.cases[1]),)), replace(subset, cases=idx.cases*2)]:
            with pytest.raises(ValueError, match='frozen index'):
                search(invalid, a, backend=backend)
        assert [h['id'] for h in search(idx, query(org='other-org'), backend=backend)] == [('b2',)]
        assert not search(idx, query(before='2020-01-01'), backend=backend)
        b = query(channel='B', text='crack')
        assert search(idx, b, backend=backend)[0]['ranks'] == {'text': 1, 'trgm': 1, 'vector': 1}
        fuzzy = search(idx, query(channel='B', text='crak'), backend=backend)
        assert fuzzy[0]['ranks'] == {'trgm': 1, 'vector': 1}
        partial = query(channel='B', text='crack absentword')
        assert search(idx, partial, mode='text') and not search(idx, partial, 'text', backend=backend)
        questions = [dict(id=q.channel, query=q.model_dump(mode='json'), candidates=[key], relevant=[key],
                          excluded={}) for q, key in [(a, ['other']), (b, [c['edition'], c['number']])]]
        args = packed(dict(snapshot_sha256=idx.fingerprint, questions=questions))
        pg = evaluate(idx, *args, formal=False, backend=backend)
        ref = evaluate(idx, *args, formal=False)
        assert pg['backend'] != ref['backend'] and len(pg['rows']) == 10
        assert all(r['recall'] == (0 if r['mode'] == 'summary_only' else 1) for r in pg['rows'])
        assert pg['backend_details']['server_version_num'] // 10000 == 16
        assert not backend.conn.execute("SELECT relname FROM pg_class WHERE relname='s4_ranking' AND relpersistence!='t'").fetchall()


@pytest.mark.skipif('WAVE03_PG_URL' not in os.environ, reason='requires explicit WAVE03_PG_URL')
def test_pg16_cli_explicit_choice_and_missing_vector(tmp_path, monkeypatch, capsys):
    from pipeline.indexing.__main__ import main

    raw, checksum = packed(snapshot())
    path = tmp_path / 'snapshot.json'
    path.write_bytes(raw)
    qpath = tmp_path / 'query.json'
    qpath.write_text(query().model_dump_json())
    for name, expected in [('reference', 'offline-bigram-reference-v1'), ('pg16', 'pg16-jiebacfg-trgm-halfvec-exact-v1')]:
        argv = ['indexing', str(path), checksum, str(tmp_path), 'search', str(qpath), '--backend', name]
        monkeypatch.setattr(sys, 'argv', argv + ['--mode', 'text'])
        main()
        result = json.loads(capsys.readouterr().out)
        assert result['backend'] == expected and result['hits'][0]['id'] == ['other']
    monkeypatch.setattr(sys, 'argv', argv)
    with pytest.raises(ValueError, match='query embedding'):
        main()


@pytest.mark.parametrize('endpoint', ['localhost:49001/wave03_disposable', '192.0.2.1:49001/wave03_disposable',
                                      '127.0.0.1/wave03_disposable', '127.0.0.1:49001/production',
                                      '127.0.0.1:49001/wave03_disposable?hostaddr=127.0.0.2',
                                      '127.0.0.1:49001/wave03_disposable?service=other'])
def test_invalid_pg_endpoint_never_connects(monkeypatch, endpoint):
    monkeypatch.setenv('WAVE03_PG_URL', 'postgresql://test:secret@' + endpoint)
    with pytest.raises(ValueError, match='invalid WAVE03_PG_URL'):
        _connection_params()


def test_only_explicit_pg_parameters(monkeypatch):
    monkeypatch.delenv('WAVE03_PG_URL', raising=False)
    with pytest.raises(ValueError, match='required'):
        _connection_params()
    monkeypatch.setenv('WAVE03_PG_URL', 'postgresql://test:p%40ss@[::1]:49001/wave03_disposable')
    assert _connection_params() == dict(host='::1', hostaddr='::1', port=49001, dbname='wave03_disposable',
                                        user='test', password='p@ss')
    for name in ('PGSERVICE', 'PGHOSTADDR', 'PGSERVICEFILE', 'PGOPTIONS'):
        with monkeypatch.context() as env:
            env.setenv(name, 'override')
            with pytest.raises(ValueError, match='libpq'):
                _connection_params()


def test_hierarchical_triple_tags_prevent_cross_pair_false_match(tmp_path):
    c_match = case(
        inspection_id='match',
        building='b1',
        tags=dict(part=['外墙', '屋面'], defect=['脱落', '渗漏'], triples=['外墙:脱落', '屋面:渗漏']),
    )
    c_swapped = case(
        inspection_id='swapped',
        building='b2',
        tags=dict(part=['外墙', '屋面'], defect=['脱落', '渗漏'], triples=['外墙:渗漏', '屋面:脱落']),
    )
    idx = build(*packed(snapshot(model=None, cases=[c_match, c_swapped])), tmp_path)
    q = query(
        text='不存在词',
        tags=dict(part=['外墙', '屋面'], defect=['脱落', '渗漏'], triples=['外墙:脱落', '屋面:渗漏']),
    )
    hits = search(idx, q, mode='text_tags')
    assert [h['inspection_id'] for h in hits] == ['match']

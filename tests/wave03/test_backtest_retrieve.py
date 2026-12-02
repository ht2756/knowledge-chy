import json
import os
import subprocess
import sys
from hashlib import sha256

import httpx
import pytest

from pipeline.backtest.retrieve import backend_digest, run_frozen, upper_bound
from pipeline.model_cache import prepare


def pack(obj):
    return json.dumps(obj).encode()


def checksum(raw):
    return sha256(raw).hexdigest()


def inputs():
    rows, cases, questions = [], [], []

    def add(i, building, year, track='safety', org='o'):
        day = f'{year}-01-01'
        at = day + 'T08:00:00Z'
        shared = dict(inspection_id=i, track=track, org=org, building=building, inspected=day,
                      active=True, identity_confirmed=True, boilerplate=False)
        label = 'Bsu' if track == 'safety' else 'eligible'
        rows.append(dict(**shared, prediction_at=at, features_at=at, label=label,
                         label_available_at=at, era=2, degraded=False, emergency=False))
        cases.append(dict(**shared, mapped_label=label, edition_era='two', summary_cells=['A'],
                          observations=[dict(cell='B', raw='wall', spans=[[0, 4]])], suggestion='',
                          suggestion_cell='C', structure='brick', year=2000, floors=2))
        if year >= 2023:
            questions.append(dict(inspection_id=i, track=track, text='wall', features_at=at,
                                  structure='brick', year=2000, floors=2))

    for i in range(60):
        add(f'a{i}', 'test' if i % 2 else 'cal', 2020)
    add('a-other', 'x', 2020, org='elsewhere')
    add('a-track', 'y', 2020, track='repair_fund')
    add('z', 'train', 2022)
    add('cal', 'cal', 2023)
    add('test', 'test', 2024)
    snap = dict(publish_id='p', index_version='v', state='published', extractor='x', dictionary='d',
                clause_ledger='l', model=None, cases=cases, clauses=[], rules=[])
    data = dict(channel='A', state='published', publish_id='p', org='o', corpus_sha256='0'*64,
                index_sha256=checksum(pack(snap)), model_sha256=None, upper_bound=1.06/61,
                calibration_start='2023-01-01', rows=rows)
    ledger = dict(publish_id='p', index_version='v', export_sha256=checksum(pack(data)),
                  index_sha256=data['index_sha256'], mode='text', questions=questions)
    return snap, data, ledger


def test_cli_ranks_only_eligible_training_views(tmp_path):
    snap, data, ledger = inputs()
    for name, obj in [('snapshot', snap), ('input', data), ('features', ledger)]:
        (tmp_path/name).write_bytes(pack(obj))
    cmd = [sys.executable, '-m', 'pipeline.backtest', '--input', str(tmp_path/'input'),
           '--snapshot', str(tmp_path/'snapshot'), '--features', str(tmp_path/'features'),
           '--features-sha256', checksum(pack(ledger)), '--pdf-root', str(tmp_path)]
    report = json.loads(subprocess.check_output(cmd))
    assert report['retrieval']['source'] == 'frozen_s4' and not report['retrieval']['gate_evidence']
    p, = report['tracks']['safety']['predictions']
    h, = p['neighbors']
    assert h['inspection_id'] == 'z' and h['similarity'] == 1
    assert report['tracks']['safety']['metrics']['verdict'] == 'diagnostic_only'


@pytest.mark.parametrize('backend,mode', [('reference', 'hybrid'), ('pg16', 'hybrid'), ('pg16', 'text')])
def test_gate_backend_matrix(tmp_path, backend, mode):
    if backend == 'pg16' and not os.getenv('WAVE03_PG_URL'):
        pytest.skip('requires explicit WAVE03_PG_URL')
    snap, data, ledger = inputs()
    data['model_sha256'] = 'a'*64
    raw = pack(dict(purpose='vectors', texts=['wall', 'brick 2000 2 safety two']))
    cache_dir = tmp_path/'cache'
    prepare('vectors', raw, input_sha256=checksum(raw), model_sha256=data['model_sha256'],
            url='https://127.0.0.1/embed', output=cache_dir, execute=True,
            transport=httpx.MockTransport(lambda _: httpx.Response(
                200, headers={'X-Model-SHA256': data['model_sha256']}, json=[[1] + [0]*1023])))
    snap.update(json.loads((cache_dir/'vectors.json').read_bytes()))
    data['upper_bound'] = upper_bound(mode)
    data['index_sha256'] = checksum(pack(snap))
    ledger.update(mode=mode, backend=backend, backend_sha256=backend_digest(backend),
                  index_sha256=data['index_sha256'], export_sha256=checksum(pack(data)))
    report = run_frozen(pack(data), pack(snap), pack(ledger), checksum(pack(ledger)), tmp_path,
                        backend=backend)
    eligible = backend == 'pg16' and mode == 'hybrid'
    assert report['retrieval']['gate_evidence'] is eligible
    assert report['parameters']['backend_sha256'] == ledger['backend_sha256']
    if backend == 'pg16':
        assert report['parameters']['backend_details']['server_version_num'] // 10000 == 16
    safety = report['tracks']['safety']
    assert safety['metrics']['verdict'] == ('unverified' if eligible else 'diagnostic_only')
    h, = safety['predictions'][0]['neighbors']
    assert h['inspection_id'] == 'z'


@pytest.mark.parametrize('choice,pin', [('reference', None), ('pg16', None), ('pg16', '0'*64)])
def test_pg_requires_explicit_choice_and_exact_pin(tmp_path, choice, pin):
    snap, data, ledger = inputs()
    ledger.update(backend='pg16', backend_sha256=pin)
    with pytest.raises(ValueError, match='backend'):
        run_frozen(pack(data), pack(snap), pack(ledger), checksum(pack(ledger)), tmp_path, backend=choice)


@pytest.mark.parametrize('problem', ['ledger_digest', 'export_digest', 'snapshot_digest', 'publish',
                                     'version', 'upper_bound', 'model', 'late', 'missing_question',
                                     'duplicate_question', 'external_hits', 'source_date', 'missing_train'])
def test_replay_rejects_inconsistent_inputs(tmp_path, problem):
    snap, data, ledger = inputs()
    if problem == 'publish':
        data['publish_id'] = 'other'
    elif problem == 'version':
        ledger['index_version'] = 'other'
    elif problem == 'upper_bound':
        data['upper_bound'] = 1/61
    elif problem == 'model':
        data['model_sha256'] = '1'*64
    elif problem == 'late':
        ledger['questions'][-1]['features_at'] = '2024-01-02T08:00:00Z'
    elif problem == 'missing_question':
        ledger['questions'].pop()
    elif problem == 'duplicate_question':
        ledger['questions'] += ledger['questions'][:1]
    elif problem == 'external_hits':
        data['rows'][-1]['hits'] = [dict(inspection_id='z', score=.001)]
    elif problem == 'source_date':
        snap['cases'][-3]['inspected'] = '2024-01-01'
    elif problem == 'missing_train':
        del snap['cases'][-3]
    ledger['index_sha256'] = data['index_sha256'] = checksum(pack(snap))
    ledger['export_sha256'] = checksum(pack(data))
    with pytest.raises(ValueError):
        run_frozen(pack(data) + b' '*(problem == 'export_digest'),
                   pack(snap) + b' '*(problem == 'snapshot_digest'),
                   pack(ledger) + b' '*(problem == 'ledger_digest'), checksum(pack(ledger)), tmp_path)


@pytest.mark.parametrize('mode,routes,soft', [('text', 1, True), ('text_tags', 2, True),
                                             ('hybrid', 3, True), ('no_soft', 3, False)])
def test_theoretical_bound(mode, routes, soft):
    assert upper_bound(mode) == pytest.approx(routes/61 * (1.06 if soft else 1))

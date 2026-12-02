import json
import subprocess
import sys

import pytest
from pydantic import ValidationError

from core.inference import FACTS
from pipeline.backtest import run
from pipeline.backtest.metrics import metrics
from pipeline.backtest.split import Export


def row(i, year, **changes):
    day = f'{year}-01-01'
    stamp = day + 'T12:00:00Z'
    return dict(dict(inspection_id=str(i), building=str(i), org='one', track='repair_fund',
                     inspected=day, prediction_at=stamp, features_at=stamp, label='eligible',
                     label_available_at=stamp, era=2, active=True, identity_confirmed=True,
                     boilerplate=False, degraded=False, emergency=False,
                     facts={k: dict(value=False, available_at=stamp, source='cell') for k in FACTS}),
                **changes)


def dataset():
    train = [row(i, 2022) for i in range(5)]
    bad = [row('held', 2022, building='test'), row('other', 2022, org='two'),
           row('axis', 2022, track='safety', label='Asu'), row('future', 2025),
           row('same_day', 2024), row('old_cal', 2022, building='cal'),
           row('bad', 2022, label=None), row('undated', 2022, inspected=None),
           row('late', 2022, features_at='2024-01-01T00:00:00Z')]
    hits = [dict(inspection_id=r['inspection_id'], score=1) for r in train + bad]
    return dict(channel='A', state='published', publish_id='p', org='one', upper_bound=1,
                model_sha256=None, corpus_sha256='0'*64, index_sha256='1'*64,
                calibration_start='2023-01-01', rows=train + bad + [row('cal', 2023, hits=hits),
                                                                   row('test', 2024, hits=hits)])


def test_isolation_and_calibration():
    data = dataset()
    report = run(Export.model_validate(data))
    rf = report['tracks']['repair_fund']
    assert report['excluded'] == dict(held_out_building=2, out_of_scope=1, untrusted_label=1,
                                      missing_date=1, unknown_or_late_features=1)
    assert rf['calibration']['threshold'] == .6
    test = next(p for p in rf['predictions'] if p['inspection_id'] == 'test')
    assert [h['inspection_id'] for h in test['neighbors']] == list('01234')
    assert rf['metrics']['verdict'] == 'diagnostic_only'
    data['rows'][-1]['label'] = 'ineligible'
    changed = run(Export.model_validate(data))
    assert changed['tracks']['repair_fund']['calibration'] == rf['calibration']
    assert changed['split_sha256'] == report['split_sha256']
    assert changed['input_sha256'] != report['input_sha256']


def test_missing_and_post_hoc_facts_remain_in_denominator():
    data = dataset()
    facts = data['rows'][-1]['facts']
    facts[FACTS[0]]['available_at'] = '2024-01-01T12:01:00Z'
    facts[FACTS[1]]['source'] = None
    del facts[FACTS[2]]
    data['rows'][-2]['label'] = 'ineligible'
    report = run(Export.model_validate(data))['tracks']['repair_fund']
    assert report['calibration']['threshold'] is None
    assert report['metrics']['N'] == 3 and report['metrics']['T'] == 0
    assert report['fact_inventory']['all_known'] == 2
    assert all(report['fact_inventory'][k]['unknown'] == 1 for k in FACTS)
    assert report['metrics']['reasons'] == dict({'zero_weight': 2}, **{'unknown:'+k: 1 for k in FACTS})


def pred(truth, label=None, state='tendency'):
    return dict(truth=truth, label=label, state=state, reasons=[])


def test_metrics_abstentions_and_selective_zeror():
    rows = [pred('eligible', 'eligible'), pred('ineligible', 'ineligible')]
    rows += [pred('ineligible', state=s) for s in ('blocked', 'insufficient', 'divergent')]
    m = metrics('repair_fund', ['ineligible', 'eligible'], rows, calibrated=True)
    assert (m['N'], m['T'], m['C'], m['coverage']) == (5, 2, 2, .4)
    assert m['matrix']['ineligible']['abstain'] == 3
    assert m['macro_f1'] == .7
    assert m['zeror']['label'] == 'eligible' and m['zeror']['accuracy'] == .2
    assert m['zeror']['selective_error_rate'] == .5 and m['zeror']['relative_error_reduction'] == 1


def test_gate_boundaries_and_no_baseline_errors():
    rows = [pred('eligible', 'eligible')]*180 + [pred('ineligible', 'ineligible')]*20
    def score(rows, calibrated=True):
        return metrics('repair_fund', ['eligible'], rows, calibrated=calibrated)
    assert score(rows)['verdict'] == 'passed'
    assert score(rows[:-1])['verdict'] == 'unverified'
    assert score(rows, False)['verdict'] == 'failed'
    m = score(rows[:180] + [pred('ineligible', state='blocked')]*20)
    assert m['zeror']['relative_error_reduction'] is None and m['verdict'] == 'failed'
    assert metrics('repair_fund', ['eligible'], rows, calibrated=True,
                   facts_verifiable=False)['verdict'] == 'unverified'


def test_safety_adjacent_and_missing_class():
    m = metrics('safety', ['Asu'], [pred('Asu', 'Bsu'), pred('Bsu', 'Dsu'),
                                   pred('Dsu', state='blocked')], calibrated=True)
    assert m['n_min'] == 0 and m['adjacent_selective'] == .5 and m['adjacent_all'] == 1/3


def test_cli_replay_and_rejected_exports(tmp_path):
    cmd = [sys.executable, '-m', 'pipeline.backtest']
    schema = json.loads(subprocess.check_output(cmd + ['--schema']))
    assert schema['properties']['channel']['const'] == 'A'
    path = tmp_path / 'snapshot.json'
    data = dataset()
    path.write_text(json.dumps(data))
    cmd += ['--input', str(path)]
    result = subprocess.check_output(cmd)
    assert json.loads(result)['state'] == 'draft' and subprocess.check_output(cmd) == result
    data['channel'] = 'B'
    path.write_text(json.dumps(data))
    assert subprocess.run(cmd, capture_output=True).returncode == 2
    data['channel'] = 'A'
    data['rows'] += data['rows'][:1]
    with pytest.raises(ValidationError, match='duplicate'):
        Export.model_validate(data)

from dataclasses import replace

import pytest

from core.inference import FACTS, Neighbor, vote


def neighbors():
    return [Neighbor(str(i), str(i), 'Asu' if i < 3 else 'Bsu', .07, 0, False)
            for i in range(5)]


def test_exact_boundaries_and_repeated_building():
    rows = neighbors()
    rows += [replace(rows[0], inspection_id='extra', label='Dsu', score=.06)]
    p = vote('safety', reversed(rows), upper_bound=.1)
    assert (p['n_eff'], p['state'], p['label']) == (5, 'tendency', 'Asu')
    assert p['distribution']['Asu'] == .6
    assert p['neighbors'][0]['similarity'] == .7
    assert vote('safety', rows, upper_bound=.1, threshold=.60001)['state'] == 'divergent'


def test_era_quality_top_k_and_zero_weight():
    n = neighbors()[0]
    rows = [replace(n, inspection_id=f'{i:02}', building=str(i), era_gap=i, degraded=True)
            for i in range(32)]
    rows[3] = replace(rows[3], era_gap=None)
    p = vote('safety', rows, upper_bound=.07)
    assert len(p['neighbors']) == 30 and p['unknown_era'] == 1
    assert [r['weight'] for r in p['neighbors'][:4]] == [.5, .3, .15, 0]
    p = vote('safety', [replace(n, score=0)], upper_bound=1)
    assert (p['state'], p['label'], p['reasons']) == ('insufficient', None, ['zero_weight'])
    assert vote('safety', neighbors()[:4], upper_bound=1)['reasons'] == ['low_n_eff']


@pytest.mark.parametrize('key', FACTS)
@pytest.mark.parametrize('value,reason', [(None, 'unknown:'), (True, 'hit:')])
def test_exclusions_precede_retrieval(key, value, reason):
    facts = dict.fromkeys(FACTS, False)
    facts[key] = value
    result = vote('repair_fund', None, upper_bound=1, facts=facts)
    assert (result['state'], result['reasons'], result['label']) == ('blocked', [reason+key], None)
    assert vote('repair_fund', None, upper_bound=1, facts=facts,
                emergency=True)['reasons'] == ['current_emergency']

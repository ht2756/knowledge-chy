import pytest

from pipeline.enrich.__main__ import digest, encode, main, rows, run
from pipeline.enrich.evaluation import QUOTA, TRACKS, score


def test_resume_is_byte_identical_and_bound_to_input(tmp_path):
    source, out = tmp_path/'in', tmp_path/'out'
    inputs = [dict(id=str(i), publish_id='p', track='safety', text=text,
                   cell_start=10, source_cell=f'C{i}')
              for i, text in enumerate(['外墙裂纹', '详见报告', '   '])]
    source.write_bytes(b''.join(map(encode, inputs)))
    first = run(source, out)
    assert [first[k] for k in ('success', 'skipped', 'failed')] == [1, 1, 1]
    output = (out/'predictions.jsonl').read_bytes()
    assert rows(output)[0]['findings'][0]['start'] == 12
    assert rows(output)[0]['text_sha256'] == digest('外墙裂纹'.encode())
    (out/'rows'/(digest(b'1')+'.json')).unlink()
    assert run(source, out) == first and (out/'predictions.jsonl').read_bytes() == output
    source.write_bytes(source.read_bytes()+b'\n')
    with pytest.raises(ValueError, match='different run'):
        run(source, out)


def fixture():
    gold = []
    for track in TRACKS:
        for scenario, size in QUOTA.items():
            for i in range(size):
                key = f'{track}-{scenario}-{i}'
                polarity = 'unknown' if scenario == 'mixed' else scenario
                facts = [] if scenario == 'template' else [dict(start=2, end=4, part='外墙',
                    defect='裂缝', severity=None, polarity=polarity)]
                gold.append(dict(id=key, track=track, scenario=scenario, source_cell=key,
                                 publish_id='test', text_sha256=digest(key.encode()), findings=facts))
    return gold


def test_g4_one_to_one_and_missing():
    gold = fixture()
    assert score(gold, gold)['status'] == 'pass'
    pred = [dict(r) for r in gold]
    pred[0]['findings'] = pred[0]['findings'] * 2
    pred[80]['findings'] = [dict(pred[80]['findings'][0], polarity='positive')]
    result = score(gold, pred)
    assert [result['overall'][k] for k in ('tp', 'fp', 'fn', 'negation_fp')] == [259, 2, 1, 1]
    assert result['by_track']['repair_fund']['precision'] == 1
    assert score(gold, pred[:-1])['status'] == 'unverified'
    assert score(gold, [dict(r, findings=[]) for r in pred])['overall']['precision'] is None
    assert score(gold, [dict(r, findings=r['findings']*2) for r in gold])['status'] == 'fail'


def test_g4_rejects_mismatched_sources_and_digest(tmp_path):
    gold = fixture()[:1]
    with pytest.raises(ValueError, match='source mismatch'):
        score(gold, [dict(gold[0], cell_start=1)])
    with pytest.raises(ValueError, match='duplicate gold text'):
        score(gold+[dict(gold[0], id='alias')], [])
    path = tmp_path/'gold'
    path.write_bytes(encode(gold[0]))
    assert main(['g4', str(path), str(path), '--gold-sha256', 'wrong']) == 2
    assert main(['g4', str(path), str(path), '--gold-sha256', digest(path.read_bytes())]) == 1

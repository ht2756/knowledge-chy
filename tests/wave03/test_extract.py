import json

import pytest

from core.extract import extract, model


def test_cell_offsets_polarity_and_measurements():
    cell = '附注：过去外墙未掉块，但现在外墙正在掉块；楼板轻微裂纹，宽约0.12厘米，长240毫米。'
    old, new, crack = extract(cell[3:], cell_start=3)['findings']
    assert [cell[f['start']:f['end']] for f in (old, new, crack)] == ['掉块', '掉块', '裂纹']
    assert (old['polarity'], old['temporal'], old['width_mm']) == ('negative', 'historical', None)
    assert (new['polarity'], new['temporal']) == ('positive', 'current')
    assert (crack['part'], crack['defect'], crack['severity']) == ('楼板', '裂缝', '轻微')
    assert (crack['width_mm'], crack['length_m']) == ('1.2', '0.24')


def test_scopes_and_templates():
    result = extract('详见附件；未见外墙开裂及楼板渗漏；基础是否沉降')
    assert not result['is_template']
    assert [f['polarity'] for f in result['findings']] == ['negative', 'negative', 'unknown']
    assert extract('详见报告。 同上； ')['is_template']
    assert extract(' ； ')['issues'][0]['reason'] == 'empty_text'


def response(content, finish='stop'):
    return {'choices': [{'message': {'content': content, 'reasoning_content': 'ignored'},
                         'finish_reason': finish}]}


@pytest.mark.parametrize(('reply', 'reason'), [(response('{'), 'invalid_response'),
                         (response('{}', 'length'), 'truncated'),
                         (response('{"findings":[]}'), 'ungrounded')])
def test_bad_replay_keeps_only_rules(reply, reason):
    result = extract('疑似开裂', lambda _: reply)
    assert result['quality'] == 'degraded' and result['issues'][0]['reason'] == reason
    assert result['findings'][0]['polarity'] == 'unknown'


def test_replay_only_receives_allowlisted_sentence():
    def replay(req):
        assert req == model.request('裂纹位于外墙')
        assert req['temperature'] == 0 and req['max_tokens'] >= 2500
        finding = dict(start=0, end=2, part='外墙', defect='裂缝', severity=None,
                       polarity='positive', temporal='unspecified', width_mm=None, length_m=None)
        return response(json.dumps({'findings': [finding]}))

    result = extract('示例机构记录开裂；裂纹位于外墙', replay)
    assert [r['part'] for r in result['findings']] == [None, '外墙']
    assert [i['reason'] for i in result['issues']] == ['unsafe_sentence']


def test_replay_can_disambiguate_sentence_part_and_unknown_polarity():
    sentence = '裂纹在屋面；外墙是否渗水待查'

    def replay(req):
        if req['content'] == '裂纹在屋面':
            findings = [dict(start=0, end=2, part='屋面', defect='裂缝', severity=None,
                             polarity='positive', temporal='unspecified', width_mm=None, length_m=None)]
        else:
            assert req['content'] == '外墙是否渗水待查'
            findings = [dict(start=4, end=6, part='外墙', defect='渗漏', severity=None,
                             polarity='negative', temporal='unspecified', width_mm=None, length_m=None)]
        return response(json.dumps({'findings': findings}))

    result = extract(sentence, replay)
    assert result['quality'] == 'high'
    assert [(f['part'], f['polarity']) for f in result['findings']] == [('屋面', 'positive'), ('外墙', 'negative')]

    bad_part = response(json.dumps({'findings': [
        dict(start=4, end=6, part='阳台', defect='渗漏', severity=None,
             polarity='negative', temporal='unspecified', width_mm=None, length_m=None),
    ]}))
    with pytest.raises(ValueError, match='ungrounded'):
        model.validate('外墙是否渗水待查', bad_part)

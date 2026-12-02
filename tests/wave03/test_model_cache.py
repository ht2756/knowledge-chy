"""Admin preparation contracts; all requests use a synthetic MockTransport."""

import hashlib
import json

import httpx
import pytest

from core.extract import model
from core.retrieval.contracts import digest
from pipeline.enrich.__main__ import run
from pipeline.indexing.offline import build
from pipeline.model_cache import prepare


PIN = 'a' * 64
HEADERS = {'X-Model-SHA256': PIN}
URL = 'https://10.0.1.2'
SENTENCE = '裂纹位于外墙'


def job(tmp, kind, texts, handler, **overrides):
    raw = json.dumps(dict(purpose=kind, texts=texts), ensure_ascii=False).encode()
    path = '/embed' if kind == 'vectors' else '/v1/chat/completions'
    options = dict(url=URL + path, model_sha256=PIN, input_sha256=hashlib.sha256(raw).hexdigest(),
                   transport=httpx.MockTransport(handler), execute=True, output=tmp/'out')
    return prepare(kind, raw, **(options | overrides))


def chat():
    finding = dict(start=0, end=2, part='外墙', defect='裂缝', severity=None, polarity='positive',
                   temporal='unspecified', width_mm=None, length_m=None)
    return dict(model=model.MODEL, choices=[dict(finish_reason='stop', message=dict(
        content=json.dumps({'findings': [finding]}), reasoning_content='discard'))])


def test_replay_consumed_by_enrich(tmp_path):
    calls = []

    def handler(request):
        calls.append(request)
        assert str(request.url) == URL + '/v1/chat/completions'
        assert json.loads(request.content) == dict(model=model.MODEL, temperature=0, max_tokens=2500,
            messages=[dict(role='system', content=model.PROMPT), dict(role='user', content=SENTENCE)])
        return httpx.Response(200, json=chat(), headers=HEADERS)

    manifest = job(tmp_path, 'replay', [SENTENCE]*2, handler)
    cache = tmp_path/'out'/'replay.json'
    assert len(calls) == manifest['entries'] == 1
    assert manifest['output_sha256'] == hashlib.sha256(cache.read_bytes()).hexdigest()
    assert 'discard' not in cache.read_text()
    source = tmp_path/'rows.jsonl'
    source.write_text(json.dumps(dict(id='1', publish_id='P1', source_cell='AD9', track='safety', text=SENTENCE)))
    run(source, tmp_path/'results', cache)
    row = json.loads((tmp_path/'results'/'predictions.jsonl').read_bytes())
    assert row['quality'] == 'high' and row['findings'][0]['part'] == '外墙'


def test_vectors_consumed_by_indexing(tmp_path):
    text = '  外墙  裂缝'

    def handler(req):
        assert str(req.url) == URL + '/embed'
        assert json.loads(req.content) == {'inputs': [text], 'truncate': False}
        return httpx.Response(200, json=[[1]*1024], headers=HEADERS)

    job(tmp_path, 'vectors', [text], handler)
    fragment = json.loads((tmp_path/'out'/'vectors.json').read_bytes())
    snapshot = dict(publish_id='P1', index_version='V1', state='published', extractor='e', dictionary='d',
                    clause_ledger='l', cases=[], clauses=[], rules=[], **fragment)
    raw = json.dumps(snapshot).encode()
    index = build(raw, hashlib.sha256(raw).hexdigest(), tmp_path)
    assert index.model == PIN and index.vectors[digest(text)] == (1/32,)*1024


@pytest.mark.parametrize('options', [dict(execute=False), dict(input_sha256='0'*64), dict(model_sha256='latest'),
    *[dict(url=url) for url in ('http://10.0.0.1/embed', 'https://8.8.8.8/embed', 'https://domain.invalid/embed',
                                URL+'/embed?x=1', URL+'/elsewhere', 'https://admin@10.0.0.1/embed')]])
def test_refuse_before_request(tmp_path, options):
    with pytest.raises(ValueError):
        job(tmp_path, 'vectors', ['外墙'], lambda _: pytest.fail('unexpected request'), **options)
    assert not (tmp_path/'out').exists()


def test_prevalidate_every_sentence_before_first_request(tmp_path):
    with pytest.raises(ValueError):
        job(tmp_path, 'replay', [SENTENCE, '未经审核的机构信息'], lambda _: pytest.fail('unexpected request'))


@pytest.mark.parametrize('headers', [{}, {'X-Model-SHA256': 'b'*64}])
def test_unverified_or_changed_model_never_publishes_partial_cache(tmp_path, headers):
    responses = iter([HEADERS, headers])
    with pytest.raises(ValueError, match='unverified'):
        job(tmp_path, 'vectors', ['外墙', '内墙'], lambda _: httpx.Response(200, json=[[1]*1024], headers=next(responses)))
    assert not (tmp_path/'out').exists()


@pytest.mark.parametrize('body', [[[1]*1023], [[0]*1024], [[True]*1024], [[1]*1024]*2, [['nan']*1024]])
def test_bad_vector(tmp_path, body):
    with pytest.raises(ValueError):
        job(tmp_path, 'vectors', ['外墙'], lambda _: httpx.Response(200, json=body, headers=HEADERS))
    assert not (tmp_path/'out').exists()


@pytest.mark.parametrize('failure', ['alias', 'truncated', 'ungrounded'])
def test_bad_chat(tmp_path, failure):
    body = chat()
    if failure == 'alias':
        body['model'] = 'other'
    elif failure == 'truncated':
        body['choices'][0]['finish_reason'] = 'length'
    else:
        body['choices'][0]['message']['content'] = '{"findings":[]}'
    with pytest.raises(ValueError):
        job(tmp_path, 'replay', [SENTENCE], lambda _: httpx.Response(200, json=body, headers=HEADERS))
    assert not (tmp_path/'out').exists()


def test_no_redirect_or_retry(tmp_path):
    def handler(req):
        assert str(req.url) == URL + '/embed'
        return httpx.Response(307, headers={'location': 'https://other.invalid/embed'})

    with pytest.raises(httpx.HTTPStatusError):
        job(tmp_path, 'vectors', ['外墙'], handler)
    assert not (tmp_path/'out').exists()

"""Prepare optional S4 caches; never invoked by extraction, indexing, or the app.

CLI: python -m pipeline.model_cache {replay,vectors} REVIEW.json NEW_DIR
  --input-sha256 HEX --url FULL_HTTPS_ENDPOINT --model-sha256 HEX --execute

REVIEW.json is exactly {"purpose":"replay" or "vectors", "texts":[...]}. The
digest must come independently from the administrator's approved, anonymized
export ledger. It binds exact file bytes; it does not anonymize or prove review.
Replay texts are individual ambiguous extraction sentences; vector texts are
the exact approved query/ranking strings, without trimming or normalization.

The explicit endpoint must be an administrator-controlled HTTPS gateway on a
literal RFC1918 or loopback IPv4 address, with a trusted TLS certificate. It
must attest the actual loaded artifact for EACH result in X-Model-SHA256, not
echo a request field or hash a model alias. A stock endpoint without this
attestation is unsupported. The trusted gateway and independent artifact pin
are operational prerequisites, not remote hardware attestation. No discovery,
environment proxies, .env, shared DB, retries, redirects, or fallback model.

Pass replay.json directly to enrich --replay. Merge the two fields of vectors.json
into a NEW offline indexing snapshot before freezing its SHA. Its model field
is the bare 64-character lowercase hex digest used by S5 model_sha256. Never combine
different pins. manifest.json binds inputs, endpoint, artifact and output bytes.
No output is published on a failed request. Cache preparation is not a gate pass.
"""

import argparse
import hashlib
import ipaddress
import json
import math
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from core.extract import model, rules
from core.retrieval.contracts import digest


def _endpoint(kind, url):
    path = {'replay': '/v1/chat/completions', 'vectors': '/embed'}[kind]
    parts = urlsplit(url)
    host = ipaddress.IPv4Address(parts.hostname or '')
    nets = ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '127.0.0.0/8')
    authority = str(host) + (f':{parts.port}' if parts.port else '')
    if url != f'https://{authority}{path}' or not any(host in ipaddress.ip_network(n) for n in nets):
        raise ValueError('expected exact controlled internal HTTPS endpoint')


def _vector(response):
    if not isinstance(response, list) or len(response) != 1:
        raise ValueError('expected exactly one embedding')
    values = response[0]
    if (not isinstance(values, list) or len(values) != 1024 or
            not all(type(x) in (int, float) and math.isfinite(x) for x in values)):
        raise ValueError('invalid embedding')
    norm = math.hypot(*values)
    if not norm or not math.isfinite(norm):
        raise ValueError('invalid embedding norm')
    return values


def prepare(kind, raw, *, input_sha256, url, model_sha256, output, execute=False, transport=None):
    """Explicit admin action. transport is injected by offline tests only."""
    if execute is not True or kind not in ('replay', 'vectors'):
        raise ValueError('explicit cache preparation required')
    _endpoint(kind, url)
    if hashlib.sha256(raw).hexdigest() != input_sha256 or not re.fullmatch('[0-9a-f]{64}', model_sha256):
        raise ValueError('invalid input or model fingerprint')
    review = json.loads(raw)
    if (not isinstance(review, dict) or set(review) != {'purpose', 'texts'} or review['purpose'] != kind
            or not isinstance(review['texts'], list) or not review['texts']
            or not all(isinstance(s, str) and s.strip() for s in review['texts'])):
        raise ValueError('invalid approved text export')
    texts = dict.fromkeys(review['texts'])
    requests = {}
    for sentence in texts:
        if kind == 'replay':
            req = model.request(sentence)
            findings = rules.findings(sentence)
            if rules.template(sentence) or (findings and all(f.part and f.polarity != 'unknown' for f in findings)):
                raise ValueError('not an ambiguous extraction sentence')
            requests[req['key']] = (sentence, dict(model=req['model'], temperature=req['temperature'],
                max_tokens=req['max_tokens'], messages=[{'role': 'system', 'content': req['prompt']},
                                                       {'role': 'user', 'content': sentence}]))
        else:
            requests[digest(sentence)] = (sentence, {'inputs': [sentence], 'truncate': False})

    output = Path(output)
    if output.exists() or output.is_symlink():
        raise ValueError('output directory must be new')
    cache = {}
    with httpx.Client(transport=transport, trust_env=False, follow_redirects=False, timeout=30) as client:
        for key, (sentence, payload) in requests.items():
            response = client.post(url, json=payload)
            response.raise_for_status()
            if response.headers.get('X-Model-SHA256') != model_sha256:
                raise ValueError('unverified serving model')
            body = response.json()
            if kind == 'vectors':
                cache[key] = _vector(body)
            else:
                if not isinstance(body, dict) or body.get('model') != model.MODEL:
                    raise ValueError('unexpected chat model')
                model.validate(sentence, body)
                content = body['choices'][0]['message']['content']
                cache[key] = {'choices': [{'finish_reason': 'stop', 'message': {'content': content}}]}

    result = cache if kind == 'replay' else {'model': model_sha256, 'vectors': cache}
    encoded = json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    manifest = dict(purpose=kind, url=url, input_sha256=input_sha256, model_sha256=model_sha256,
                    entries=len(cache), output_sha256=hashlib.sha256(encoded).hexdigest())
    if kind == 'replay':
        manifest.update(model=model.MODEL, prompt_sha256=digest(model.PROMPT), extractor_version=rules.VERSION)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / 'cache'
        stage.mkdir(mode=0o700)
        (stage / f'{kind}.json').write_bytes(encoded)
        (stage / 'manifest.json').write_text(json.dumps(manifest, sort_keys=True), encoding='utf-8')
        stage.rename(output)
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('kind', choices=['replay', 'vectors'])
    parser.add_argument('review', type=Path)
    parser.add_argument('output', type=Path)
    for option in ('input-sha256', 'model-sha256', 'url'):
        parser.add_argument('--' + option, required=True)
    parser.add_argument('--execute', action='store_true', required=True)
    args = parser.parse_args(argv)
    try:
        prepare(args.kind, args.review.read_bytes(), input_sha256=args.input_sha256, url=args.url,
                model_sha256=args.model_sha256, output=args.output, execute=args.execute)
    except (ValueError, TypeError, OverflowError, OSError, httpx.HTTPError) as exc:
        parser.exit(2, f'cache not prepared ({type(exc).__name__})\n')


if __name__ == '__main__':
    main()

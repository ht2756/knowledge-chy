"""Offline replay contract. Only fully allowlisted sentences can leave the rules layer."""

import hashlib
import json
import re
from dataclasses import asdict, replace

from . import rules

MODEL = 'deepseek-flash'
PROMPT = 's4-content-v1: return JSON {findings:[...]}; offsets are defect mention spans, Unicode [start,end).'
REASONS = {'unsafe_sentence', 'no_replay', 'invalid_response', 'truncated', 'ungrounded'}
# Do not redact by guessing where a name or address ends. Unsupported text stays local.
SAFE = re.compile('(?:' + '|'.join([rules.PART.pattern, rules.DEFECT.pattern, rules.NEG.pattern,
                  rules.UNKNOWN.pattern, rules.TIME.pattern, *rules.SEVERITIES, rules.MEASURE.pattern,
                  '位于|位在|部位|位置|表层|面层|在|处|存在|出现|发现|可见|现场|情况|有|及|与|和|、|，|。|\u3000| ']) + ')+')


def request(sentence):
    if not SAFE.fullmatch(sentence):
        raise ValueError('unsafe_sentence')
    digest = hashlib.sha256(json.dumps([sentence, MODEL, PROMPT, rules.VERSION], ensure_ascii=False).encode()).hexdigest()
    return {'key': digest, 'model': MODEL, 'prompt': PROMPT, 'content': sentence,
            'temperature': 0, 'max_tokens': 2500}


def validate(sentence, response):
    try:
        choice, = response['choices']
        if choice['finish_reason'] != 'stop':
            raise ValueError('truncated')
        content = choice['message']['content']
        if not isinstance(content, str):
            raise TypeError
        payload = json.loads(content)
        if not isinstance(payload, dict) or set(payload) != {'findings'} or not isinstance(payload['findings'], list):
            raise TypeError
    except (KeyError, TypeError, json.JSONDecodeError, ValueError) as exc:
        if str(exc) == 'truncated':
            raise
        raise ValueError('invalid_response') from None

    # Allow genuine disambiguation of missing parts (only to parts named in sentence)
    # and unknown polarity, while forbidding invented spans, defects, numbers, or flips.
    candidates = rules.findings(sentence)
    raw_items = payload['findings']
    if not candidates or len(raw_items) != len(candidates):
        raise ValueError('ungrounded')

    by_span = {(c.start, c.end): c for c in candidates}
    if len(by_span) != len(candidates):
        raise ValueError('ungrounded')
    sentence_parts = set(rules.PART.findall(sentence))
    expected_keys = {'start', 'end', 'part', 'defect', 'severity', 'polarity', 'temporal', 'width_mm', 'length_m'}
    validated = []
    seen_spans = set()
    for item in raw_items:
        if not isinstance(item, dict) or set(item) != expected_keys:
            raise ValueError('ungrounded')
        span = (item['start'], item['end'])
        base = by_span.get(span)
        if base is None or span in seen_spans:
            raise ValueError('ungrounded')
        seen_spans.add(span)

        # Immutable fields: defect, severity, temporal, width_mm, length_m
        for field in ('defect', 'severity', 'temporal', 'width_mm', 'length_m'):
            if item[field] != getattr(base, field):
                raise ValueError('ungrounded')

        part = item['part']
        if base.part is not None:
            if part != base.part:
                raise ValueError('ungrounded')
        elif part is not None and part not in sentence_parts:
            raise ValueError('ungrounded')

        polarity = item['polarity']
        if base.polarity != 'unknown':
            if polarity != base.polarity:
                raise ValueError('ungrounded')
        elif polarity not in ('positive', 'negative', 'unknown'):
            raise ValueError('ungrounded')

        validated.append(replace(base, part=part, polarity=polarity))

    validated.sort(key=lambda f: (f.start, f.end))
    return validated

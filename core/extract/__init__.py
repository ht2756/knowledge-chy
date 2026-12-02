"""Offline defect extraction. No database, web framework or model client."""

from dataclasses import asdict

from . import model, rules


def extract(text: str, replay=None, *, cell_start: int = 0) -> dict:
    if type(cell_start) is not int or cell_start < 0:
        raise ValueError('invalid cell offset')
    rows, issues = [], []
    segments = list(rules.clauses(text))
    only_template = bool(segments) and all(rules.template(s) for _, s in segments)
    for offset, sentence in segments:
        offset += cell_start
        if rules.template(sentence):
            continue
        facts = rules.findings(sentence)
        ambiguous = not facts or any(f.part is None or f.polarity == 'unknown' for f in facts)
        if ambiguous:
            try:
                request = model.request(sentence)
                if replay is None:
                    raise ValueError('no_replay')
                facts = model.validate(sentence, replay(request))
            except (ValueError, KeyError, TimeoutError) as exc:
                reason = str(exc) if isinstance(exc, ValueError) and str(exc) in model.REASONS else 'model_unavailable'
                issues.append({'start': offset, 'end': offset+len(sentence), 'reason': reason})
        rows.extend(dict(asdict(f), start=offset+f.start, end=offset+f.end) for f in facts)
    if not segments:
        issues.append({'start': cell_start, 'end': cell_start + len(text), 'reason': 'empty_text'})
    quality = ('degraded' if rows else 'review') if issues else 'high'
    return {'findings': rows, 'quality': quality, 'is_template': only_template, 'issues': issues}

"""G4 extraction only. Gold and predictions use the same cell-relative span contract."""

from collections import Counter
import re

from core.extract import rules

TRACKS = ('safety', 'repair_fund')
QUOTA = {'positive': 80, 'negative': 30, 'template': 20, 'mixed': 20}
KEY = ('start', 'end', 'part', 'defect', 'severity', 'polarity')
SOURCE = ('publish_id', 'source_cell', 'text_sha256', 'track')


def mentions(row):
    if not isinstance(row['findings'], list):
        raise ValueError('invalid findings')
    counts = Counter()
    for fact in row['findings']:
        start, end, part, defect, severity, polarity = key = tuple(fact[k] for k in KEY)
        if (type(start) is not int or type(end) is not int or not 0 <= start < end
                or part not in (*rules.PARTS, None) or defect not in rules.DEFECTS.values()
                or severity not in (*rules.SEVERITIES, None) or polarity not in ('positive', 'negative', 'unknown')):
            raise ValueError('invalid finding')
        counts[key] += 1
    return counts


def indexed(rows):
    result = {}
    for row in rows:
        key = row['id']
        if not isinstance(key, str) or not key or key in result:
            raise ValueError('invalid or duplicate sentence id')
        result[key] = row
    return result


def metrics(counts):
    tp, fp, fn = (counts[k] for k in ('tp', 'fp', 'fn'))
    return {**counts, 'precision': tp/(tp+fp) if tp+fp else None,
            'recall': tp/(tp+fn) if tp+fn else None}


def score(gold, predictions):
    gold, predictions = indexed(gold), indexed(predictions)
    if predictions.keys() - gold.keys():
        raise ValueError('prediction outside gold manifest')
    totals = {track: Counter(tp=0, fp=0, fn=0, negation_fp=0) for track in TRACKS}
    quota = {track: Counter() for track in TRACKS}
    details = []
    texts = set()
    publications = set()
    for key, row in gold.items():
        track, scenario = row['track'], row['scenario']
        if track not in TRACKS or scenario not in QUOTA:
            raise ValueError('invalid stratum')
        start = row.get('cell_start', 0)
        if (not all(isinstance(row[k], str) and row[k].strip() for k in SOURCE)
                or not re.fullmatch('[a-f0-9]{64}', row['text_sha256'])
                or type(start) is not int or start < 0):
            raise ValueError('invalid gold source')
        publications.add(row['publish_id'])
        if len(publications) > 1 or row['text_sha256'] in texts:
            raise ValueError('mixed publication or duplicate gold text')
        texts.add(row['text_sha256'])
        quota[track][scenario] += 1
        pred = predictions.get(key)
        if pred is not None and (any(pred[k] != row[k] for k in SOURCE) or pred.get('cell_start', 0) != start):
            raise ValueError('prediction source mismatch')
        truth, got = mentions(row), mentions(pred) if pred is not None else Counter()
        if any(k[0] < start for k in truth | got) or any(n > 1 for n in truth.values()):
            raise ValueError('invalid span or duplicate gold annotation')
        if scenario == 'template' and truth:
            raise ValueError('template has annotated defects')
        extra = got - truth
        neg_spans = {k[:2] for k in truth if k[-1] == 'negative'}
        counts = dict(tp=(got & truth).total(), fp=extra.total(), fn=(truth-got).total(),
                      negation_fp=sum(n for k, n in extra.items() if k[-1] == 'positive' and
                                      (scenario == 'negative' or k[:2] in neg_spans)))
        totals[track].update(counts)
        details.append({'id': key, **counts})
    all_counts = Counter()
    for counts in totals.values():
        all_counts.update(counts)
    overall = metrics(all_counts)
    complete = (gold.keys() == predictions.keys() and all(q == QUOTA for q in quota.values())
                and overall['precision'] is not None and overall['recall'] is not None)
    passed = complete and overall['precision'] >= .85 and overall['recall'] >= .80
    return {'status': ('pass' if passed else 'fail') if complete else 'unverified', 'overall': overall,
            'by_track': {t: metrics(v) for t, v in totals.items()}, 'strata': quota,
            'missing': sorted(gold.keys()-predictions.keys()), 'sentences': details}

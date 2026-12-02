"""Run S5 against offline artifacts; reports never authorize serving predictions."""

import hashlib
import json
from collections import Counter
from pathlib import Path

from core import inference
from core.inference import CLASSES, FACTS, Neighbor, vote
from . import metrics as scoring
from . import split as splitting


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def predict(row, train, bound, threshold):
    def candidates():
        for h in row.hits:
            r = train.get((h.inspection_id, row.track))
            if (r and r.org == row.org and r.building != row.building and r.inspected < row.inspected
                    and r.label_available_at <= row.prediction_at):
                gap = None if row.era is None or r.era is None else row.era - r.era
                yield Neighbor(r.inspection_id, r.building, r.label, h.score, gap, r.degraded)
    result = vote(row.track, candidates(), upper_bound=bound, threshold=threshold,
                  facts=row.known_facts(), emergency=row.emergency)
    result.update(inspection_id=row.inspection_id, truth=row.label)
    if row.track == 'repair_fund':
        result.update(prediction_at=row.prediction_at.isoformat(), known_facts=row.known_facts(),
                      evidence={k: v.model_dump(mode='json') for k, v in row.facts.items()})
    return result


def run(data):
    """Replay supplied scores for diagnostics, never as retrieval gate evidence."""
    report = _evaluate(data)
    report['retrieval'] = {'source': 'external_hits', 'gate_evidence': False}
    for track in report['tracks'].values():
        track['metrics']['verdict'] = 'diagnostic_only'
    return report


def _evaluate(data):
    groups, excluded = splitting.split(data)
    manifest = {k: [(r.inspection_id, r.track, r.building, r.inspected.isoformat()) for r in rows]
                for k, rows in groups.items()}
    train = {(r.inspection_id, r.track): r for r in groups['train']}
    grid = (.60, .65, .70, .75, .80, .85, .90, .95, 1.)
    reports = {}
    for track, classes in CLASSES.items():
        partitions = {k: [r for r in rows if r.track == track] for k, rows in groups.items()}
        frequencies = {k: Counter(r.label for r in rows) for k, rows in partitions.items()}
        cal = [r for r in partitions['calibration'] if r.label_available_at
               and r.label_available_at.date() < data.test_start]
        threshold, trials = None, []
        for tau in grid:
            results = [predict(r, train, data.upper_bound, tau) for r in cal]
            t = sum(p['state'] == 'tendency' for p in results)
            c = sum(p['truth'] == p['label'] for p in results)
            trials.append(dict(threshold=tau, T=t, C=c))
            if t and 100*c >= 85*t:
                threshold = tau
                break
        test = partitions['test']
        ledger = {}
        if track == 'repair_fund':
            facts = [r.known_facts() for r in test]
            for key in FACTS:
                known = sum(f[key] is not None for f in facts)
                ledger[key] = dict(available=known, unknown=len(facts)-known)
            ledger['all_known'] = sum(None not in f.values() for f in facts)
        predictions = [predict(r, train, data.upper_bound, threshold or grid[0]) for r in test]
        reports[track] = dict(classes=classes, frequencies=frequencies, fact_inventory=ledger,
                              calibration=dict(threshold=threshold, trials=trials, N=len(cal),
                                               excluded_late_labels=len(partitions['calibration'])-len(cal)),
                              evaluation_threshold=threshold or grid[0], predictions=predictions,
                              metrics=scoring.metrics(track, frequencies['train'].elements(), predictions,
                                                      calibrated=threshold is not None,
                                                      facts_verifiable=ledger.get('all_known', 1) > 0))
    binding = data.model_dump(mode='json', exclude={'rows'})
    code = {Path(m.__file__).parent.name + '/' + Path(m.__file__).name:
            hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest()
            for m in (inference, scoring, splitting)}
    code['backtest/__init__.py'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    return dict(state='draft', binding=binding, input_sha256=digest(data.model_dump(mode='json')),
                code_sha256=digest(code), split_sha256=digest([binding, manifest]), split=manifest,
                parameters=dict(top_k=30, min_n_eff=5, era_weights=[1,.6,.3], degraded_weight=.5,
                                calibration_grid=grid, calibration_target=.85),
                excluded=excluded, tracks=reports)

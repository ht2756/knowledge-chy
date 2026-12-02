"""Evaluate all registered variants against an independently frozen local ledger."""

from collections import Counter, defaultdict
from hashlib import sha256
from math import ceil
from statistics import mean
from time import perf_counter_ns

from pydantic import Field

from core.retrieval.contracts import Digest, Id, Query, Record
from core.retrieval.offline import MODES, REFERENCE, search


class Question(Record):
    id: Id
    query: Query
    candidates: list[tuple[Id, ...]]
    relevant: list[tuple[Id, ...]] = Field(min_length=1)
    excluded: dict[str, Id]  # Independently recorded exclusion IDs and reasons.


class Ledger(Record):
    snapshot_sha256: Digest
    questions: list[Question] = Field(min_length=1)


def evaluate(index, raw, expected_sha256, *, formal=True, backend=None):
    if sha256(raw).hexdigest() != expected_sha256:
        raise ValueError('gold ledger digest mismatch')
    ledger = Ledger.model_validate_json(raw, strict=True)
    questions = ledger.questions
    if ledger.snapshot_sha256 != index.fingerprint or len({i.id for i in questions}) != len(questions):
        raise ValueError('gold binding mismatch or duplicate query ID')
    counts = Counter((i.query.channel, i.query.track) for i in questions)
    if formal and counts != {(c, t): n for c, n in [('A', 30), ('B', 20)] for t in ('repair_fund', 'safety')}:
        raise ValueError('formal evaluation requires the frozen 60/40 track quotas')
    rows, groups = [], defaultdict(list)
    for item in questions:
        q = item.query
        allowed, gold = set(item.candidates), set(item.relevant)
        if (len(allowed) != len(item.candidates) or len(gold) != len(item.relevant) or
                not gold <= allowed or any(len(k) != (1 if q.channel == 'A' else 2) for k in allowed)):
            raise ValueError('invalid candidate or relevance universe')
        baseline = None
        for mode in MODES[q.channel]:
            start = perf_counter_ns()
            hits = search(index, q, mode, backend=backend)
            elapsed = (perf_counter_ns() - start) / 1e6
            returned = {h['id'] for h in hits}
            if not returned <= allowed:
                raise ValueError('result outside independent candidate ledger')
            recall = len(returned & gold) / len(gold)
            if mode == 'text':
                baseline = recall
            row = dict(id=item.id, channel=q.channel, track=q.track, mode=mode, recall=recall,
                       delta_vs_text=recall-baseline, missing=sorted(gold-returned), elapsed_ms=elapsed,
                       excluded=item.excluded, hits=[{k: h[k] for k in ('id', 'token', 'ranks', 'exact', 'score')}
                                                    for h in hits])
            rows.append(row)
            for scope in ('all', q.channel, q.track, f'{q.channel}:{q.track}'):
                groups[(scope, mode)].append(row)
    summaries = []
    for (scope, mode), group in sorted(groups.items()):
        times = sorted(r['elapsed_ms'] for r in group)
        summaries.append(dict(scope=scope, mode=mode, n=len(times), recall=mean(r['recall'] for r in group),
                              p50_ms=times[ceil(.5*len(times))-1], p95_ms=times[ceil(.95*len(times))-1]))
    return dict(backend=backend.name if backend else REFERENCE, backend_details=backend.metadata if backend else {},
                model=index.model, snapshot_sha256=index.fingerprint,
                ledger_sha256=expected_sha256, formal_quotas=formal, parameters=dict(top=50, rrf=60,
                tag_weights=[2, 3, 1], soft_step=.02, route_weight=1), rows=rows, summaries=summaries)

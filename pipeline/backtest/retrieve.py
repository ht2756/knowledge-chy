"""Rebuild channel-A hits from pinned local artifacts, before any per-route ranking."""

from collections import defaultdict
from contextlib import nullcontext
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime

from core.retrieval import offline as ranker
from core.retrieval.contracts import Binding, Digest, Features, Id, Query, Track
from pipeline.indexing import offline as indexing
from pipeline.indexing import postgres
from . import _evaluate, digest
from .split import Export, Hit, split


class Question(Features):
    inspection_id: Id
    track: Track
    text: Id
    features_at: AwareDatetime


class Ledger(Binding):
    export_sha256: Digest  # SHA-256 of the exact S5 input file, including corpus binding.
    index_sha256: Digest
    mode: Id
    backend: Literal['reference', 'pg16'] = 'reference'
    backend_sha256: Digest | None = None
    questions: list[Question]


def upper_bound(mode):
    routes = ranker.MODES['A'].get(mode)
    if not routes:
        raise ValueError('unknown channel A mode')
    return sum(1 / 61 for _ in routes) * (1 if mode == 'no_soft' else 1.06)


def backend_digest(backend):
    paths = [ranker.__file__] + ([postgres.__file__] if backend == 'pg16' else [])
    return digest([sha256(Path(p).read_bytes()).hexdigest() for p in paths])


def run_frozen(export_raw: bytes, snapshot_raw: bytes, ledger_raw: bytes,
               ledger_sha256: str, pdf_root: Path, *, backend='reference'):
    if sha256(ledger_raw).hexdigest() != ledger_sha256:
        raise ValueError('feature ledger digest mismatch')
    ledger = Ledger.model_validate_json(ledger_raw, strict=True)
    implementation = backend_digest(backend)
    if backend != ledger.backend or (ledger.backend_sha256 != implementation and
                                     (backend == 'pg16' or ledger.backend_sha256 is not None)):
        raise ValueError('frozen backend or implementation digest mismatch')
    if sha256(export_raw).hexdigest() != ledger.export_sha256:
        raise ValueError('S5 export digest mismatch')
    data = Export.model_validate_json(export_raw)
    if any(row.hits for row in data.rows):
        raise ValueError('external hits not permitted in frozen replay')
    if (ledger.publish_id, ledger.index_sha256) != (data.publish_id, data.index_sha256):
        raise ValueError('S4/S5 binding mismatch')
    index = indexing.build(snapshot_raw, data.index_sha256, pdf_root)
    if index.binding != (ledger.publish_id, ledger.index_version):
        raise ValueError('S4 index version or publish binding mismatch')
    if data.upper_bound != upper_bound(ledger.mode):
        raise ValueError('incorrect theoretical upper bound')
    # S4 model is an identifier; never treat a hash of an alias as a weights digest.
    if index.model != data.model_sha256 or ('vector' in ranker.MODES['A'][ledger.mode] and not index.model):
        raise ValueError('missing or mismatched frozen model digest')

    groups, _ = split(data)
    train = {(r.inspection_id, r.track): r for r in groups['train']}
    views = defaultdict(list)
    indexed = set()
    for view in index.cases:
        c = view.source
        key = (c.inspection_id, c.track)
        if key not in train:
            continue
        r = train[key]
        if (c.org, c.building, c.inspected, c.mapped_label) != (r.org, r.building, r.inspected, r.label):
            raise ValueError('training source identity/date/label mismatch')
        indexed.add(key)
        views[r.org, r.track].append((r, view))
    if indexed != train.keys():
        raise ValueError('training event missing from S4 index')

    held = groups['calibration'] + groups['test']
    questions = {(q.inspection_id, q.track): q for q in ledger.questions}
    if len(questions) != len(ledger.questions) or questions.keys() != {(r.inspection_id, r.track) for r in held}:
        raise ValueError('feature ledger must cover exactly the held-out events')
    with (postgres.pg_backend(index) if backend == 'pg16' else nullcontext()) as pg:
        _retrieve(held, questions, ledger, index, views, data.upper_bound, pg)
        details = dict(backend=backend, backend_name=pg.name if pg else ranker.REFERENCE,
                       backend_sha256=implementation, backend_details=pg.metadata if pg else {},
                       mode=ledger.mode)
    report = _evaluate(data)
    eligible = pg is not None and ledger.mode == 'hybrid'
    if not eligible:
        for track in report['tracks'].values():
            track['metrics']['verdict'] = 'diagnostic_only'
    report['parameters'].update(details)
    report['retrieval'] = dict(source='frozen_s4', gate_evidence=eligible, **details,
                               ledger_sha256=ledger_sha256, export_sha256=ledger.export_sha256,
                               index_version=ledger.index_version, index_sha256=index.fingerprint)
    report['code_sha256'] = digest([report['code_sha256'], implementation, *(sha256(Path(path).read_bytes()).hexdigest()
                                     for path in (__file__, indexing.__file__))])
    return report


def _retrieve(held, questions, ledger, index, views, bound, backend):
    for r in held:
        features = questions[r.inspection_id, r.track]
        if features.features_at != r.features_at or features.features_at > r.prediction_at:
            raise ValueError('query feature time mismatch')
        if r.emergency or (r.track == 'repair_fund' and any(v is not False for v in r.known_facts().values())):
            continue
        query = Query(**features.model_dump(exclude={'inspection_id', 'features_at'}), channel='A',
                      publish_id=ledger.publish_id, index_version=ledger.index_version, org=r.org,
                      building=r.building, before=r.inspected, as_of=r.inspected)
        pool = tuple(view for source, view in views[r.org, r.track] if source.building != r.building
                     and source.inspected < r.inspected and source.label_available_at <= r.prediction_at)
        hits = ranker.search(replace(index, cases=pool), query, mode=ledger.mode, limit=30, backend=backend)
        r.hits = [Hit(inspection_id=h['inspection_id'], score=h['score']) for h in hits]
        if any(h.score > bound for h in r.hits):
            raise ValueError('ranker exceeded theoretical upper bound')

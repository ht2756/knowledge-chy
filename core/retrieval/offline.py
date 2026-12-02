"""Deterministic local reference ranker; lexical/trigram scores are not PG scores."""

import json
import re
from collections import defaultdict

from .contracts import Query, digest


EDITIONS = {'repair_fund': {'京建发〔2010〕272号'},
            'safety': {'DB11/T 637-2024', 'GB 55021-2021', 'GB 50292-2015'}}
MODES = {'A': {'text': ('text',), 'vector': ('vector',), 'text_tags': ('text', 'tags'),
               'text_vector': ('text', 'vector'), 'hybrid': ('text', 'tags', 'vector'),
               'no_soft': ('text', 'tags', 'vector'), 'summary_only': ('text', 'tags', 'vector')},
         'B': {'text': ('text',), 'text_trgm': ('text', 'trgm'), 'hybrid': ('text', 'trgm', 'vector')}}


def _terms(text):
    tokens = set(re.findall(r'[a-z0-9_]+', text.lower()))
    for word in re.findall(r'[\u3400-\u9fff]+', text):
        tokens.update(word[i:i+2] for i in range(max(1, len(word)-1)))
    return tokens


def _grams(text):
    text = '  ' + text.lower() + ' '
    return {text[i:i+3] for i in range(len(text)-2)}


def _jaccard(a, b):
    a, b = set(a), set(b)
    return len(a & b) / len(a | b) if a or b else 0.0


def _soft(q, c):
    def band(floors):
        return sum(floors > ceiling for ceiling in (3, 6, 9))
    return sum((bool(q.structure and q.structure == c.structure),
                q.year is not None and c.year is not None and abs(q.year-c.year) <= 15,
                bool(q.floors and c.floors and band(q.floors) == band(c.floors))))


REFERENCE = 'offline-bigram-reference-v1'


def search(index, query: Query, mode='hybrid', limit=10, *, backend=None):
    q = Query.model_validate(query.model_dump(), strict=True)
    if index.binding != (q.publish_id, q.index_version) or mode not in MODES[q.channel]:
        raise ValueError('unavailable binding or ranking mode')
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError('invalid result budget')
    routes = MODES[q.channel][mode]
    if q.channel == 'A':
        if q.number or q.standard_no:
            raise ValueError('clause selector on case query')
        if q.before and q.before > q.as_of:
            raise ValueError('cutoff after query date')
        pool = [s for s in index.cases if s.source.org == q.org and s.source.track == q.track
                and (s.source.inspected is None or s.source.inspected <= q.as_of)
                and s.source.building != q.building and (q.before is None or
                (s.source.inspected and s.source.inspected < q.before))
                and (mode != 'summary_only' or s.key[1] == 'summary')]
    else:
        if q.before:
            raise ValueError('case cutoff on clause query')
        editions = {r.edition for r in index.rules if r.track == q.track and r.current and
                    r.status == 'confirmed' and r.valid_from <= q.as_of and r.valid_to is None}
        pool = [s for s in index.clauses if s.source.edition in editions & EDITIONS[q.track]
                and s.source.reviewed_on <= q.as_of]
    ranks = defaultdict(dict)
    exact = {s.key for s in pool if q.channel == 'B' and (q.number or q.standard_no)
             and (not q.number or s.source.number == q.number)
             and (not q.standard_no or s.source.standard_no == q.standard_no)}
    query_vec = None
    if 'vector' in routes:
        query_vec = index.vectors.get(digest(q.text))
        if not index.model or query_vec is None:
            raise ValueError('missing pinned query embedding')
    lookup = {s.key: s for s in pool}
    if backend is not None:
        for route, keys in backend.rank(index, pool, q.text, query_vec, routes).items():
            for rank, key in enumerate(keys, 1):
                ranks[key][route] = rank
        routes = [route for route in routes if route == 'tags']
    qt, qg = _terms(q.text), _grams(q.text)
    for route in routes:
        scored = []
        for s in pool:
            c = s.source
            if route == 'text':
                score = _jaccard(qt, _terms(s.text))
            elif route == 'trgm':
                score = _jaccard(qg, _grams(s.text))
            elif route == 'tags':
                if s.key[1] != 'summary':
                    score = 0
                elif q.tags.triples and c.tags.triples:
                    score = _jaccard(q.tags.triples, c.tags.triples)
                else:
                    score = sum(w * _jaccard(getattr(q.tags, k), getattr(c.tags, k)) for k, w in
                                [('part', 2), ('defect', 3), ('severity', 1)])
            else:
                vec = index.vectors.get(digest(s.text))
                if vec is None:
                    raise ValueError('incomplete candidate embeddings')
                score = sum(a*b for a, b in zip(query_vec, vec, strict=True))
            if score > 0:
                scored.append((-score, s.key))
        for rank, (_, key) in enumerate(sorted(scored)[:50], 1):
            ranks[key][route] = rank
    scores = {}
    for key in ranks.keys() | exact:
        score = sum(1 / (60 + r) for r in ranks[key].values())
        if q.channel == 'A' and mode != 'no_soft':
            score *= 1 + 0.02 * _soft(q, lookup[key].source)
        scores[key] = score
    hits, seen = [], set()
    for key in sorted(scores, key=lambda k: (k not in exact, -scores[k], k)):
        s, c = lookup[key], lookup[key].source
        identity = (c.building,) if q.channel == 'A' else key
        if identity in seen:
            continue
        seen.add(identity)
        hit = dict(id=identity, score=scores[key], ranks=ranks[key], exact=key in exact,
                   token=digest(json.dumps([index.fingerprint, q.channel, q.track, key])), text=s.text)
        if q.channel == 'A':
            hit.update(inspection_id=c.inspection_id, view=key[1], cells=s.cells, label=c.mapped_label,
                       suggestion=c.suggestion, suggestion_cell=c.suggestion_cell)
        else:
            hit.update(pdf_sha256=c.pdf_sha256, pdf=c.pdf, first=c.first, last=c.last,
                       parent_context=c.parent, table_context=list(c.tables))
        hits.append(hit)
        if len(hits) == limit:
            break
    return hits

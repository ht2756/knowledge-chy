"""Merge an approved review manifest with one pinned published timeline.

Use the schema subcommand to inspect the review JSON contract. Cell hashes cover exact UTF-8
strings (other JSON scalars: compact JSON); span offsets are Unicode [start,end).
Obtain --review-sha256 independently from the authorized review registry. A hash
does not authenticate a reviewer or prove that approved replacement text is safe.
The DB role and operator must be authorized for --org. Never resolve 'current'.
"""

import argparse
from collections import Counter
from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
from typing import Literal

import psycopg
from psycopg.rows import dict_row
from pydantic import Field

from core.inference import CLASSES
from core.extract.rules import clauses, template
from core.retrieval.contracts import Case, Digest, Features, Id, Record, Track, digest
from pipeline.indexing.postgres import _connection_params


class Source(Record):
    column: Id
    sha256: Digest


class Span(Record):
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    original_sha256: Digest
    text: str = Field(min_length=1)  # Reviewed, length-preserving replacement.


class Reviewed(Features):
    inspection_id: Id
    building: Id
    track: Track
    raw_id: Id
    source_sha256: Digest
    sheet: Id
    row_no: int = Field(gt=0)
    inspected: date
    edition_era: Id | None
    mapped_label: Id
    target_level: Literal['unit', 'eligibility']
    identity_confirmed: Literal[True]
    boilerplate: Literal[False]
    summary: list[Source] = Field(min_length=1)
    observation: Source
    spans: list[Span] = Field(min_length=1)
    suggestion_source: Source
    suggestion: str


class Manifest(Record):
    publish_id: int = Field(gt=0)
    org: Id
    reviewed_by: Id
    reviewed_on: date
    state: Literal['approved']
    cases: list[Reviewed] = Field(min_length=1)


def load_review(raw, fingerprint, publish_id, org):
    if sha256(raw).hexdigest() != fingerprint:
        raise ValueError('review digest mismatch')
    manifest = Manifest.model_validate_json(raw, strict=True)
    if (org != org.strip() or org.casefold() in {'', 'null', 'unassigned'} or
            (manifest.publish_id, manifest.org) != (publish_id, org)):
        raise ValueError('review scope mismatch')
    return manifest


def project(review, row, manifest):
    if (row['publish_id'] != manifest.publish_id or row['status'] != 'published' or
            row['org_scope'] != 'assigned' or row['org_code'] != manifest.org or
            str(row['building_id']) != review.building or not row['building_id'] or
            row['raw_id'] != review.raw_id or row['source_sha256'] != review.source_sha256 or
            row['sheet'] != review.sheet or row['row_no'] != review.row_no or
            row['detection_date'] != review.inspected or row['edition_era'] != review.edition_era):
        raise ValueError('snapshot binding mismatch')
    level = 'unit' if review.track == 'safety' else 'eligibility'
    if (row['mapping_status'] != 'mapped' or row['grade_code'] != review.mapped_label or
            review.mapped_label not in CLASSES[review.track] or review.target_level != level):
        raise ValueError('ineligible label or target level')
    cells = {}
    for c in row['payload']:
        col = c['col_letter']
        if col in cells:
            raise ValueError('ambiguous source cell')
        cells[col] = c['value']

    def check(source, allowed):
        if source.column not in allowed or source.column not in cells:
            raise ValueError('invalid source column')
        value = cells[source.column]
        if isinstance(value, (list, dict)):
            raise ValueError('invalid source value')
        text = value if isinstance(value, str) else json.dumps(value, allow_nan=False)
        if digest(text) != source.sha256:
            raise ValueError('cell digest mismatch')
        # Keep the sheet name and raw locator in the controlled manifest only.
        return digest(json.dumps([review.source_sha256, review.sheet, review.row_no, source.column]))

    summary = [check(s, {'N', 'O', 'P', 'I', 'H', 'G', 'AD', 'K'}) for s in review.summary]
    if len(summary) != len(set(summary)):
        raise ValueError('duplicate summary cell')
    columns = {s.column for s in review.summary}
    for feature, allowed in [(review.structure, {'N', 'O'}), (review.year, {'P'}), (review.floors, {'I'}),
                             (review.edition_era, {'H', 'G'}), (any(review.tags.model_dump().values()), {'AD'})]:
        if feature and columns.isdisjoint(allowed):
            raise ValueError('missing summary evidence')
    observation = check(review.observation, {'AD'})
    suggestion = check(review.suggestion_source, {'C', 'D', 'E'})
    if review.suggestion and not str(cells[review.suggestion_source.column] or '').strip():
        raise ValueError('suggestion has no source')
    original = cells['AD']
    if not isinstance(original, str):
        raise ValueError('invalid observation cell')
    masked = [' '] * len(original)
    previous = 0
    for s in review.spans:
        if (not previous <= s.start < s.end <= len(original) or len(s.text) != s.end - s.start or
                not s.text.strip() or digest(original[s.start:s.end]) != s.original_sha256):
            raise ValueError('invalid reviewed observation span')
        masked[s.start:s.end] = s.text
        previous = s.end
    return Case(**review.model_dump(include=set(Features.model_fields) | {
        'inspection_id', 'building', 'track', 'inspected', 'edition_era', 'mapped_label',
        'identity_confirmed', 'boilerplate', 'suggestion'}), org=manifest.org, active=True,
        summary_cells=summary, suggestion_cell=suggestion, observations=[dict(
            cell=observation, raw=''.join(masked), spans=[(s.start, s.end) for s in review.spans])])


def merge(manifest, rows):
    reviews = {(r.inspection_id, r.track): r for r in manifest.cases}
    if len(reviews) != len(manifest.cases):
        raise ValueError('duplicate review')
    results = {}
    for row in rows:
        key = row['inspection_id'], row['track']
        if key not in reviews or key in results:
            raise ValueError('unexpected or ambiguous snapshot record')
        results[key] = project(reviews[key], row, manifest)
    if results.keys() != reviews.keys():
        raise ValueError('missing snapshot record')
    return [results[k].model_dump(mode='json') for k in sorted(results)]


def formal_inventory(conn, publish_id, org):
    # Do not join the requested review IDs here: they are the set under audit.
    rows = conn.execute('''SELECT s.inspection_id, s.track, s.grade_code, s.detection_date, s.damage_desc
        FROM published_timeline_snapshot s JOIN governance_publish p USING (publish_id)
        WHERE s.publish_id=%s AND p.status='published' AND s.org_scope='assigned' AND s.org_code=%s
          AND s.mapping_status='mapped' ''', (publish_id, org))
    expected = set()
    excluded = []
    for row in rows:
        key = (row['inspection_id'], row['track'])
        reason = ('unsupported_target' if row['grade_code'] not in CLASSES.get(row['track'], ()) else
                  'missing_date' if not row['detection_date'] else
                  'no_observation' if not any(not template(s) for _, s in clauses(row['damage_desc'] or '')) else None)
        if reason:
            excluded.append((key, reason))
        else:
            expected.add(key)
    return expected, excluded


def export(conn, raw, fingerprint, publish_id, org, output, *, mode='formal'):
    manifest = load_review(raw, fingerprint, publish_id, org)
    if mode not in ('formal', 'subset'):
        raise ValueError('unknown export mode')
    exclusions = []
    if mode == 'formal':
        expected, exclusions = formal_inventory(conn, publish_id, org)
        reviewed = {(r.inspection_id, r.track) for r in manifest.cases}
        if reviewed != expected:
            raise ValueError(f'formal inventory mismatch: missing={len(expected-reviewed)}, extra={len(reviewed-expected)}')
    rows = conn.execute('''SELECT s.publish_id, p.status, s.org_scope, s.org_code, s.raw_id,
        s.building_id, s.inspection_id, s.track, s.source_sha256, s.sheet, s.row_no,
        s.detection_date, s.edition_era, s.grade_code, s.mapping_status, s.payload
        FROM published_timeline_snapshot s JOIN governance_publish p USING (publish_id)
        JOIN unnest(%s::text[], %s::text[]) AS requested(id, track)
          ON (s.inspection_id,s.track)=(requested.id,requested.track)
        WHERE s.publish_id=%s AND p.status='published' AND s.org_scope='assigned' AND s.org_code=%s''',
        ([r.inspection_id for r in manifest.cases], [r.track for r in manifest.cases],
         manifest.publish_id, manifest.org))
    cases = merge(manifest, rows)
    result = dict(publish_id=str(manifest.publish_id), review_sha256=fingerprint, mode=mode,
                  excluded_counts=dict(sorted(Counter(reason for _, reason in exclusions).items())),
                  exclusion_manifest_sha256=digest(json.dumps(sorted(exclusions))), cases=cases)
    data = (json.dumps(result, ensure_ascii=False, sort_keys=True) + '\n').encode()
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as stream:
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.link(stream.name, output)
        finally:
            Path(stream.name).unlink(missing_ok=True)
    return dict(count=len(cases), sha256=sha256(data).hexdigest())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('schema')
    job = sub.add_parser('export')
    job.add_argument('--publish-id', type=int, required=True)
    job.add_argument('--org', required=True)
    job.add_argument('--review', required=True, type=Path)
    job.add_argument('--review-sha256', required=True)
    job.add_argument('--output', required=True, type=Path)
    job.add_argument('--mode', choices=('formal', 'subset'), default='formal')
    args = parser.parse_args(argv)
    if args.command == 'schema':
        print(json.dumps(Manifest.model_json_schema(), indent=2))
        return 0
    try:
        raw = args.review.read_bytes()
        load_review(raw, args.review_sha256, args.publish_id, args.org)  # Reject before connecting.
        with psycopg.connect(**_connection_params(), row_factory=dict_row, connect_timeout=4,
                             options='-c search_path=pg_catalog,public') as conn:
            conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            report = export(conn, raw, args.review_sha256, args.publish_id, args.org, args.output, mode=args.mode)
    except (ValueError, KeyError, OSError, psycopg.Error) as exc:
        parser.exit(2, f'case export refused ({type(exc).__name__})\n')
    print(json.dumps(report))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

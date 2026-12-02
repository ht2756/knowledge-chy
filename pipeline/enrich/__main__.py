"""Offline S4 CLI; see pipeline/enrich/README.md for JSONL contracts."""

import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

from core.extract import extract, model, rules
from .evaluation import TRACKS, indexed, score


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(obj):
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True) + '\n').encode()


def rows(data):
    return [json.loads(line) for line in data.splitlines() if line.strip()]


def atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        try:
            file.write(data)
            file.close()
            os.replace(file.name, path)
        finally:
            Path(file.name).unlink(missing_ok=True)


def run(source, out, replay_path=None):
    data = source.read_bytes()
    inputs = indexed(rows(data))
    replay_bytes = replay_path.read_bytes() if replay_path else b'{}'
    cache = json.loads(replay_bytes)
    if not isinstance(cache, dict):
        raise ValueError('invalid replay cache')
    manifest = dict(input_sha256=digest(data), replay_sha256=digest(replay_bytes) if replay_path else None,
                    version=rules.VERSION, model=model.MODEL, prompt_sha256=digest(model.PROMPT.encode()))
    for row in inputs.values():
        start = row.get('cell_start', 0)
        if (type(start) is not int or start < 0 or row['track'] not in TRACKS or not isinstance(row['text'], str) or
                not all(isinstance(row[k], str) and row[k].strip() for k in ('publish_id', 'source_cell'))):
            raise ValueError('invalid input row')
    if len({r['publish_id'] for r in inputs.values()}) != 1:
        raise ValueError('expected one nonempty frozen publication')
    out.mkdir(parents=True, exist_ok=True)
    marker = out/'manifest.json'
    if marker.exists():
        if marker.read_bytes() != encode(manifest):
            raise ValueError('different run; use a new output directory')
    elif any(out.iterdir()):
        raise ValueError('output directory is not a prior run')
    else:
        atomic(marker, encode(manifest))
    spool = out/'rows'
    spool.mkdir(exist_ok=True)
    output = bytearray()
    stats = dict(inputs=len(inputs), success=0, skipped=0, failed=0, reasons={})
    for key, row in inputs.items():
        file = spool/(digest(key.encode())+'.json')
        if not file.exists():
            lookup = (lambda req: cache[req['key']]) if replay_path else None
            result = extract(row['text'], lookup, cell_start=row.get('cell_start', 0))
            record = {k: row[k] for k in ('id', 'publish_id', 'source_cell', 'track')}
            record.update(cell_start=row.get('cell_start', 0), text_sha256=digest(row['text'].encode()),
                          extractor_version=rules.VERSION, **result)
            atomic(file, encode(record))
        record_bytes = file.read_bytes()
        record = json.loads(record_bytes)
        state = 'skipped' if record['is_template'] else 'failed' if record['quality'] == 'review' else 'success'
        stats[state] += 1
        for issue in record['issues']:
            reason = issue['reason']
            stats['reasons'][reason] = stats['reasons'].get(reason, 0) + 1
        output.extend(record_bytes)
    atomic(out/'predictions.jsonl', output)
    return {**stats, 'output_sha256': digest(output)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='cmd', required=True)
    job = commands.add_parser('extract', help='extract a frozen local JSONL manifest')
    job.add_argument('input', type=Path)
    job.add_argument('output_dir', type=Path)
    job.add_argument('--replay', type=Path)
    gate = commands.add_parser('g4', help='score frozen extraction gold (0=pass, 1=not passed)')
    gate.add_argument('gold', type=Path)
    gate.add_argument('predictions', type=Path)
    gate.add_argument('--gold-sha256', required=True)
    args = parser.parse_args(argv)
    try:
        if args.cmd == 'extract':
            report = run(args.input, args.output_dir, args.replay)
        else:
            gold, predictions = args.gold.read_bytes(), args.predictions.read_bytes()
            if digest(gold) != args.gold_sha256:
                raise ValueError('gold digest mismatch')
            report = dict(score(rows(gold), rows(predictions)), gold_sha256=digest(gold),
                          predictions_sha256=digest(predictions))
    except (ValueError, TypeError, KeyError, OSError) as exc:
        # Malformed input and provider payloads must not leak raw cells to logs.
        print(f'invalid input or run state ({type(exc).__name__})', file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return int(args.cmd == 'g4' and report['status'] != 'pass')


if __name__ == '__main__':
    raise SystemExit(main())

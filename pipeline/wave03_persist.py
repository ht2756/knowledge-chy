"""Persist reproducible S4/S5 offline artifacts into PostgreSQL 16."""

import argparse
import json
from pathlib import Path
import sys

from sqlalchemy import text

from core.retrieval.contracts import Query, Snapshot, digest as digest_str
from pipeline.backtest import digest
from pipeline.backtest.retrieve import run_frozen
from pipeline.ingest.db import get_engine
from pipeline.wave03_store import _save_backtest, ingest_snapshot, search_persisted_chunks


def persist_frozen(conn, version, *, export_raw, snapshot_raw, ledger_raw, ledger_sha256,
                   pdf_root, backend='reference', report=None):
    """Replay the pinned artifacts, optionally compare a prior parsed CLI report, then store both tracks.

    Requires an existing ready index. Its fingerprints['index'] is the exact S4 snapshot
    SHA-256; ['manifest'] is the S5 corpus SHA-256. Snapshot extractor/dictionary/clause_ledger
    are the corresponding version digests. A model-free index uses model='none', fingerprint null.
    The caller owns the commit. PG ranking is opt-in and uses run_frozen's disposable backend.
    """
    if not conn.in_transaction():
        raise ValueError('draft persistence requires an open transaction')
    result = run_frozen(export_raw, snapshot_raw, ledger_raw, ledger_sha256, pdf_root, backend=backend)
    run_key = digest(result)
    if report is not None and digest(report) != run_key:
        raise ValueError('supplied report does not match frozen replay')
    snap = Snapshot.model_validate_json(snapshot_raw, strict=True)
    binding, retrieval = result['binding'], result['retrieval']
    with conn.begin_nested():
        idx = conn.execute(text("""SELECT i.* FROM wave03_index i JOIN governance_publish p USING(publish_id)
            WHERE index_version=:v AND i.status='ready' AND p.status='published' FOR SHARE"""),
            {'v': version}).mappings().one_or_none()
        expected = dict(index=binding['index_sha256'], manifest=binding['corpus_sha256'], model=binding['model_sha256'],
                        extractor=snap.extractor, dictionary=snap.dictionary, clauses=snap.clause_ledger)
        if (not idx or version != retrieval['index_version'] or str(idx['publish_id']) != binding['publish_id']
                or any(k not in idx['fingerprints'] or idx['fingerprints'][k] != v for k, v in expected.items())
                or (idx['model'] == 'none') != (snap.model is None)):
            raise ValueError('frozen report does not match ready index binding')
        split = dict(manifest=result['split'], sha256=result['split_sha256'], excluded=result['excluded'])
        ids = {}
        for track, record in result['tracks'].items():
            params = dict(binding=binding, retrieval=retrieval, parameters=result['parameters'],
                          fingerprints=idx['fingerprints'], model=idx['model'], input_sha256=result['input_sha256'],
                          **{k: v for k,v in record.items() if k not in ('predictions','metrics')})
            ids[track] = _save_backtest(conn, version, track, run_key, split, params,
                                        record['metrics'], record['predictions'], result['code_sha256'])
    return ids


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)

    s4 = sub.add_parser('ingest-s4', help='Ingest frozen S4 snapshot (+ optional enrich predictions) into PG16')
    s4.add_argument('--index-version', required=True)
    s4.add_argument('--snapshot', type=Path, required=True)
    s4.add_argument('--snapshot-sha256', required=True)
    s4.add_argument('--pdf-root', type=Path, required=True)
    s4.add_argument('--corpus-sha256')
    s4.add_argument('--predictions', type=Path)

    s5 = sub.add_parser('persist-s5', help='Replay frozen S5 artifacts and persist draft backtest_run rows')
    s5.add_argument('--index-version', required=True)
    s5.add_argument('--input', type=Path, required=True)
    s5.add_argument('--snapshot', type=Path, required=True)
    s5.add_argument('--features', type=Path, required=True)
    s5.add_argument('--features-sha256', required=True)
    s5.add_argument('--pdf-root', type=Path, required=True)
    s5.add_argument('--backend', choices=('reference', 'pg16'), default='reference')

    q4 = sub.add_parser('query-s4', help='Query persisted PG16 kb_chunk / kb_embedding tables')
    q4.add_argument('--index-version', required=True)
    q4.add_argument('--publish-id', type=int, required=True)
    q4.add_argument('--query', type=Path, required=True)
    q4.add_argument('--vectors', type=Path, help='Optional JSON mapping {sha256: vector} or Snapshot JSON')
    q4.add_argument('--mode', default='hybrid')
    q4.add_argument('--limit', type=int, default=10)

    for cmd in (s4, s5, q4):
        cmd.add_argument('--database-url')

    args = parser.parse_args(argv)
    engine = get_engine(args.database_url)
    try:
        with engine.begin() as conn:
            if args.command == 'ingest-s4':
                pred_raw = args.predictions.read_bytes() if args.predictions else None
                out = ingest_snapshot(
                    conn,
                    args.index_version,
                    args.snapshot.read_bytes(),
                    args.snapshot_sha256,
                    args.pdf_root,
                    corpus_sha256=args.corpus_sha256,
                    predictions_raw=pred_raw,
                )
            elif args.command == 'persist-s5':
                out = persist_frozen(
                    conn,
                    args.index_version,
                    export_raw=args.input.read_bytes(),
                    snapshot_raw=args.snapshot.read_bytes(),
                    ledger_raw=args.features.read_bytes(),
                    ledger_sha256=args.features_sha256,
                    pdf_root=args.pdf_root,
                    backend=args.backend,
                )
            else:
                q = Query.model_validate_json(args.query.read_bytes(), strict=True)
                qvec = None
                if args.vectors is not None:
                    vdata = json.loads(args.vectors.read_bytes())
                    vec_map = vdata.get('vectors', vdata) if isinstance(vdata, dict) else {}
                    qvec = vec_map.get(digest_str(q.text))
                out = search_persisted_chunks(
                    conn,
                    args.index_version,
                    args.publish_id,
                    q,
                    query_vector=qvec,
                    mode=args.mode,
                    limit=args.limit,
                )
    except (ValueError, OSError) as exc:
        print(f'wave03_persist refused ({type(exc).__name__}): {exc}', file=sys.stderr)
        return 2
    print(json.dumps(out, ensure_ascii=False, sort_keys=True, default=str))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

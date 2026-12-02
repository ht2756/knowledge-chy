"""Local-only S4 entry point; all digests are supplied by the caller."""

import argparse
import json
from contextlib import nullcontext
from pathlib import Path

from core.retrieval.contracts import Query
from core.retrieval.offline import REFERENCE, search
from .ablation import evaluate
from .offline import build
from .postgres import pg_backend


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('sha256')
    parser.add_argument('pdf_root', type=Path)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('inspect')
    query = sub.add_parser('search')
    query.add_argument('query', type=Path)
    query.add_argument('--mode', default='hybrid')
    ablation = sub.add_parser('ablate')
    ablation.add_argument('ledger', type=Path)
    ablation.add_argument('ledger_sha256')
    for command in (query, ablation):
        command.add_argument('--backend', choices=('reference', 'pg16'), default='reference')
    args = parser.parse_args()
    index = build(args.snapshot.read_bytes(), args.sha256, args.pdf_root)
    if args.command == 'inspect':
        result = dict(binding=index.binding, sha256=index.fingerprint, case_rankable_views=len(index.cases),
                      citable_clauses=len(index.clauses), model=index.model)
    else:
        with (pg_backend(index) if args.backend == 'pg16' else nullcontext()) as backend:
            if args.command == 'search':
                hits = search(index, Query.model_validate_json(args.query.read_bytes(), strict=True), args.mode,
                              backend=backend)
                result = dict(backend=backend.name if backend else REFERENCE, hits=hits)
            else:
                result = evaluate(index, args.ledger.read_bytes(), args.ledger_sha256, backend=backend)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()

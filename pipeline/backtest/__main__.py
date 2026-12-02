"""Generate a draft JSON report on stdout. No DB, HTTP or model calls."""

import argparse
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from . import run
from .split import Export


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--input', type=Path, help='frozen anonymized channel A JSON export')
    group.add_argument('--schema', action='store_true', help='print input JSON schema')
    parser.add_argument('--snapshot', type=Path, help='frozen S4 snapshot JSON')
    parser.add_argument('--features', type=Path, help='frozen per-question ledger JSON')
    parser.add_argument('--features-sha256', help='independently frozen ledger digest')
    parser.add_argument('--pdf-root', type=Path, help='controlled S4 PDF directory')
    parser.add_argument('--backend', choices=('reference', 'pg16'), default='reference',
                        help='match the frozen backend; pg16 uses only the designated local disposable')
    args = parser.parse_args()
    frozen = (args.snapshot, args.features, args.features_sha256, args.pdf_root)
    if (any(frozen) or args.backend == 'pg16') and (not all(frozen) or not args.input):
        parser.error('frozen replay requires --input, --snapshot, --features, --features-sha256 and --pdf-root')
    try:
        if all(frozen):
            from .retrieve import run_frozen
            report = run_frozen(args.input.read_bytes(), args.snapshot.read_bytes(),
                                args.features.read_bytes(), args.features_sha256, args.pdf_root,
                                backend=args.backend)
        else:
            report = Export.model_json_schema() if args.schema else run(
                Export.model_validate_json(args.input.read_bytes()))
    except (ValueError, OSError) as exc:
        parser.exit(2, 'invalid offline export: ' + (str(exc.error_count()) + ' validation errors'
                    if isinstance(exc, ValidationError) else str(exc)) + '\n')
    json.dump(report, sys.stdout, ensure_ascii=False, sort_keys=True, allow_nan=False)
    print()


if __name__ == '__main__':
    main()

"""Read-only feasibility counts on one frozen publication; never a G5 verdict."""

import argparse
from datetime import date
import json

from sqlalchemy import text

from core.inference import CLASSES
from pipeline.ingest.db import get_engine


def inspect(conn, publish_id: int, test_start: date) -> dict:
    state = conn.scalar(text('SELECT status FROM governance_publish WHERE publish_id=:p'), {'p': publish_id})
    if state != 'published':
        raise ValueError('expected a published snapshot')
    rows = conn.execute(text('''
        SELECT track, grade_code, count(*) AS n
        FROM published_timeline_snapshot
        WHERE publish_id=:p AND detection_date>=:start AND mapping_status='mapped'
          AND org_scope='assigned' AND nullif(btrim(org_code),'') IS NOT NULL
        GROUP BY track, grade_code
    '''), {'p': publish_id, 'start': test_start}).all()
    if not conn.scalar(text('SELECT EXISTS (SELECT FROM published_timeline_snapshot WHERE publish_id=:p)'),
                       {'p': publish_id}):
        raise ValueError('publication snapshot is unavailable')
    tracks = {}
    for track, classes in CLASSES.items():
        observed = {r.grade_code: r.n for r in rows if r.track == track}
        counts = {label: observed.get(label, 0) for label in classes}
        tracks[track] = {'support_upper_bounds': counts, 'N_upper_bound': sum(counts.values()),
                         'other_level_rows': sum(n for label, n in observed.items() if label not in classes),
                         'sample_gate_impossible': sum(counts.values()) < 200 or min(counts.values()) < 20}
    return {'publish_id': publish_id, 'test_start': test_start.isoformat(), 'scope': 'aggregate_upper_bound_only',
            'tracks': tracks}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publish-id', type=int, required=True)
    parser.add_argument('--test-start', type=date.fromisoformat, default=date(2024, 1, 1))
    args = parser.parse_args()
    with get_engine().begin() as conn:
        conn.exec_driver_sql('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        print(json.dumps(inspect(conn, args.publish_id, args.test_start), ensure_ascii=False, sort_keys=True))


if __name__ == '__main__':
    main()

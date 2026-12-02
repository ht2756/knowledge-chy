"""Export one authorized org's frozen AD cells for local extraction. No network model calls."""

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import tempfile

from sqlalchemy import text

from core.inference import CLASSES
from pipeline.ingest.db import get_engine


def export(conn, publish_id, org, output):
    if not org.strip() or org.casefold().strip() in {'null', 'unassigned'}:
        raise ValueError('an explicit authorized organization is required')
    rows = conn.execute(text('''
        SELECT s.inspection_id, s.track, s.grade_code, s.mapping_status, s.payload,
               s.source_sha256, s.sheet, s.row_no
        FROM published_timeline_snapshot s JOIN governance_publish p USING (publish_id)
        WHERE s.publish_id=:p AND p.status='published' AND s.org_code=:org
          AND s.org_scope='assigned' AND s.raw_id IS NOT NULL
        ORDER BY s.track, s.inspection_id
    '''), {'org': org, 'p': publish_id}).mappings()
    counts = Counter()
    digest = hashlib.sha256()
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            for row in rows:
                counts['scanned'] += 1
                if row['mapping_status'] != 'mapped' or row['grade_code'] not in CLASSES.get(row['track'], ()):
                    counts['excluded_label'] += 1
                    continue
                cells = [cell.get('value') for cell in row['payload'] if cell['col_letter'] == 'AD']
                if len(cells) != 1 or not isinstance(cells[0], str) or not cells[0].strip():
                    counts['excluded_missing_cell'] += 1
                    continue
                locator = f"{row['source_sha256']}:{row['sheet']}:AD{row['row_no']}"
                identity = json.dumps([publish_id, row['inspection_id'], row['track'], locator], ensure_ascii=False)
                record = dict(id=hashlib.sha256(identity.encode()).hexdigest(), publish_id=str(publish_id),
                              source_cell=locator, track=row['track'], text=cells[0])
                line = (json.dumps(record, ensure_ascii=False, sort_keys=True) + '\n').encode()
                stream.write(line)
                digest.update(line)
                counts['exported'] += 1
            if not counts['exported']:
                raise ValueError('no eligible cells in requested publication and scope')
            stream.flush()
            os.fsync(stream.fileno())
            os.link(tmp, output)  # Atomic create-only publication of the completed private file.
        finally:
            tmp.unlink(missing_ok=True)
    return dict(counts=counts, publish_id=publish_id, sha256=digest.hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publish-id', required=True, type=int)
    parser.add_argument('--org', required=True, help='operator-authorized scope, not an API parameter')
    parser.add_argument('--output', required=True, type=Path, help='new file in an existing controlled directory')
    args = parser.parse_args()
    with get_engine().begin() as conn:
        conn.exec_driver_sql('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        print(json.dumps(export(conn, args.publish_id, args.org, args.output), sort_keys=True))


if __name__ == '__main__':
    main()

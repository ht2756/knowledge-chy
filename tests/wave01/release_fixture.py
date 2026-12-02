"""Build expected events from fixture workbooks and explicitly declared tracks."""

import hashlib
import json

import openpyxl
from sqlalchemy import text


def release_options(engine, ns, mode, sources, *, raw_exclusions=None, index_exclusions=None):
    rows, excluded_rows, excluded_index = [], [], []
    for path, tracks in sources:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            with engine.connect() as conn:
                cells_iter = wb['Sheet1'].iter_rows(min_row=2, values_only=True)
                for n, (cells, track) in enumerate(zip(cells_iter, tracks, strict=True), 2):
                    row = dict(source_sha256=digest, sheet='Sheet1', row_no=n)
                    if track is None:
                        excluded_rows.append(dict(row, reason=raw_exclusions[cells[0]]))
                        continue
                    # Resolve only the surrogate ID of the independently specified building.
                    bid = conn.execute(text('SELECT building_id FROM buildings WHERE source_namespace=:ns '
                                            'AND zhuang_id=:z AND unique_code=:u'),
                                       dict(ns=ns, z=cells[1], u=cells[38])).scalar_one()
                    row.update(inspection_id=f'{ns}:{cells[0]}', building_id=bid,
                               track=track, org_code=cells[58])
                    rows.append(row)
                    if cells[0] in (index_exclusions or {}):
                        excluded_index.append(dict(row, reason=index_exclusions[cells[0]]))
        finally:
            wb.close()
    manifest = path.with_suffix('.manifest.json')
    manifest.write_text(json.dumps(dict(source_namespace=ns, publish_mode=mode, rows=rows,
                                        excluded_rows=excluded_rows, index_exclusions=excluded_index)))
    return dict(publish_mode=mode, source_manifest=manifest)

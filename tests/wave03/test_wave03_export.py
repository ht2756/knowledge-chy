import json

import pytest

from pipeline.wave03_export import export


def test_export_pinned_cells_and_no_overwrite(tmp_path):
    source = dict(inspection_id='one', track='safety', grade_code='Asu', mapping_status='mapped',
                  payload=[dict(col_letter='AD', value=' wall ')], source_sha256='1' * 64, sheet='S', row_no=3)

    class Connection:
        def execute(self, query, bindings):
            assert bindings == {'org': 'a', 'p': 8}
            assert 'published_timeline_snapshot' in str(query)
            return self

        def mappings(self):
            return [source, dict(source, grade_code='Au'), dict(source, payload=[])]

    path = tmp_path / 'cells'
    result = export(Connection(), 8, 'a', path)
    assert result['counts'] == dict(scanned=3, exported=1, excluded_label=1, excluded_missing_cell=1)
    assert json.loads(path.read_bytes())['text'] == ' wall '
    assert json.loads(path.read_bytes())['source_cell'].endswith(':S:AD3')
    assert path.stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        export(Connection(), 8, 'a', path)
    with pytest.raises(ValueError):
        export(Connection(), 8, 'unassigned', path)
    assert list(tmp_path.iterdir()) == [path]

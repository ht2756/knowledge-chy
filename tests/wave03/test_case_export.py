from datetime import date
from hashlib import sha256
import json

import pytest

from core.retrieval.contracts import Case, digest
from pipeline.indexing import case_export as ce


class Connection:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, sql, params):
        assert 'published_timeline_snapshot' in sql and "p.status='published'" in sql
        assert "s.org_scope='assigned'" in sql and 's.org_code=%s' in sql
        if len(params) == 2:
            return iter([dict(r, damage_desc='外墙开裂') for r in self.rows])
        ids, tracks, publication, org = params
        assert publication == 8 and org == 'org-a' and ids and len(ids) == len(tracks)
        return iter(self.rows)


@pytest.fixture
def sample():
    original = 'private:wall/end-private'
    ad = dict(column='AD', sha256=digest(original))
    case = dict(inspection_id='e1', building='7', track='safety', raw_id='private-id',
                sheet='private-sheet', row_no=2, source_sha256='a'*64, inspected='2020-03-01',
                edition_era=None, mapped_label='Asu', target_level='unit', identity_confirmed=True,
                boilerplate=False, summary=[ad.copy()], observation=ad.copy(),
                spans=[dict(start=8, end=12, original_sha256=digest('wall'), text='WALL')],
                suggestion_source=dict(column='E', sha256=digest('private-advice')), suggestion='reviewed advice')
    manifest = dict(publish_id=8, org='org-a', reviewed_by='operator', reviewed_on='2026-12-01',
                    state='approved', cases=[case])
    row = dict(publish_id=8, org_code='org-a', org_scope='assigned', status='published',
               building_id=7, inspection_id='e1', track='safety', mapping_status='mapped',
               grade_code='Asu', detection_date=date(2020, 3, 1), edition_era=None,
               raw_id='private-id', sheet='private-sheet', row_no=2, source_sha256='a'*64,
               payload=[dict(col_letter='AD', value=original), dict(col_letter='E', value='private-advice')])
    return manifest, row


def emit(manifest, rows, output, *, fingerprint=None, org='org-a', publication=8):
    raw = json.dumps(manifest).encode()
    return ce.export(Connection(rows), raw, fingerprint or sha256(raw).hexdigest(), publication, org, output)


def test_only_reviewed_content_reaches_case(sample, tmp_path):
    manifest, row = sample
    manifest['cases'].append(dict(manifest['cases'][0], track='repair_fund', target_level='eligibility', mapped_label='eligible'))
    other = dict(row, track='repair_fund', grade_code='eligible')
    path = tmp_path/'cases'
    info = emit(manifest, [row, other], path)
    assert info['count'] == 2 and path.stat().st_mode & 0o077 == 0
    assert b'private' not in path.read_bytes() and b'wall' not in path.read_bytes()
    cases = [Case.model_validate_json(json.dumps(c), strict=True) for c in json.loads(path.read_bytes())['cases']]
    assert [c.track for c in cases] == ['repair_fund', 'safety']
    for c in cases:
        obs, = c.observations
        assert obs.spans == [(8, 12)] and obs.raw == ' '*8 + 'WALL' + ' '*12
        assert obs.cell == c.summary_cells[0] and c.suggestion == 'reviewed advice'
    assert emit(manifest, [other, row], tmp_path/'again') == info
    with pytest.raises(FileExistsError):
        emit(manifest, [row, other], path)
    assert len(list(tmp_path.iterdir())) == 2


def test_formal_requires_all_eligible_events(sample, tmp_path):
    manifest, row = sample
    with pytest.raises(ValueError, match='missing=1'):
        emit(manifest, [row, dict(row, inspection_id='e2')], tmp_path/'out')
    assert not (tmp_path/'out').exists()


@pytest.mark.parametrize('change', [dict(publish_id=9), dict(status='draft'), dict(org_scope='unassigned'),
                         dict(org_code='other'), dict(building_id=8), dict(raw_id=None), dict(source_sha256='b'*64),
                         dict(sheet='other'), dict(row_no=3), dict(detection_date=None),
                         dict(detection_date=date(2020, 3, 2)), dict(grade_code='Au'), dict(mapping_status='pending')])
def test_snapshot_mismatch_is_atomic(sample, tmp_path, change):
    manifest, row = sample
    with pytest.raises(ValueError):
        emit(manifest, [dict(row, **change)], tmp_path/'out')
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('bad', ['level', 'label', 'cell', 'span', 'overlap', 'bounds', 'column', 'summary',
                                 'ambiguous_cell', 'missing', 'duplicate', 'manifest', 'org', 'publication'])
def test_invalid_evidence_rejected(sample, tmp_path, bad):
    manifest, row = sample
    case = manifest['cases'][0]
    rows, kwargs = [row], {}
    if bad == 'level':
        case['target_level'] = 'eligibility'
    elif bad == 'label':
        row['grade_code'] = case['mapped_label'] = 'Au'
    elif bad == 'cell':
        row['payload'][0]['value'] += ' '
    elif bad == 'span':
        case['spans'][0]['original_sha256'] = '0'*64
    elif bad == 'overlap':
        case['spans'] *= 2
    elif bad == 'bounds':
        case['spans'][0]['end'] = 100
    elif bad == 'column':
        case['observation'] = case['suggestion_source']
    elif bad == 'summary':
        case['year'] = 1990
    elif bad == 'ambiguous_cell':
        row['payload'].append(row['payload'][0])
    elif bad == 'missing':
        rows.clear()
    elif bad == 'duplicate':
        rows *= 2
    else:
        kwargs = {'manifest': dict(fingerprint='0'*64), 'org': dict(org='other'),
                  'publication': dict(publication=9)}[bad]
    with pytest.raises(ValueError):
        emit(manifest, rows, tmp_path/'out', **kwargs)
    assert not list(tmp_path.iterdir())


def test_cli_rejects_changed_review_before_connect(sample, tmp_path, monkeypatch, capsys):
    path = tmp_path/'review'
    path.write_text(json.dumps(sample[0]))
    monkeypatch.setattr(ce.psycopg, 'connect', lambda **_: pytest.fail('unexpected connection'))
    with pytest.raises(SystemExit) as error:
        ce.main(['export', '--review', str(path), '--org', 'org-a', '--publish-id', '8',
                 '--review-sha256', '0'*64, '--output', str(tmp_path/'out')])
    assert error.value.code == 2 and 'private' not in capsys.readouterr().err

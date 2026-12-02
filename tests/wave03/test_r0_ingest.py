"""Real PG integration, opt in with a disposable loopback DB named r0_test."""

import hashlib
import json
import os
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from pipeline.ingest.governor import govern_batch
from pipeline.ingest.loader import load_excel
from pipeline.ingest.reconciler import reconcile_batch
from pipeline.ingest.release import iter_index_inputs
from tests.wave01.unit.test_govern_timeline import _make_row, write_test_xlsx


@pytest.fixture
def engine(monkeypatch):
    base = os.getenv('R0_TEST_DATABASE_URL')
    if not base:
        pytest.skip('requires R0_TEST_DATABASE_URL')
    url = make_url(base)
    assert url.host in ('localhost', '127.0.0.1') and url.database == 'r0_test'
    name = 'r0_run_' + uuid4().hex
    admin = create_engine(url, isolation_level='AUTOCOMMIT')
    with admin.connect() as conn:
        conn.exec_driver_sql(f'CREATE DATABASE {name}')
    child = url.set(database=name)
    eng = create_engine(child)
    try:
        monkeypatch.setenv('DATABASE_URL', child.render_as_string(hide_password=False))
        command.upgrade(Config('alembic.ini'), 'head')
        yield eng
    finally:
        eng.dispose()
        with admin.connect() as conn:
            conn.exec_driver_sql(f'DROP DATABASE {name}')
        admin.dispose()


def test_controlled_release(engine, tmp_path):
    def ingest(name, rec, basis, damage):
        path = write_test_xlsx(tmp_path / (name + '.xlsx'), [
            _make_row(rec, 'Z-' + rec, unique_code='U-' + rec, appraisal_name='维修',
                      basis_name=basis, damage_desc=damage)])
        # Controlled inventory is built from fixture definitions before loading the candidate.
        source = dict(source_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), sheet='Sheet1',
                      row_no=2, inspection_id='demo:' + rec, building_id={'a': 1, 'b': 2}[rec],
                      org_code='01029', track='repair_fund')
        batch = load_excel(path, source_namespace='demo', engine=engine).batch_id
        result = reconcile_batch(batch, engine=engine)
        return batch, source, result

    def publish(batch, mode, rows, exclusions=()):
        manifest = dict(source_namespace='demo', publish_mode=mode, rows=rows, excluded_rows=[],
                        index_exclusions=[dict(r, reason='template') for r in exclusions])
        path = tmp_path / 'controlled.json'
        path.write_text(json.dumps(manifest))
        return govern_batch(batch, engine=engine, source_manifest=path, publish_mode=mode).publish_id

    b1, a, _ = ingest('a1', 'a', '京建发〔2010〕272号', '外墙开裂')
    with pytest.raises(ValueError, match='publish-mode'):
        govern_batch(b1, engine=engine)
    p1 = publish(b1, 'full', [a])
    b2, a2, result = ingest('a2', 'a', '京建发〔2010〕272号 ', '外墙开裂')
    assert result.inspections_updated == 1
    b3, b, _ = ingest('b', 'b', '京建发〔2010〕272号', '详见报告')
    with pytest.raises(ValueError, match='missing'):
        publish(b3, 'full', [a, b], [b])
    with pytest.raises(ValueError, match='extra'):
        publish(b3, 'full', [dict(b, building_id=1)], [dict(b, building_id=1)])
    with engine.connect() as conn:
        assert conn.scalar(text('SELECT max(publish_id) FROM governance_publish')) == p1
    p2 = publish(b3, 'incremental', [a, b], [b])
    with pytest.raises(ValueError, match='index_input'):
        publish(b2, 'incremental', [a2, b])
    p3 = publish(b2, 'incremental', [a2, b], [b])
    p4 = publish(b2, 'full', [a2])
    with engine.connect() as conn:
        for pid, source in [(p1, a), (p2, a), (p3, a2), (p4, a2)]:
            event, = list(iter_index_inputs(conn, pid, 'demo'))
            assert event['source_sha256'] == source['source_sha256']
            assert event['payload'][7]['value'] == '京建发〔2010〕272号' + (' ' if source == a2 else '')
        assert conn.scalar(text('SELECT count(DISTINCT raw_id) FROM inspection_revision WHERE inspection_id=:id'), {'id': 'demo:a'}) == 2
        assert conn.scalar(text('SELECT count(*) FROM published_timeline_snapshot WHERE publish_id=:p'), {'p': p4}) == 1
        assert conn.execute(text("SELECT publish_id FROM governance_publish WHERE status='published'")).scalars().all() == [p4]

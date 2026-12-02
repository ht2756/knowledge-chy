"""Offline S3 regressions. Never connect to the configured application database."""

import hashlib
import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.api import evidence, reports
from app.repo import evidence_repo
from app.schemas.reports import CreateReportRevisionRequest
from app.services import s3_qa
from pipeline.standards.clause_ledger import export, new_ledger


def _write_standard_pdf(path, width=100):
    writer = PdfWriter()
    page = writer.add_blank_page(width=width, height=100)
    font = DictionaryObject({NameObject(k): NameObject(v) for k, v in [
        ('/Type', '/Font'), ('/Subtype', '/Type1'), ('/BaseFont', '/Helvetica')]})
    page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'):
        DictionaryObject({NameObject('/F'): font})})
    stream = DecodedStreamObject()
    stream.set_data(b'BT /F 5 Tf 5 50 Td (1.1 SYNTHETIC fixture body) Tj ET')
    page[NameObject('/Contents')] = writer._add_object(stream)
    writer.write(path)


def _reviewed_row(path):
    """Mock the stored SQL projection using validated synthetic ledger bytes."""
    draft = new_ledger(path.parent, path.name, 'SYNTHETIC-1', 'SYNTHETIC').model_dump(mode='json')
    review = dict(reviewed_by='SYNTHETIC-test-only', reviewed_on='2026-01-01',
                  differences='SYNTHETIC fixture: none')
    draft['pages'][0].update(state='readable', review=review)
    draft['clauses'] = [dict(number='1.1', text_part='正文', parent='1', tables=[],
                             text='SYNTHETIC fixture body', first=1, last=1,
                             verified=True, review=review)]
    raw = json.dumps(draft).encode()
    digest = hashlib.sha256(raw).hexdigest()
    assert len(export(raw, digest, path.parent)['clauses']) == 1
    return dict(clause_id='synthetic:1.1', edition_id='SYNTHETIC-1', clause_no='1.1',
                text='SYNTHETIC fixture body', doc_sha256=draft['pdf_sha256'], pdf_path=str(path),
                text_part='正文', pages_readable=True, page_from=1, page_to=1,
                download_verified=True, transcription_verified=True,
                review_text_sha256=hashlib.sha256(b'SYNTHETIC fixture body').hexdigest(),
                review_provenance=dict(raw=raw.decode(), sha256=digest, standard_code='SYNTHETIC',
                                       edition_version='1', review_kind='synthetic'))


@pytest.mark.parametrize(('text', 'active'), [
    ('请回放旧报告中“楼体倾斜”的记录', False),
    ('旧报告写着：“现场有异响，外墙正在掉块”', False),
    ('2023年记录写着楼体倾斜，现在已无此现象', False),
    ('目前未见外墙饰面砖正在脱落', False),
    ('现场人员刚刚说：“外墙正在掉块”', True),
    ('外墙饰面砖正在脱落', True),
    ('过去未掉块，现在正在掉块', True),
    ('外墙正在掉块，电梯已恢复正常', True),
    ('外墙正在掉块，更正：外墙掉块系误报', False),
    ('楼体倾斜并非系误报', True),
])
def test_emergency_scope(text, active):
    assert s3_qa.detect_active_emergency(text) is active


def test_redacted_timeline_matches_api_allowlist():
    from pipeline.ingest.timeline_query import _extract_cells
    payload = [dict(col_letter=c, header=h, value='private') for c, h in
               [('BY', '坐标'), ('BZ', '位置'), ('ZZ', '新增列'), ('W', '地址')]]
    assert all(not evidence_repo.is_safe_excel_cell(c['col_letter'], c['header']) for c in payload)
    assert all('value' not in item for item in _extract_cells(payload, 9, redacted=True).values())


@pytest.mark.parametrize(('basis', 'reason', 'expected'), [
    ('京建发〔2010〕272号', '未载明条号', []),
    ('京建发〔2010〕272号', '符合第4.5.1条', ['4.5.1']),
    ('京建发〔2010〕272号', '符合第4.5.1条和第4.5.3条', ['4.5.1', '4.5.3']),
    ('', '依据第4.5.1条', []),
    ('京建发〔2010〕272号', '依据GB 50292第4.5.1条', []),
])
def test_history_requires_attributable_source(basis, reason, expected):
    assert evidence_repo.extract_272_cited_clauses(basis, reason) == expected


@pytest.mark.parametrize(('snap_version', 'snap_publish'), [(1, 20), (2, 21)])
def test_freeze_rejects_wrong_snapshot(monkeypatch, snap_version, snap_publish):
    monkeypatch.setattr(reports, 'db_begin', lambda: nullcontext(None))
    monkeypatch.setattr(reports, 'get_case_for_org', lambda *a, **k: {'fact_version': 2, 'publish_id': 20})
    monkeypatch.setattr(reports, 'get_revision_by_idempotency_key', lambda *a, **k: None)
    monkeypatch.setattr(reports, 'get_turn_snapshot_for_case', lambda *a, **k: {
        'fact_version': snap_version, 'publish_id': snap_publish,
    })
    with pytest.raises(HTTPException) as err:
        reports.create_report_revision(1, CreateReportRevisionRequest(
            turn_id=1, expected_fact_version=2, idempotency_key='new',
        ), SimpleNamespace(org_code='test'))
    assert err.value.status_code == 409


def test_pdf_response_owns_verified_bytes(monkeypatch, tmp_path):
    path = tmp_path / 'standard.pdf'
    def write_pdf(width):
        _write_standard_pdf(path, width)

    write_pdf(100)
    original = path.read_bytes()
    row = _reviewed_row(path)
    monkeypatch.setattr(evidence_repo, 'get_settings', lambda: SimpleNamespace(standards_pdf_dir=tmp_path, app_env='test'))
    monkeypatch.setattr(evidence_repo, 'get_evidence_token', lambda *a, **k: {'kind': 'clause', 'target_ref': {}})
    conn = Mock()
    conn.execute.return_value.mappings.return_value.first.return_value = row
    monkeypatch.setattr(evidence, 'db_connect', lambda: nullcontext(conn))
    user = SimpleNamespace(org_code='test')
    response = evidence.stream_evidence_pdf('token', user)
    write_pdf(200)
    assert response.body == original
    detail = evidence.get_evidence('token', user)
    assert not any(detail[k] for k in ('available', 'pdf_available', 'pdf_url', 'page_from', 'page_to'))
    with pytest.raises(HTTPException) as err:
        evidence.stream_evidence_pdf('token', user)
    assert err.value.status_code == 404
    path.write_bytes(original)
    assert evidence.stream_evidence_pdf('token', user).body == original


@pytest.mark.parametrize('override', [{'pages_readable': False}, {'text_part': '条文说明'}])
def test_clause_requires_readable_page_audit_and_main_text_part(monkeypatch, tmp_path, override):
    path = tmp_path / 'standard.pdf'
    _write_standard_pdf(path)
    row = _reviewed_row(path) | override
    monkeypatch.setattr(evidence_repo, 'get_settings', lambda: SimpleNamespace(standards_pdf_dir=tmp_path, app_env='test'))
    monkeypatch.setattr(evidence_repo, 'get_evidence_token', lambda *a, **k: {'kind': 'clause', 'target_ref': {}})
    conn = Mock()
    conn.execute.return_value.mappings.return_value.first.return_value = row
    monkeypatch.setattr(evidence, 'db_connect', lambda: nullcontext(conn))
    user = SimpleNamespace(org_code='test')
    detail = evidence.get_evidence('token', user)
    assert not any(detail[k] for k in ('available', 'pdf_available', 'pdf_url', 'page_from', 'page_to'))
    with pytest.raises(HTTPException) as err:
        evidence.stream_evidence_pdf('token', user)
    assert err.value.status_code == 404


def test_non_dev_env_blocks_default_session_secret_and_pilot_credentials(monkeypatch):
    from fastapi.testclient import TestClient

    from app import config as app_config
    from app import main as app_main
    from app.api import auth as auth_api
    from app.services import auth as auth_svc

    app_config.get_settings.cache_clear()
    try:
        for bad_secret in ('', app_config.DEFAULT_DEV_SESSION_SECRET, 'short-secret'):
            monkeypatch.setenv('APP_ENV', 'production')
            if bad_secret:
                monkeypatch.setenv('SESSION_SECRET', bad_secret)
            else:
                monkeypatch.delenv('SESSION_SECRET', raising=False)
            app_config.get_settings.cache_clear()
            with pytest.raises(RuntimeError, match='SESSION_SECRET'):
                app_main.create_app()

        monkeypatch.setenv('APP_ENV', 'production')
        monkeypatch.setenv('SESSION_SECRET', 'prod-strong-secret-key-at-least-32-bytes!')
        app_config.get_settings.cache_clear()
        prod_settings = app_config.get_settings()
        pilot_salt = hashlib.sha256(b'wave02-s3-pilot:org01029').hexdigest()[:32]
        pilot_hash = f'pbkdf2_sha256$260000${pilot_salt}$' + ('0' * 64)
        assert auth_svc.ensure_user_allowed_in_env('org01029', pilot_hash, settings=prod_settings) is False

        # Verify login rate limiter triggers 429 on repeated failures
        auth_svc.reset_login_rate_limiter()
        monkeypatch.setattr(auth_api, 'db_connect', lambda: nullcontext(Mock()))
        monkeypatch.setattr(auth_api, 'get_active_user_by_username', lambda *a, **k: None)
        client = TestClient(app_main.create_app())
        for _ in range(auth_svc.LOGIN_MAX_FAILURES):
            resp = client.post('/api/v1/auth/login', json={'username': 'nobody', 'password': 'wrong'})
            assert resp.status_code == 401
        blocked = client.post('/api/v1/auth/login', json={'username': 'nobody', 'password': 'wrong'})
        assert blocked.status_code == 429
    finally:
        auth_svc.reset_login_rate_limiter()
        app_config.get_settings.cache_clear()

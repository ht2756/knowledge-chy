"""R04-01: synthetic review credentials and fresh disposable PostgreSQL only.

No test creates a human sign-off for a real standard. The one real-PDF test
exercises pending import only. Synthetic positive fixtures use the public
import_reviewed_ledger entry point, never a verification-gate override.
"""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
import json
import secrets
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.api.deps import get_current_user
from app.config import get_settings
from app.main import create_app
from app.repo import evidence_repo
from app.services.auth import SessionUser
from app.services.standards_search_service import search_standards_clauses
from core.report import ExportBlockedError
from core.report.validator import validate_claim
from pipeline.standards.clause_ledger import import_reviewed_ledger, new_ledger
from pipeline.standards.seed_272 import EDITION_ID, S0_REQUIRED_CLAUSES, seed_272
from tests.wave04.conftest import docker_cmd, run_alembic, wait_pg_ready

REVISION = '0008_wave04_review_fixes'
ORG = 'synthetic-r0401'


@pytest.fixture(scope='module')
def provenance_pg(tmp_path_factory):
    """Never inherit a DATABASE_URL or clone/write the baseline database."""
    if (not shutil.which('docker') or subprocess.run(
            ['docker', 'image', 'inspect', 'house-safety-kb-db'], capture_output=True).returncode):
        pytest.skip('requires locally built house-safety-kb-db Docker image')
    password = secrets.token_hex(16)
    cid = docker_cmd('run', '--rm', '-d', '-p', '127.0.0.1::5432', '-e',
                     'POSTGRES_DB=wave04_r0401', '-e', f'POSTGRES_PASSWORD={password}',
                     'house-safety-kb-db')
    engine = None
    try:
        wait_pg_ready(cid)
        port = docker_cmd('port', cid, '5432/tcp').removeprefix('127.0.0.1:')
        assert port.isdecimal()
        url = f'postgresql+psycopg://postgres:{password}@127.0.0.1:{port}/wave04_r0401'
        engine = create_engine(url)
        with engine.connect() as conn:
            assert conn.scalar(text('SELECT current_database()')) == 'wave04_r0401'
        run_alembic(url, 'upgrade', '0007_wave04_s6_s7')
        output = tmp_path_factory.mktemp('r0401-frozen-report')
        old_pdf = b'%PDF-1.4\n% SYNTHETIC frozen historical report\n%%EOF'
        (output / 'old.pdf').write_bytes(old_pdf)
        with engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO standards (standard_id, code, name) VALUES ('legacy', 'legacy', 'synthetic');
                INSERT INTO standard_edition (edition_id, standard_id, version, status, review_status)
                VALUES ('legacy', 'legacy', '1', '现行', 'verified');
                INSERT INTO clauses (clause_id, edition_id, clause_no, text, transcription_verified)
                VALUES ('legacy:1', 'legacy', '1', 'SYNTHETIC legacy unproven text', true);
            """))
            case_id = conn.scalar(text("""
                INSERT INTO assessment_case (tracks, org_code, created_by)
                VALUES ('{repair_fund}', :org, 'synthetic') RETURNING case_id
            """), {'org': ORG})
            conv = conn.scalar(text("""
                INSERT INTO conversation (case_id, created_by) VALUES (:c, 'synthetic')
                RETURNING conversation_id
            """), {'c': case_id})
            msg = conn.scalar(text("""
                INSERT INTO message (conversation_id, client_msg_id, role, content, request_sha256)
                VALUES (:c, 'synthetic', 'user', 'synthetic', :sha) RETURNING message_id
            """), {'c': conv, 'sha': '1' * 64})
            turn = conn.scalar(text("""
                INSERT INTO turn_snapshot (conversation_id, message_id, case_id, fact_version, response_json)
                VALUES (:cv, :m, :c, 1, '{}') RETURNING turn_id
            """), {'cv': conv, 'm': msg, 'c': case_id})
            rid = conn.scalar(text("""
                INSERT INTO report_revision (case_id, revision_no, turn_id, fact_version,
                    template_version, idempotency_key, request_sha256, report_json,
                    pdf_path, pdf_sha256, created_by)
                VALUES (:c, 1, :t, 1, 's3_repair_fund_v1', 'legacy', :sha,
                    CAST(:report AS JSONB), 'old.pdf', :pdf_sha, 'synthetic')
                RETURNING revision_id
            """), {'c': case_id, 't': turn, 'sha': '1' * 64, 'pdf_sha': sha256(old_pdf).hexdigest(),
                   'report': json.dumps({'historical_clause_verified': True})})
            conn.execute(text("""
                INSERT INTO report_render_job (revision_id, status) VALUES (:r, 'ready')
            """), {'r': rid})
            before = dict(conn.execute(text('SELECT * FROM report_revision WHERE revision_id=:r'),
                                       {'r': rid}).mappings().one())
        run_alembic(url, 'upgrade', REVISION)
        yield engine, url, output, old_pdf, rid, before
    finally:
        if engine is not None:
            engine.dispose()
        docker_cmd('rm', '-f', cid)


@pytest.fixture
def synthetic_source(tmp_path):
    """Generate clearly synthetic content, reviews and original-byte digest."""
    writer = PdfWriter()
    font = DictionaryObject({NameObject(k): NameObject(v) for k, v in [
        ('/Type', '/Font'), ('/Subtype', '/Type1'), ('/BaseFont', '/Helvetica')]})
    clauses = []
    for index, number in enumerate(S0_REQUIRED_CLAUSES, 1):
        body = f'SYNTHETIC ONLY clause {number} requires an explicit test review.'
        page = writer.add_blank_page(width=600, height=200)
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'):
            DictionaryObject({NameObject('/F'): font})})
        stream = DecodedStreamObject()
        stream.set_data(f'BT /F 10 Tf 20 80 Td ({number} {body}) Tj ET'.encode())
        page[NameObject('/Contents')] = writer._add_object(stream)
        clauses.append({'clause_id': number, 'text': body, 'page': index})
    pdf = tmp_path / 'SYNTHETIC-272.pdf'
    writer.write(pdf)
    elements = tmp_path / 'elements.json'
    elements.write_text(json.dumps({'clauses': clauses}), encoding='utf-8')
    draft = new_ledger(tmp_path, pdf.name, EDITION_ID, EDITION_ID).model_dump(mode='json')
    review = {'reviewed_by': 'SYNTHETIC-reviewer-not-human-signoff',
              'reviewed_on': '2026-01-01', 'differences': 'SYNTHETIC fixture: none'}
    for p in draft['pages']:
        p.update(state='readable', review=dict(review))
    draft['clauses'] = [dict(number=c['clause_id'], text_part='正文', parent=c['clause_id'].split('.')[0],
                             tables=[], text=c['text'], first=c['page'], last=c['page'],
                             verified=True, review=dict(review)) for c in clauses]
    return pdf, elements, draft


@pytest.fixture
def pending(provenance_pg, synthetic_source, monkeypatch, reset_runtime_caches):
    engine, url, *_ = provenance_pg
    pdf, elements, draft = synthetic_source
    reset_runtime_caches(DATABASE_URL=url, APP_ENV='test')
    settings = replace(get_settings(), standards_pdf_dir=pdf.parent)
    monkeypatch.setattr(evidence_repo, 'get_settings', lambda: settings)
    result = seed_272(engine, pdf_path=pdf, elements_path=elements)
    assert result['machine_matched_count'] == len(S0_REQUIRED_CLAUSES)
    assert result['verified_count'] == 0
    with engine.connect() as conn, conn.begin():
        yield conn, pdf, draft
        conn.rollback()


def approve(conn, pdf, draft):
    raw = json.dumps(draft, ensure_ascii=False).encode('utf-8')
    return import_reviewed_ledger(conn, raw=raw, expected_sha256=sha256(raw).hexdigest(),
                                  pdf_root=pdf.parent, review_kind='synthetic')


def resolve(conn):
    token = evidence_repo.ensure_clause_evidence_token(
        conn, org_code=ORG, building_id=None, case_id=None, edition_id=EDITION_ID,
        clause_no='4.5.1', citation_label='SYNTHETIC test')
    detail = evidence_repo.resolve_evidence_detail(conn, evidence_id=token, org_code=ORG)
    record = evidence_repo.resolve_evidence_record_for_claim(
        conn, evidence_id=token, org_code=ORG, case_id=1, case_building_id=None,
        case_publish_id=None, case_short_alias='synthetic', current_fact_version=1,
        strict_clause_pdf=False)
    return token, detail, record


def assert_blocked(conn):
    token, detail, record = resolve(conn)
    assert detail['text'] is None
    assert detail['page_from'] is None and detail['pdf_url'] is None
    assert not detail['transcription_verified'] and not detail['pdf_available']
    assert not record.verified and not record.allowed_summary
    assert evidence_repo.resolve_evidence_pdf_bytes(conn, evidence_id=token, org_code=ORG) is None
    assert not evidence_repo.get_verified_clauses_for_edition(conn, edition_id=EDITION_ID)
    found = search_standards_clauses(conn, org_code=ORG, q='4.5.1')['items']
    assert found and not found[0]['citable'] and found[0]['text'] is None
    assert not search_standards_clauses(conn, org_code=ORG, q='4.5.1', include_unverified=False)['items']
    assert not search_standards_clauses(conn, org_code=ORG, q='requires an explicit')['items']
    with pytest.raises(ExportBlockedError):
        validate_claim({'text': 'synthetic citation', 'evidence_id': token,
                        'subject_type': 'standard_clause', 'subject_id': f'{EDITION_ID}#4.5.1'},
                       evidence_registry={token: record})


def test_machine_match_without_review_is_blocked_everywhere(pending):
    conn, _, _ = pending
    assert_blocked(conn)
    assert conn.scalar(text('SELECT count(*) FROM clauses WHERE transcription_verified')) == 0


def test_approved_synthetic_ledger_links_exact_text_and_pages_idempotently(pending):
    conn, pdf, draft = pending
    first = approve(conn, pdf, draft)
    assert first == approve(conn, pdf, draft)
    assert first['linked_count'] == len(S0_REQUIRED_CLAUSES)
    token, detail, record = resolve(conn)
    assert detail['transcription_verified'] and detail['pdf_available'] and record.verified
    assert detail['page_from'] == 5
    assert evidence_repo.resolve_evidence_pdf_bytes(conn, evidence_id=token, org_code=ORG)[0] == pdf.read_bytes()
    found = search_standards_clauses(conn, org_code=ORG, q='4.5.1', include_unverified=False)['items']
    assert found[0]['citable'] and found[0]['text'] == draft['clauses'][4]['text']
    rows = evidence_repo.get_verified_clauses_for_edition(conn, edition_id=EDITION_ID)
    assert len(rows) == len(S0_REQUIRED_CLAUSES)
    proof = rows[0]['review_provenance']
    assert proof['ledger_sha256'] == first['clause_ledger']
    assert proof['review']['reviewed_by'].startswith('SYNTHETIC')
    assert len(proof['text_sha256']) == 64
    assert conn.scalar(text('SELECT review_status FROM standard_edition WHERE edition_id=:ed'),
                       {'ed': EDITION_ID}) == 'pending'


@pytest.mark.parametrize('change', ['no_clause_review', 'no_page_review', 'no_differences',
                                   'future_review', 'commentary', 'wrong_text', 'wrong_page',
                                   'wrong_edition', 'wrong_standard', 'wrong_pdf_hash'])
def test_invalid_credentials_never_promote(pending, change):
    conn, pdf, draft = pending
    if change == 'no_clause_review':
        for c in draft['clauses']:
            c['review'] = None
    elif change == 'no_page_review':
        for p in draft['pages']:
            p['review'] = None
    elif change == 'no_differences':
        draft['clauses'][0]['review']['differences'] = ' '
    elif change == 'future_review':
        for c in draft['clauses']:
            c['review']['reviewed_on'] = '2999-01-01'
    elif change == 'commentary':
        for c in draft['clauses']:
            c['text_part'] = '条文说明'
    elif change == 'wrong_text':
        for c in draft['clauses']:
            c['text'] = c['text'].replace('requires', 'does not require')
    elif change == 'wrong_page':
        for c in draft['clauses']:
            c['first'] = c['last'] = 1 if c['first'] != 1 else 2
    elif change == 'wrong_edition':
        draft['edition'] = 'SYNTHETIC wrong edition'
    elif change == 'wrong_standard':
        draft['standard_no'] = 'SYNTHETIC wrong standard'
    else:
        draft['pdf_sha256'] = '0' * 64
    try:
        result = approve(conn, pdf, draft)
    except ValueError:
        pass
    else:
        assert result['linked_count'] == 0
    assert_blocked(conn)


@pytest.mark.parametrize('change', ['original_file', 'original_hash', 'version', 'standard_code',
                                   'text', 'page', 'text_digest', 'revocation', 'page_audit'])
def test_live_binding_mutations_invalidate_review(pending, change):
    conn, pdf, draft = pending
    approve(conn, pdf, draft)
    if change == 'original_file':
        pdf.write_bytes(pdf.read_bytes() + b'\n% replaced source')
    else:
        statements = {
            'original_hash': "UPDATE standard_edition SET doc_sha256=repeat('0',64) WHERE edition_id=:ed",
            'version': "UPDATE standard_edition SET version='changed' WHERE edition_id=:ed",
            'standard_code': "UPDATE standards SET code='changed' WHERE standard_id='JJF_2010_272'",
            'text': "UPDATE clauses SET text=text || ' changed' WHERE edition_id=:ed",
            'page': "UPDATE clauses SET page_to=page_to+1 WHERE edition_id=:ed",
            'text_digest': "UPDATE clauses SET review_text_sha256=repeat('0',64) WHERE edition_id=:ed",
            'revocation': "UPDATE standard_review_ledger SET revoked_at=now() WHERE edition_id=:ed",
            'page_audit': "UPDATE standard_page_audit SET readability='unreadable' WHERE edition_id=:ed",
        }
        conn.execute(text(statements[change]), {'ed': EDITION_ID})
    assert_blocked(conn)


def test_database_rejects_boolean_only_and_mutated_ledger(pending):
    conn, pdf, draft = pending
    with pytest.raises(IntegrityError), conn.begin_nested():
        conn.execute(text('UPDATE clauses SET transcription_verified=true WHERE edition_id=:ed'),
                     {'ed': EDITION_ID})
    approve(conn, pdf, draft)
    with pytest.raises(DBAPIError), conn.begin_nested():
        conn.execute(text("UPDATE standard_review_ledger SET ledger_raw=ledger_raw || ' '"))
    conn.execute(text('UPDATE standard_review_ledger SET revoked_at=now() WHERE edition_id=:ed'),
                 {'ed': EDITION_ID})
    with pytest.raises(ValueError, match='revoked'):
        approve(conn, pdf, draft)
    assert_blocked(conn)


@pytest.mark.parametrize('app_env', ['dev', 'production'])
def test_synthetic_review_cannot_be_registered_or_cited_outside_tests(pending, monkeypatch, app_env):
    conn, pdf, draft = pending
    approve(conn, pdf, draft)
    settings = replace(evidence_repo.get_settings(), app_env=app_env)
    monkeypatch.setattr(evidence_repo, 'get_settings', lambda: settings)
    monkeypatch.setenv('APP_ENV', app_env)
    with pytest.raises(ValueError, match='APP_ENV=test'):
        approve(conn, pdf, draft)
    assert_blocked(conn)


def test_unreviewed_clause_is_excluded_from_outbound_bundle_input(pending):
    from app.services.crosscheck_service import build_bundle_request_for_case

    conn, _, _ = pending
    _, detail, _ = resolve(conn)
    request = build_bundle_request_for_case(
        conn, case_row={'case_id': 1, 'fact_version': 1}, org_code=ORG,
        track='repair_fund', facts=[], evidence_items=[detail])
    assert request.clauses == []


def test_seeder_accepts_explicit_synthetic_approved_ledger(provenance_pg, synthetic_source, monkeypatch):
    monkeypatch.setenv('APP_ENV', 'test')
    engine, *_ = provenance_pg
    pdf, elements, draft = synthetic_source
    raw = json.dumps(draft).encode()
    source = pdf.parent / 'SYNTHETIC-reviewed.json'
    source.write_bytes(raw)
    for _ in range(2):
        result = seed_272(engine, pdf_path=pdf, elements_path=elements,
                          review_ledger_path=source, review_ledger_sha256=sha256(raw).hexdigest(),
                          review_kind='synthetic')
        assert result['verified_count'] == len(S0_REQUIRED_CLAUSES)
    with pytest.raises(ValueError, match='SHA-256 mismatch'):
        seed_272(engine, pdf_path=pdf, elements_path=elements,
                 review_ledger_path=source, review_ledger_sha256='0' * 64)


def test_real_272_import_without_any_approval_stays_pending(provenance_pg):
    engine, *_ = provenance_pg
    result = seed_272(engine)
    assert result['machine_matched_count'] > 0
    assert result['verified_count'] == 0
    assert all(not c['transcription_verified'] for c in result['s0_required_clauses'].values())


def test_migration_revokes_legacy_boolean_but_preserves_frozen_download(
        provenance_pg, reset_runtime_caches):
    engine, url, output, old_pdf, revision_id, before = provenance_pg
    reset_runtime_caches(DATABASE_URL=url, APP_ENV='test', REPORT_OUTPUT_DIR=str(output))
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT transcription_verified FROM clauses WHERE clause_id='legacy:1'")) is False
        assert conn.scalar(text("SELECT review_status FROM standard_edition WHERE edition_id='legacy'")) == 'pending'
        after = dict(conn.execute(text('SELECT * FROM report_revision WHERE revision_id=:r'),
                                  {'r': revision_id}).mappings().one())
        assert after == before
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: SessionUser(1, 'synthetic', ORG, 'analyst')
    with TestClient(app) as client:
        response = client.get(f'/api/v1/report-revisions/{revision_id}/download?format=pdf')
    assert response.status_code == 200
    assert response.content == old_pdf
    assert sha256(response.content).hexdigest() == before['pdf_sha256']


def test_unreviewed_pdf_endpoint_returns_404(pending, provenance_pg):
    conn, _, _ = pending
    token, _, _ = resolve(conn)
    conn.commit()
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: SessionUser(1, 'synthetic', ORG, 'analyst')
    with TestClient(app) as client:
        response = client.get(f'/api/v1/evidence/{token}/pdf')
    assert response.status_code == 404

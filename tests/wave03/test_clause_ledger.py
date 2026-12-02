import json
from hashlib import sha256

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from core.retrieval.contracts import Clause
from pipeline.standards.clause_ledger import export, main, new_ledger


@pytest.fixture
def ledger(tmp_path):
    writer = PdfWriter()
    font = DictionaryObject({NameObject(k): NameObject(v) for k, v in
                             [('/Type', '/Font'), ('/Subtype', '/Type1'), ('/BaseFont', '/Helvetica')]})
    for word in ['1.1 other 1.2 one', 'two', 'three']:
        page = writer.add_blank_page(width=200, height=200)
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F'): font})})
        stream = DecodedStreamObject()
        stream.set_data(f'BT /F 12 Tf 20 80 Td ({word}) Tj ET'.encode())
        page[NameObject('/Contents')] = writer._add_object(stream)
    writer.write(tmp_path/'demo.pdf')
    draft = new_ledger(tmp_path, 'demo.pdf', 'DEMO-1', 'DEMO').model_dump(mode='json')
    assert [p['state'] for p in draft['pages']] == ['pending'] * 3
    review = dict(reviewed_by='reviewer', reviewed_on='2026-12-01', differences='checked correction')
    for p in draft['pages']:
        p.update(state='readable', review=review)
    draft['clauses'] = [dict(number='1.2', text_part='正文', parent='1', tables=['Table A'],
                             text='one two three', first=1, last=3, review=review, verified=True)]
    return draft


def emit(ledger, root):
    raw = json.dumps(ledger).encode()
    return export(raw, sha256(raw).hexdigest(), root)


def test_snapshot_clause_contract_and_replay(ledger, tmp_path):
    ledger['clauses'].append(dict(ledger['clauses'][0], text_part='条文说明'))
    result = emit(ledger, tmp_path)
    assert result == emit(ledger, tmp_path)
    c, = result['clauses']
    obj = Clause.model_validate_json(json.dumps(c), strict=True)
    assert obj.citable and obj.active and obj.pages == ['readable'] * 3
    assert (obj.first, obj.last, obj.parent, obj.tables) == (1, 3, '1', ['Table A'])
    assert result['excluded'] == [dict(number='1.2', text_part='条文说明', reason='commentary')]


@pytest.mark.parametrize('change', [dict(state='ocr_suspect'), dict(state='unreadable'), dict(review=None)])
def test_middle_page_blocks_whole_clause(ledger, tmp_path, change):
    ledger['pages'][1].update(change)
    result = emit(ledger, tmp_path)
    assert not result['clauses'] and result['excluded'][0]['reason'] == 'page_not_reviewed_readable'


@pytest.mark.parametrize('change', [dict(number='1.1'), dict(review=None), dict(verified=False), dict(text='two'), dict(text='invented')])
def test_no_automatic_promotion(ledger, tmp_path, change):
    ledger['clauses'][0].update(change)
    assert not emit(ledger, tmp_path)['clauses']


@pytest.mark.parametrize('bad', ['count', 'gap', 'duplicate', 'range', 'digest', 'replace', 'escape', 'missing_diff'])
def test_invalid_inventory_or_source_rejected(ledger, tmp_path, bad):
    if bad == 'count':
        ledger['page_count'] += 1
    elif bad == 'gap':
        ledger['pages'].pop(1)
    elif bad == 'duplicate':
        ledger['clauses'] *= 2
    elif bad == 'range':
        ledger['clauses'][0]['last'] = 4
    elif bad == 'digest':
        ledger['pdf_sha256'] = '0' * 64
    elif bad == 'replace':
        (tmp_path/'demo.pdf').write_bytes(b'replaced')
    elif bad == 'escape':
        ledger['pdf'] = '../other.pdf'
    else:
        ledger['clauses'][0]['review']['differences'] = ' '
    with pytest.raises(ValueError):
        emit(ledger, tmp_path)


def test_cli_rejects_unfrozen_bytes_without_output(ledger, tmp_path):
    source, out = tmp_path/'ledger.json', tmp_path/'export.json'
    raw = json.dumps(ledger).encode()
    source.write_bytes(raw + b' ')
    args = ['export', str(source), '--ledger-sha256', sha256(raw).hexdigest(),
            '--pdf-root', str(tmp_path), '--output', str(out)]
    with pytest.raises(SystemExit) as error:
        main(args)
    assert error.value.code == 2 and not out.exists()
    source.write_bytes(raw)
    assert main(args) == 0 and json.loads(out.read_bytes()) == emit(ledger, tmp_path)

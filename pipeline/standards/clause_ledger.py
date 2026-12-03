"""Offline, one-edition physical-page ledger. See clause_ledger.md."""

import argparse
from datetime import date
from hashlib import sha256
from core.clause_location import matches_numbered_pages
from io import BytesIO
import json
import os
import unicodedata
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from core.retrieval.contracts import Clause, Digest, Id, Record


PageNo = Annotated[int, Field(strict=True, ge=1)]


class Review(Record):
    reviewed_by: Id
    reviewed_on: date
    differences: Id  # Explicitly record 'none' when there were no differences.


class Page(Record):
    number: PageNo
    state: Literal['pending', 'readable', 'ocr_suspect', 'unreadable'] = 'pending'
    review: Review | None = None


class Entry(Record):
    number: Id
    text_part: Literal['正文', '条文说明']
    parent: Id
    tables: list[Id]
    text: Id
    first: PageNo
    last: PageNo
    verified: bool = Field(default=False, strict=True)
    review: Review | None = None


class Ledger(Record):
    edition: Id
    standard_no: Id
    pdf: Id
    pdf_sha256: Digest
    page_count: PageNo
    pages: list[Page]
    clauses: list[Entry]


def validate_ledger(raw: bytes, expected_sha256: str) -> Ledger:
    """Validate the original approved bytes, without inventing review records."""
    if sha256(raw).hexdigest() != expected_sha256:
        raise ValueError('ledger SHA-256 mismatch')
    ledger = Ledger.model_validate_json(raw, strict=True)
    if [p.number for p in ledger.pages] != list(range(1, ledger.page_count + 1)):
        raise ValueError('incomplete or unordered physical page inventory')
    seen = set()
    for entry in ledger.clauses:
        key = (entry.number, entry.text_part)
        if key in seen or not 1 <= entry.first <= entry.last <= ledger.page_count:
            raise ValueError('duplicate clause or invalid physical range')
        seen.add(key)
    return ledger


def reviewed_entry(ledger: Ledger, *, number: str, text_part: str, text: str,
                   first: int, last: int) -> Entry | None:
    """Resolve an exact transcription and its inclusive human-reviewed pages."""
    for entry in ledger.clauses:
        if (entry.number, entry.text_part, entry.text, entry.first, entry.last) != (
                number, text_part, text, first, last):
            continue
        reviews = [entry.review] + [p.review for p in ledger.pages[first - 1:last]]
        if (text_part == '正文' and entry.verified
                and all(r is not None and r.reviewed_on <= date.today() for r in reviews)
                and all(p.state == 'readable' for p in ledger.pages[first - 1:last])):
            return entry
    return None


def pdf_bytes(root: Path, name: str) -> bytes:
    root = root.resolve(strict=True)
    path = (root / name).resolve()
    if Path(name).is_absolute() or not path.is_relative_to(root) or path.suffix.lower() != '.pdf':
        raise ValueError('expected a PDF inside the controlled root')
    return path.read_bytes()


def new_ledger(root: Path, pdf: str, edition: str, standard_no: str) -> Ledger:
    data = pdf_bytes(root, pdf)
    count = len(PdfReader(BytesIO(data), strict=True).pages)
    return Ledger(edition=edition, standard_no=standard_no, pdf=pdf, pdf_sha256=sha256(data).hexdigest(),
                  page_count=count, pages=[Page(number=i) for i in range(1, count + 1)], clauses=[])


def export(raw: bytes, expected_sha256: str, root: Path) -> dict:
    checksum = sha256(raw).hexdigest()
    ledger = validate_ledger(raw, expected_sha256)
    data = pdf_bytes(root, ledger.pdf)
    if sha256(data).hexdigest() != ledger.pdf_sha256:
        raise ValueError('PDF SHA-256 mismatch')
    pdf = PdfReader(BytesIO(data), strict=True)
    if len(pdf.pages) != ledger.page_count or [p.number for p in ledger.pages] != list(range(1, len(pdf.pages) + 1)):
        raise ValueError('incomplete or unordered physical page inventory')
    seen = set()
    clauses, excluded, page_text = [], [], {}
    for entry in ledger.clauses:
        key = (entry.number, entry.text_part)
        if key in seen or not 1 <= entry.first <= entry.last <= ledger.page_count:
            raise ValueError('duplicate clause or invalid physical range')
        seen.add(key)
        pages = ledger.pages[entry.first - 1:entry.last]
        if entry.text_part != '正文':
            reason = 'commentary'
        elif not entry.verified or entry.review is None:
            reason = 'transcription_not_reviewed'
        elif not all(p.state == 'readable' and p.review for p in pages):
            reason = 'page_not_reviewed_readable'
        elif reviewed_entry(ledger, number=entry.number, text_part=entry.text_part,
                            text=entry.text, first=entry.first, last=entry.last) is None:
            reason = 'review_date_invalid'
        else:
            for p in pages:
                if p.number not in page_text:
                    # PDF font maps can emit compatibility radicals (e.g. 康熙
                    # radicals). Preserve reviewed bytes; normalize only matching.
                    page_text[p.number] = unicodedata.normalize(
                        'NFKC', pdf.pages[p.number - 1].extract_text() or '')
            parts = [page_text[p.number] for p in pages]
            if not matches_numbered_pages(parts, unicodedata.normalize('NFKC', entry.number),
                                           unicodedata.normalize('NFKC', entry.text)):
                reason = 'transcription_not_on_claimed_pages'
            else:
                clause = Clause(**entry.model_dump(exclude={'verified', 'review'}), edition=ledger.edition,
                                standard_no=ledger.standard_no, pdf=ledger.pdf, pdf_sha256=ledger.pdf_sha256,
                                pages=[p.state for p in pages], reviewed_by=entry.review.reviewed_by,
                                reviewed_on=entry.review.reviewed_on, citable=True, active=True)
                clauses.append(clause.model_dump(mode='json'))
                continue
        excluded.append(dict(number=entry.number, text_part=entry.text_part, reason=reason))
    return dict(clause_ledger=checksum, clauses=clauses, excluded=excluded)


def import_reviewed_ledger(conn, *, raw: bytes, expected_sha256: str, pdf_root: Path,
                           review_kind: Literal['human', 'synthetic'] = 'human') -> dict:
    """Link an explicitly approved Ledger to existing online clauses atomically.

    The caller supplies the digest from its controlled approval register, not a
    digest auto-approved by this tool. Reviewer identity is recorded, not
    authenticated here. Tests must use visibly synthetic ledgers and PDFs.
    Re-import is idempotent; revoked ledgers cannot be silently reinstated.
    A partial ledger never promotes the entire edition's review_status.
    """
    from sqlalchemy import text as sql

    if review_kind not in {'human', 'synthetic'}:
        raise ValueError('unknown review kind')
    if review_kind == 'synthetic' and os.environ.get('APP_ENV', '').strip().lower() != 'test':
        raise ValueError('synthetic review registration requires APP_ENV=test')
    result = export(raw, expected_sha256, pdf_root)
    ledger = validate_ledger(raw, expected_sha256)
    with conn.begin_nested():
        edition = conn.execute(sql("""
            SELECT se.edition_id, se.version, se.doc_sha256, se.pdf_path, s.code
            FROM standard_edition se JOIN standards s ON s.standard_id = se.standard_id
            WHERE se.edition_id = :edition FOR UPDATE OF se
        """), {'edition': ledger.edition}).mappings().first()
        if (edition is None or edition['code'] != ledger.standard_no
                or edition['doc_sha256'] != ledger.pdf_sha256):
            raise ValueError('ledger standard, edition or original PDF binding mismatch')
        # Check the edition's actual bound file, not merely a same-named input.
        from pipeline.ingest.db import REPO_ROOT
        bound = Path(edition['pdf_path'] or '')
        bound = bound if bound.is_absolute() else REPO_ROOT / bound
        if bound.resolve() != (pdf_root / ledger.pdf).resolve():
            raise ValueError('ledger PDF path does not match online edition')
        rows = conn.execute(sql("""
            SELECT clause_id, clause_no, text_part, text, page_from, page_to
            FROM clauses WHERE edition_id = :edition FOR UPDATE
        """), {'edition': ledger.edition}).mappings().all()
        bindings = []
        for item in result['clauses']:
            matches = [r for r in rows if (r['clause_no'], r['text_part'], r['text'],
                       r['page_from'], r['page_to']) == (item['number'], item['text_part'],
                       item['text'], item['first'], item['last'])]
            if len(matches) != 1:
                raise ValueError('reviewed clause does not uniquely match online text and pages')
            bindings.append({'clause_id': matches[0]['clause_id'],
                             'digest': expected_sha256,
                             'text_digest': sha256(item['text'].encode('utf-8')).hexdigest()})
        conn.execute(sql("""
            INSERT INTO standard_review_ledger
                (ledger_sha256, ledger_raw, edition_id, edition_version, standard_code, doc_sha256, review_kind)
            VALUES (:digest, :raw, :edition, :version, :code, :pdf_digest, :kind)
            ON CONFLICT (ledger_sha256) DO NOTHING
        """), {'digest': expected_sha256, 'raw': raw.decode('utf-8'), 'edition': ledger.edition,
               'version': edition['version'], 'code': ledger.standard_no,
               'pdf_digest': ledger.pdf_sha256, 'kind': review_kind})
        stored = conn.execute(sql("""
            SELECT edition_version, revoked_at, review_kind FROM standard_review_ledger
            WHERE ledger_sha256 = :digest FOR UPDATE
        """), {'digest': expected_sha256}).mappings().one()
        if (stored['revoked_at'] is not None or stored['edition_version'] != edition['version']
                or stored['review_kind'] != review_kind):
            raise ValueError('review ledger revoked or bound to a different edition version/kind')
        has_verification_tier = bool(
            conn.execute(
                sql(
                    """
                    SELECT EXISTS (
                        SELECT 1
                        FROM information_schema.columns
                        WHERE table_schema = current_schema()
                          AND table_name = 'clauses'
                          AND column_name = 'verification_tier'
                    )
                    """
                )
            ).scalar_one()
        )
        update_sql = (
            """
            UPDATE clauses SET review_ledger_sha256 = :digest,
                review_text_sha256 = :text_digest,
                transcription_verified = true,
                verification_tier = 'verified_citable'
            WHERE clause_id = :clause_id
            """
            if has_verification_tier
            else """
            UPDATE clauses SET review_ledger_sha256 = :digest,
                review_text_sha256 = :text_digest,
                transcription_verified = true
            WHERE clause_id = :clause_id
            """
        )
        for binding in bindings:
            conn.execute(sql(update_sql), binding)
        for page in ledger.pages:
            if page.state == 'readable' and page.review is not None:
                conn.execute(sql("""
                    INSERT INTO standard_page_audit (edition_id, page_no, readability)
                    VALUES (:edition, :page, 'readable')
                    ON CONFLICT (edition_id, page_no) DO UPDATE SET readability = 'readable'
                """), {'edition': ledger.edition, 'page': page.number})
    return {**result, 'linked_count': len(bindings)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    init = sub.add_parser('init')
    init.add_argument('pdf')
    init.add_argument('--edition', required=True)
    init.add_argument('--standard-no', required=True)
    emit = sub.add_parser('export')
    emit.add_argument('ledger', type=Path)
    emit.add_argument('--ledger-sha256', required=True)
    for command in (init, emit):
        command.add_argument('--pdf-root', required=True, type=Path)
        command.add_argument('--output', required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == 'init':
            result = new_ledger(args.pdf_root, args.pdf, args.edition, args.standard_no).model_dump(mode='json')
        else:
            result = export(args.ledger.read_bytes(), args.ledger_sha256, args.pdf_root)
        with args.output.open('x', encoding='utf-8') as file:
            json.dump(result, file, ensure_ascii=False, indent=2)
            file.write('\n')
    except (ValueError, OSError, PdfReadError) as exc:
        parser.exit(2, f'invalid ledger, PDF or output ({type(exc).__name__})\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

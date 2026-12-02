"""Offline, one-edition physical-page ledger. See clause_ledger.md."""

import argparse
from datetime import date
from hashlib import sha256
from core.clause_location import matches_numbered_pages
from io import BytesIO
import json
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
    if checksum != expected_sha256:
        raise ValueError('ledger SHA-256 mismatch')
    ledger = Ledger.model_validate_json(raw, strict=True)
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
        else:
            for p in pages:
                if p.number not in page_text:
                    page_text[p.number] = ''.join((pdf.pages[p.number - 1].extract_text() or '').split())
            parts = [page_text[p.number] for p in pages]
            if not matches_numbered_pages(parts, entry.number, entry.text):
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

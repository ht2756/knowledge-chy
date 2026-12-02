"""Seed pending 272 transcriptions; only explicit approved ledgers establish review."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Literal

from pypdf import PdfReader
from sqlalchemy import Engine, text

from pipeline.ingest.db import REPO_ROOT, get_engine
from pipeline.standards.clause_ledger import import_reviewed_ledger, validate_ledger

EDITION_ID = "京建发〔2010〕272号"
STANDARD_ID = "JJF_2010_272"
DEFAULT_PDF_REL_PATH = "data/standards/pdfs/京建发〔2010〕272号_北京市住宅专项维修资金使用审核标准.pdf"
DEFAULT_ELEMENTS_REL_PATH = (
    "data/standards_work/elements/京建发_2010_272号_北京市住宅专项维修资金使用审核标准.json"
)
S0_REQUIRED_CLAUSES: tuple[str, ...] = ("1.2", "2.1", "2.2", "2.3", "4.5.1", "4.5.3")

_PUNCT_STRIP_RE = re.compile(r"[\s()（）,，;；:：.。]+")


def _normalize_for_match(raw: str) -> str:
    """Normalize NFKC Kangxi radicals and strip whitespace/punctuation for PDF comparison."""
    nfkc = unicodedata.normalize("NFKC", raw)
    return _PUNCT_STRIP_RE.sub("", nfkc)


def _clean_clause_text(raw: str) -> str:
    """Strip trailing next-section headings or webpage footer artifacts from JSON clause text."""
    cleaned = re.sub(r"\n+来源:北京住房公积金管理中心官网[\s\S]*$", "", raw).strip()
    cleaned = re.sub(r"\n+4\.\d+[^\n\d]+$", "", cleaned).strip()
    return cleaned


def _compute_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _extract_pdf_pages(pdf_path: Path) -> tuple[list[tuple[int, str, str]], str, list[tuple[int, int, int]]]:
    """Extract PDF pages, normalized text, and page offset spans in the concatenated text."""
    reader = PdfReader(str(pdf_path))
    pages: list[tuple[int, str, str]] = []
    spans: list[tuple[int, int, int]] = []
    parts: list[str] = []
    cursor = 0
    for idx, page in enumerate(reader.pages, start=1):
        raw_text = page.extract_text() or ""
        norm_text = _normalize_for_match(raw_text)
        pages.append((idx, raw_text, norm_text))
        spans.append((idx, cursor, cursor + len(norm_text)))
        parts.append(norm_text)
        cursor += len(norm_text)
    return pages, "".join(parts), spans


def _locate_pages(
    needle: str,
    full_norm_text: str,
    spans: list[tuple[int, int, int]],
    fallback_page: int,
) -> tuple[bool, int, int]:
    """Locate exact normalized clause text across PDF page spans."""
    if not needle:
        return False, fallback_page, fallback_page
    pos = full_norm_text.find(needle)
    if pos == -1:
        return False, fallback_page, fallback_page
    end_pos = pos + len(needle) - 1
    hit_pages = [
        page_no
        for page_no, start, end in spans
        if end > start and not (end_pos < start or pos >= end)
    ]
    if not hit_pages:
        return False, fallback_page, fallback_page
    return True, min(hit_pages), max(hit_pages)


def seed_272(
    engine: Engine | None = None,
    *,
    pdf_path: Path | None = None,
    elements_path: Path | None = None,
    review_ledger_path: Path | None = None,
    review_ledger_sha256: str | None = None,
    review_kind: Literal['human', 'synthetic'] = 'human',
) -> dict[str, Any]:
    """Locate candidate pages; never interpret machine matching as human review.

    For an approved ledger, pass both its path and independently registered
    original-byte digest. No reviewer, date or disposition is manufactured.
    """
    if (review_ledger_path is None) != (review_ledger_sha256 is None):
        raise ValueError('review ledger path and approved SHA-256 are both required')
    review_raw = review_ledger_path.read_bytes() if review_ledger_path is not None else None
    if review_raw is not None and validate_ledger(review_raw, review_ledger_sha256).edition != EDITION_ID:
        raise ValueError('review ledger must belong to the seeded 272 edition')
    db_engine = engine or get_engine()
    resolved_pdf = pdf_path or (REPO_ROOT / DEFAULT_PDF_REL_PATH)
    resolved_elements = elements_path or (REPO_ROOT / DEFAULT_ELEMENTS_REL_PATH)

    if not resolved_pdf.exists():
        raise FileNotFoundError(f"272 PDF not found: {resolved_pdf}")
    if not resolved_elements.exists():
        raise FileNotFoundError(f"272 elements JSON not found: {resolved_elements}")

    doc_sha256 = _compute_sha256(resolved_pdf)
    try:
        pdf_rel_path = resolved_pdf.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        pdf_rel_path = str(resolved_pdf.resolve())

    pages, full_norm_text, spans = _extract_pdf_pages(resolved_pdf)
    elements = json.loads(resolved_elements.read_text(encoding="utf-8"))
    raw_clauses = elements.get("clauses") or []
    if not raw_clauses:
        raise ValueError(f"No clauses found in {resolved_elements}")

    prepared_clauses: list[dict[str, Any]] = []
    verified_nos: list[str] = []
    unverified_nos: list[str] = []
    by_no: dict[str, dict[str, Any]] = {}

    for item in raw_clauses:
        clause_no = str(item["clause_id"]).strip()
        cleaned_text = _clean_clause_text(str(item["text"]))
        fallback_page = int(item.get("page") or 1)
        text_part = str(item.get("part") or "正文").strip() or "正文"
        chapter = str(item.get("chapter") or clause_no.split(".")[0]).strip()

        needle = _normalize_for_match(f"{clause_no}{cleaned_text}")
        verified, page_from, page_to = _locate_pages(
            needle, full_norm_text, spans, fallback_page
        )
        if verified:
            verified_nos.append(clause_no)
        else:
            unverified_nos.append(clause_no)

        row = {
            "clause_id": f"{STANDARD_ID}:{clause_no}",
            "edition_id": EDITION_ID,
            "clause_no": clause_no,
            "parent_id": chapter,
            "level": "clause",
            "text": cleaned_text,
            "text_part": text_part,
            "page_from": page_from,
            "page_to": page_to,
            "download_verified": True,
            "transcription_verified": False,
            "machine_matched": verified,
            "applicability_status": "unconfirmed",
        }
        prepared_clauses.append(row)
        by_no[clause_no] = row

    missing_required = [
        cno
        for cno in S0_REQUIRED_CLAUSES
        if cno not in by_no or not by_no[cno]["machine_matched"]
    ]
    if missing_required:
        raise RuntimeError(
            f"S0 required clauses failed PDF page verification: {missing_required}"
        )

    with db_engine.begin() as conn:
        # Ensure standard & edition rows exist (idempotent fallback if run before govern)
        conn.execute(
            text(
                """
                INSERT INTO standards (standard_id, code, name, level, mandatory, scope, doc_path)
                VALUES (
                    :standard_id,
                    :code,
                    :name,
                    '地方规范性文件',
                    false,
                    'repair_fund',
                    :doc_path
                )
                ON CONFLICT (standard_id) DO NOTHING
                """
            ),
            {
                "standard_id": STANDARD_ID,
                "code": EDITION_ID,
                "name": "北京市住宅专项维修资金使用审核标准",
                "doc_path": DEFAULT_ELEMENTS_REL_PATH,
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO standard_edition (
                    edition_id, standard_id, version, effective_from, effective_to,
                    status, doc_path, doc_sha256, pdf_path, review_status
                )
                VALUES (
                    :edition_id, :standard_id, '2010', '2010-05-19', NULL,
                    '现行', :doc_path, :doc_sha256, :pdf_path, 'pending'
                )
                ON CONFLICT (edition_id) DO UPDATE SET
                    doc_sha256 = EXCLUDED.doc_sha256,
                    pdf_path = EXCLUDED.pdf_path,
                    review_status = 'pending'
                """
            ),
            {
                "edition_id": EDITION_ID,
                "standard_id": STANDARD_ID,
                "doc_path": DEFAULT_ELEMENTS_REL_PATH,
                "doc_sha256": doc_sha256,
                "pdf_path": pdf_rel_path,
            },
        )

        for page_no, _raw_txt, norm_txt in pages:
            readability = "readable" if len(norm_txt) > 20 else "unreadable"
            conn.execute(
                text(
                    """
                    INSERT INTO standard_page_audit (edition_id, page_no, readability)
                    VALUES (:edition_id, :page_no, :readability)
                    ON CONFLICT (edition_id, page_no) DO UPDATE SET
                        readability = EXCLUDED.readability
                    """
                ),
                {
                    "edition_id": EDITION_ID,
                    "page_no": page_no,
                    "readability": readability,
                },
            )

        for row in prepared_clauses:
            conn.execute(
                text(
                    """
                    INSERT INTO clauses (
                        clause_id, edition_id, clause_no, parent_id, level, text,
                        text_part, page_from, page_to, download_verified,
                        transcription_verified, applicability_status
                    )
                    VALUES (
                        :clause_id, :edition_id, :clause_no, :parent_id, :level, :text,
                        :text_part, :page_from, :page_to, :download_verified,
                        :transcription_verified, :applicability_status
                    )
                    ON CONFLICT (clause_id) DO UPDATE SET
                        edition_id = EXCLUDED.edition_id,
                        clause_no = EXCLUDED.clause_no,
                        parent_id = EXCLUDED.parent_id,
                        level = EXCLUDED.level,
                        text = EXCLUDED.text,
                        text_part = EXCLUDED.text_part,
                        page_from = EXCLUDED.page_from,
                        page_to = EXCLUDED.page_to,
                        download_verified = EXCLUDED.download_verified,
                        transcription_verified = EXCLUDED.transcription_verified,
                        review_ledger_sha256 = NULL,
                        review_text_sha256 = NULL,
                        applicability_status = EXCLUDED.applicability_status
                    """
                ),
                row,
            )

        if review_ledger_path is not None:
            import_reviewed_ledger(
                conn, raw=review_raw,
                expected_sha256=review_ledger_sha256,
                pdf_root=resolved_pdf.resolve().parent,
                review_kind=review_kind,
            )
        reviewed = set(conn.execute(text("""
            SELECT clause_no FROM clauses
            WHERE edition_id = :edition AND transcription_verified
        """), {'edition': EDITION_ID}).scalars())
        for row in prepared_clauses:
            row['transcription_verified'] = row['clause_no'] in reviewed

    return {
        "edition_id": EDITION_ID,
        "doc_sha256": doc_sha256,
        "pdf_path": pdf_rel_path,
        "page_count": len(pages),
        "total_clauses": len(prepared_clauses),
        "verified_count": len(reviewed),
        "unverified_clauses": [r['clause_no'] for r in prepared_clauses
                               if not r['transcription_verified']],
        "machine_matched_count": len(verified_nos),
        "machine_unmatched_clauses": unverified_nos,
        "review_ledger_sha256": review_ledger_sha256,
        "s0_required_clauses": {
            cno: {
                "clause_id": by_no[cno]["clause_id"],
                "text_part": by_no[cno]["text_part"],
                "page_from": by_no[cno]["page_from"],
                "page_to": by_no[cno]["page_to"],
                "transcription_verified": by_no[cno]["transcription_verified"],
            }
            for cno in S0_REQUIRED_CLAUSES
        },
    }


def verify_272(
    engine: Engine | None = None,
    *,
    pdf_path: Path | None = None,
) -> dict[str, Any]:
    """Read-only verification that DB ``standard_edition`` and S0 clauses match the bound PDF on disk."""
    db_engine = engine or get_engine()
    resolved_pdf = pdf_path or (REPO_ROOT / DEFAULT_PDF_REL_PATH)
    if not resolved_pdf.exists():
        raise FileNotFoundError(f"272 PDF not found: {resolved_pdf}")
    disk_sha256 = _compute_sha256(resolved_pdf)

    with db_engine.connect() as conn:
        ed = conn.execute(
            text(
                """
                SELECT edition_id, doc_sha256, pdf_path, review_status
                FROM standard_edition
                WHERE edition_id = :edition_id
                """
            ),
            {"edition_id": EDITION_ID},
        ).mappings().first()
        if ed is None:
            raise RuntimeError(f"standard_edition missing for {EDITION_ID}")
        if ed["doc_sha256"] != disk_sha256:
            raise RuntimeError(
                f"doc_sha256 mismatch for {EDITION_ID}: db={ed['doc_sha256']} disk={disk_sha256}"
            )
        rows = conn.execute(
            text(
                """
                SELECT clause_no, text_part, page_from, page_to, download_verified, transcription_verified
                FROM clauses
                WHERE edition_id = :edition_id
                  AND clause_no = ANY(:required)
                """
            ),
            {"edition_id": EDITION_ID, "required": list(S0_REQUIRED_CLAUSES)},
        ).mappings().all()
        by_no = {str(r["clause_no"]): dict(r) for r in rows}
        missing = [
            cno
            for cno in S0_REQUIRED_CLAUSES
            if cno not in by_no
            or not by_no[cno]["download_verified"]
            or not by_no[cno]["transcription_verified"]
            or by_no[cno]["page_from"] is None
        ]
        if missing:
            raise RuntimeError(f"S0 required clauses unverified or missing in DB: {missing}")
        from app.repo.evidence_repo import get_verified_clauses_for_edition
        live = get_verified_clauses_for_edition(conn, edition_id=EDITION_ID,
                                               clause_nos=list(S0_REQUIRED_CLAUSES))
        if {r['clause_no'] for r in live} != set(S0_REQUIRED_CLAUSES):
            raise RuntimeError('S0 required clauses lack valid live review provenance')

    return {
        "edition_id": EDITION_ID,
        "doc_sha256": disk_sha256,
        "pdf_path": ed["pdf_path"],
        "verified_read_only": True,
        "s0_required_clauses": by_no,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed and verify 京建发〔2010〕272号 clauses")
    parser.add_argument("--database-url", default=None, help="Optional SQLAlchemy database URL")
    parser.add_argument('--review-ledger', type=Path)
    parser.add_argument('--review-ledger-sha256', help='Digest from the controlled approval register')
    parser.add_argument('--review-kind', choices=['human', 'synthetic'], default='human')
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Read-only check that DB doc_sha256, pdf_path, and S0 clauses match disk PDF",
    )
    args = parser.parse_args(argv)
    engine = get_engine(args.database_url)
    summary = verify_272(engine=engine) if args.verify_only else seed_272(
        engine=engine, review_ledger_path=args.review_ledger,
        review_ledger_sha256=args.review_ledger_sha256,
        review_kind=args.review_kind,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

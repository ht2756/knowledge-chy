"""Backfill historical ``inspection_standards`` aliases and backlink business-column clause citations."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from dataclasses import asdict, dataclass
from typing import Any, Sequence

from sqlalchemy import Connection, Engine, text

from core.extract.clause_citations import (
    ClauseCitation,
    StandardMatcher,
    build_standard_matcher,
    extract_clause_citations,
    normalize_standard_key,
)
from core.tracks.normalize import _BOOK_TITLE_RE, extract_standard_candidates
from pipeline.standards.basis_codes import BASIS_CODE_MAP

from .db import get_engine
from .excel import PayloadAccessor

DEFAULT_EXTRACTOR_VERSION = "v2.0.0"

TARGET_COLUMNS: tuple[tuple[str, str], ...] = (
    ("鉴定结论-验算评级结果", "AH"),
    ("鉴定结论-现场检查检测情况及主要损坏", "AD"),
    ("鉴定结论-鉴定结论解释", "AG"),
    ("处理建议结论", "C"),
)

_EXTENDED_CODE_RE = re.compile(
    r"(?:"
    r"京建发\s*[〔【\[]\s*\d{4}\s*[〕】\]]\s*\d+\s*号"
    r"|京房地修字\s*[〔（(]\s*\d{4}\s*[〕）)]\s*第?\s*\d+\s*号"
    r"|城住字\s*[〔（(]\s*\d{2,4}\s*[〕）)]\s*第?\s*\d+\s*号"
    r"|京房修字\s*[〔（(]\s*\d{2,4}\s*[〕）)]\s*第?\s*\d+\s*号"
    r"|建村函\s*[〔（(]\s*\d{4}\s*[〕）)]\s*\d+\s*号"
    r"|建设部令第\s*\d+\s*号"
    r"|(?:T\s*/\s*)?(?:DB\s*\d{2}|GB|JGJ|CECS)\s*(?:[/ ]\s*[TＴ])?\s*\d+(?:\.\d+)?\s*[-:：]\s*\d{2,4}"
    r")",
    re.I,
)

_NOISE_SEGMENTS = {
    "其他",
    "其它",
    "无",
    "没有",
    "无鉴定内容",
    "见报告",
    "见报告。",
    "不涉及",
    "不涉及鉴定",
    "只做检测",
    "本项目只做检测",
    "图纸资料",
    "////",
}

_TRAILING_NOISE_RE = re.compile(r"[等。.;；\s]+$")
_CODE_YEAR_RE = re.compile(r"[-:：]\s*((?:19|20)\d{2}|\d{2})(?!\d)")
_SPACE_T_RE = re.compile(r"^(GB|JGJ|CECS|DB\d{2})\s+T\s*(\d)", re.I)


@dataclass(frozen=True)
class CatalogIndex:
    """In-memory index of standards, editions, and aliases loaded from Postgres."""

    standard_ids: set[str]
    edition_ids: set[str]
    editions_with_pdf: set[str]
    edition_to_standard: dict[str, str]
    alias_lookup: dict[str, tuple[str, str | None]]
    matcher: StandardMatcher


@dataclass(frozen=True)
class ContentIndex:
    """In-memory index of ingested clauses and tables per edition."""

    editions_with_content: set[str]
    clauses_by_edition: dict[str, set[str]]
    parents_by_edition: dict[str, set[str]]
    section_prefixes_by_edition: dict[str, set[str]]
    tables_by_edition: dict[str, set[str]]
    normalized_tables_by_edition: dict[str, set[str]]


@dataclass
class BacklinkResult:
    """Summary metrics returned by ``run_backlink``."""

    dry_run: bool
    extractor_version: str
    inspections_scanned: int
    standards_rows_checked: int
    standards_rows_updated: int
    standards_rows_deduped: int
    standards_rows_still_unmapped: int
    citations_extracted: int
    citations_upserted: int
    citations_deleted: int
    match_status_counts: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _clean_text(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.lower() in {"nan", "none", "null", "<none>"}:
        return None
    return s


def _normalize_table_key(table_no: str) -> str:
    s = table_no.strip().replace("－", "-").replace("—", "-").replace("–", "-")
    return re.sub(r"\s+", "", s).upper()


def _extract_year_from_text(text_val: str) -> str | None:
    m = _CODE_YEAR_RE.search(text_val)
    if not m:
        return None
    yr = m.group(1)
    if len(yr) == 2:
        return f"19{yr}" if int(yr) >= 50 else f"20{yr}"
    return yr


def _code_lookup_variants(token: str) -> list[str]:
    """Build canonical lookup keys for a standard code token without inventing ``/T``."""
    variants: list[str] = []
    raw_stripped = token.strip()
    candidates = [raw_stripped]
    # Normalize "CECS 252:2009" / "CECS 252：2009" -> "CECS 252-2009"
    if ":" in raw_stripped or "：" in raw_stripped:
        candidates.append(raw_stripped.replace("：", "-").replace(":", "-"))
    # Normalize "JGJ T384-2016" -> "JGJ/T384-2016" (only when T is explicitly present)
    space_t = _SPACE_T_RE.sub(r"\1/T\2", raw_stripped)
    if space_t != raw_stripped:
        candidates.append(space_t)
        if ":" in space_t or "：" in space_t:
            candidates.append(space_t.replace("：", "-").replace(":", "-"))

    for cand in candidates:
        key = normalize_standard_key(cand)
        if key and key not in variants:
            variants.append(key)
    return variants


def _load_catalog(conn: Connection) -> CatalogIndex:
    """Load ``standards``, ``standard_edition``, and ``standard_aliases`` from DB."""
    std_rows = conn.execute(text("SELECT standard_id, code, name FROM standards")).mappings().all()
    ed_rows = conn.execute(
        text("SELECT edition_id, standard_id, pdf_path FROM standard_edition")
    ).mappings().all()
    alias_rows = conn.execute(
        text("SELECT alias, standard_id, edition_id FROM standard_aliases")
    ).mappings().all()

    standard_ids = {str(r["standard_id"]) for r in std_rows}
    edition_ids = {str(r["edition_id"]) for r in ed_rows}
    editions_with_pdf = {
        str(r["edition_id"])
        for r in ed_rows
        if r["pdf_path"] is not None and str(r["pdf_path"]).strip() != ""
    }
    edition_to_standard = {str(r["edition_id"]): str(r["standard_id"]) for r in ed_rows}

    alias_lookup: dict[str, tuple[str, str | None]] = {}

    def _put_alias(raw_key: str, std_id: str, ed_id: str | None) -> None:
        key = normalize_standard_key(raw_key)
        if not key:
            return
        existing = alias_lookup.get(key)
        # Prefer edition-specific entries over edition-less entries.
        if existing is None or (existing[1] is None and ed_id is not None):
            alias_lookup[key] = (std_id, ed_id)

    for r in std_rows:
        std_id = str(r["standard_id"])
        if r["code"]:
            _put_alias(str(r["code"]), std_id, None)
        if r["name"]:
            _put_alias(str(r["name"]), std_id, None)

    for r in ed_rows:
        ed_id = str(r["edition_id"])
        std_id = str(r["standard_id"])
        _put_alias(ed_id, std_id, ed_id)

    raw_aliases: list[tuple[str, str, str | None]] = []
    for r in alias_rows:
        alias = str(r["alias"])
        std_id = str(r["standard_id"])
        ed_id = str(r["edition_id"]) if r["edition_id"] is not None else None
        raw_aliases.append((alias, std_id, ed_id))
        _put_alias(alias, std_id, ed_id)

    raw_editions = [(str(r["edition_id"]), str(r["standard_id"])) for r in ed_rows]
    matcher = build_standard_matcher(aliases=raw_aliases, editions=raw_editions)

    return CatalogIndex(
        standard_ids=standard_ids,
        edition_ids=edition_ids,
        editions_with_pdf=editions_with_pdf,
        edition_to_standard=edition_to_standard,
        alias_lookup=alias_lookup,
        matcher=matcher,
    )


def _load_content_index(conn: Connection) -> ContentIndex:
    """Load ingested ``clauses`` and ``clause_tables`` sets for citation validation."""
    clauses_by_edition: dict[str, set[str]] = {}
    parents_by_edition: dict[str, set[str]] = {}
    section_prefixes_by_edition: dict[str, set[str]] = {}

    for ed_id, clause_no, parent_id in conn.execute(
        text("SELECT edition_id, clause_no, parent_id FROM clauses")
    ).all():
        ed = str(ed_id)
        cno = str(clause_no)
        clauses_by_edition.setdefault(ed, set()).add(cno)

        if parent_id is not None:
            pid = str(parent_id).strip()
            if pid:
                parents_by_edition.setdefault(ed, set()).add(pid)

        # Register dotted section prefixes (e.g. "4.3" and "4" for "4.3.1")
        parts = cno.split(".")
        if len(parts) >= 2:
            prefixes = section_prefixes_by_edition.setdefault(ed, set())
            for i in range(1, len(parts)):
                prefixes.add(".".join(parts[:i]))

    tables_by_edition: dict[str, set[str]] = {}
    normalized_tables_by_edition: dict[str, set[str]] = {}
    for ed_id, table_no in conn.execute(
        text("SELECT edition_id, table_no FROM clause_tables")
    ).all():
        ed = str(ed_id)
        tno = str(table_no)
        tables_by_edition.setdefault(ed, set()).add(tno)
        normalized_tables_by_edition.setdefault(ed, set()).add(_normalize_table_key(tno))

    editions_with_content = set(clauses_by_edition.keys()) | set(tables_by_edition.keys())
    return ContentIndex(
        editions_with_content=editions_with_content,
        clauses_by_edition=clauses_by_edition,
        parents_by_edition=parents_by_edition,
        section_prefixes_by_edition=section_prefixes_by_edition,
        tables_by_edition=tables_by_edition,
        normalized_tables_by_edition=normalized_tables_by_edition,
    )


def _validate_ids(
    std_id: str | None,
    ed_id: str | None,
    catalog: CatalogIndex,
) -> tuple[str | None, str | None]:
    valid_std = std_id if std_id in catalog.standard_ids else None
    valid_ed = ed_id if ed_id in catalog.edition_ids else None
    if valid_ed is not None:
        ed_std = catalog.edition_to_standard.get(valid_ed)
        if valid_std is None:
            valid_std = ed_std
        elif ed_std != valid_std:
            valid_ed = None
    return valid_std, valid_ed


def resolve_segment_with_catalog(
    raw_segment: str,
    catalog: CatalogIndex,
) -> tuple[str | None, str | None]:
    """Resolve an ``inspection_standards.raw_segment`` using DB aliases + normalize + basis_codes."""
    stripped = raw_segment.strip()
    if not stripped:
        return None, None
    cleaned_tail = _TRAILING_NOISE_RE.sub("", stripped)
    if stripped in _NOISE_SEGMENTS or cleaned_tail in _NOISE_SEGMENTS:
        return None, None

    # 1) Legacy numeric dictionary codes (basis_codes.py)
    if stripped in BASIS_CODE_MAP:
        if stripped == "9999991":
            return None, None
        return resolve_segment_with_catalog(BASIS_CODE_MAP[stripped], catalog)

    # 2) Direct full-segment canonical lookup against DB standard_aliases / editions / standards
    for cand in (
        stripped,
        cleaned_tail,
        stripped.strip("()（）【】[]〔〕"),
        cleaned_tail.strip("()（）【】[]〔〕"),
    ):
        key = normalize_standard_key(cand)
        if key in catalog.alias_lookup:
            std_id, ed_id = catalog.alias_lookup[key]
            return _validate_ids(std_id, ed_id, catalog)

    # 3) Explicit standard code token extraction (supporting ':', '：', and 'JGJ T' spacing)
    code_match = _EXTENDED_CODE_RE.search(stripped)
    code_token = code_match.group(0).strip() if code_match else None
    code_year = _extract_year_from_text(code_token) if code_token else None
    if code_token:
        for variant_key in _code_lookup_variants(code_token):
            if variant_key in catalog.alias_lookup:
                std_id, ed_id = catalog.alias_lookup[variant_key]
                return _validate_ids(std_id, ed_id, catalog)

    # 4) Title inside 《...》 or stripped bracketless name against DB aliases
    titles = _BOOK_TITLE_RE.findall(stripped)
    fallback_plain = re.sub(r"[《》()（）【】\[\]〔〕等。.\s]", "", cleaned_tail)
    db_title_std: str | None = None
    for cand in [*titles, fallback_plain]:
        key = normalize_standard_key(cand)
        if key in catalog.alias_lookup:
            std_id, ed_id = catalog.alias_lookup[key]
            # Do not attach an unseeded/mismatched year's edition_id when a code year was written
            if code_year and (ed_id is None or code_year not in ed_id):
                ed_id = None
            v_std, v_ed = _validate_ids(std_id, ed_id, catalog)
            if v_std is not None and v_ed is not None:
                return v_std, v_ed
            if v_std is not None and db_title_std is None:
                db_title_std = v_std

    # 5) Fallback to core/tracks/normalize.py candidate extraction
    norm_res = extract_standard_candidates(stripped)
    for seg in norm_res.segments:
        if seg.standard_id in catalog.standard_ids:
            ed_id = seg.edition_id if seg.edition_id in catalog.edition_ids else None
            if code_year and ed_id and code_year not in ed_id:
                ed_id = None
            return _validate_ids(seg.standard_id, ed_id, catalog)

    if db_title_std is not None:
        return db_title_std, None

    return None, None


def refresh_inspection_standards(
    conn: Connection,
    catalog: CatalogIndex,
    *,
    dry_run: bool = False,
) -> tuple[int, int, int, int, dict[str, set[str]]]:
    """Refresh historical ``inspection_standards`` rows where unmapped/missing or editionless.

    Returns ``(checked, updated, deduped, still_unmapped, simulated_editions_by_insp)``.
    ``simulated_editions_by_insp`` carries any in-memory newly resolved ``edition_id``s
    when ``dry_run=True`` so Step B sees them without DB writes.
    """
    candidates = conn.execute(
        text(
            """
            SELECT id, inspection_id, standard_id, edition_id, raw_segment, mapping_status
            FROM inspection_standards
            WHERE mapping_status IN ('unmapped', 'missing') OR edition_id IS NULL
            ORDER BY id ASC
            """
        )
    ).mappings().all()

    checked = len(candidates)
    if not candidates:
        return 0, 0, 0, 0, {}

    insp_ids = sorted({str(r["inspection_id"]) for r in candidates})
    existing_rows = conn.execute(
        text(
            """
            SELECT id, inspection_id, standard_id, edition_id, raw_segment, mapping_status
            FROM inspection_standards
            WHERE inspection_id = ANY(:insp_ids)
            ORDER BY id ASC
            """
        ),
        {"insp_ids": insp_ids},
    ).mappings().all()

    key_to_row: dict[tuple[str, str, str], dict[str, Any]] = {}
    for er in existing_rows:
        key = (str(er["inspection_id"]), str(er["standard_id"] or ""), str(er["raw_segment"]))
        key_to_row[key] = dict(er)

    updated = 0
    deduped = 0
    still_unmapped = 0
    simulated_editions: dict[str, set[str]] = {}

    for row in candidates:
        row_id = int(row["id"])
        insp_id = str(row["inspection_id"])
        old_std = str(row["standard_id"]) if row["standard_id"] is not None else None
        old_ed = str(row["edition_id"]) if row["edition_id"] is not None else None
        old_status = str(row["mapping_status"])
        raw_seg = str(row["raw_segment"])

        res_std, res_ed = resolve_segment_with_catalog(raw_seg, catalog)

        if old_std is not None:
            new_std = old_std
            if res_ed is not None and catalog.edition_to_standard.get(res_ed) == old_std:
                new_ed = res_ed
            else:
                new_ed = old_ed
        else:
            new_std = res_std
            new_ed = res_ed

        if new_std is not None and new_ed is not None:
            if catalog.edition_to_standard.get(new_ed) != new_std:
                new_ed = None

        new_status = "mapped" if new_std is not None else old_status

        if new_ed is not None:
            simulated_editions.setdefault(insp_id, set()).add(new_ed)

        if (new_std, new_ed, new_status) == (old_std, old_ed, old_status):
            if new_status != "mapped":
                still_unmapped += 1
            continue

        old_key = (insp_id, old_std or "", raw_seg)
        new_key = (insp_id, new_std or "", raw_seg)

        if new_key != old_key and new_key in key_to_row:
            # Updating standard_id would collide with uq_inspection_standards_insp_seg.
            survivor = key_to_row[new_key]
            if not dry_run:
                if survivor["edition_id"] is None and new_ed is not None:
                    conn.execute(
                        text(
                            """
                            UPDATE inspection_standards
                            SET edition_id = :ed_id, mapping_status = 'mapped'
                            WHERE id = :tid
                            """
                        ),
                        {"ed_id": new_ed, "tid": int(survivor["id"])},
                    )
                    survivor["edition_id"] = new_ed
                    survivor["mapping_status"] = "mapped"
                conn.execute(
                    text("DELETE FROM inspection_standards WHERE id = :id"),
                    {"id": row_id},
                )
            key_to_row.pop(old_key, None)
            deduped += 1
            continue

        if not dry_run:
            conn.execute(
                text(
                    """
                    UPDATE inspection_standards
                    SET standard_id = :std_id,
                        edition_id = :ed_id,
                        mapping_status = :status
                    WHERE id = :id
                    """
                ),
                {
                    "std_id": new_std,
                    "ed_id": new_ed,
                    "status": new_status,
                    "id": row_id,
                },
            )
        if old_key != new_key:
            key_to_row.pop(old_key, None)
        updated_rec = dict(row)
        updated_rec.update(
            {
                "standard_id": new_std,
                "edition_id": new_ed,
                "mapping_status": new_status,
            }
        )
        key_to_row[new_key] = updated_rec
        updated += 1

    return checked, updated, deduped, still_unmapped, simulated_editions


def _validate_citation(
    cit: ClauseCitation,
    catalog: CatalogIndex,
    content: ContentIndex,
) -> tuple[str | None, str]:
    """Validate an extracted ``ClauseCitation`` against DB editions, clauses, and tables."""
    if cit.attribution_status == "ambiguous":
        return None, "ambiguous"

    ed_id = cit.edition_id
    if cit.attribution_status == "edition_missing" or not ed_id or ed_id not in catalog.edition_ids:
        safe_ed = ed_id if (ed_id and ed_id in catalog.edition_ids) else None
        return safe_ed, "edition_missing"

    if ed_id not in catalog.editions_with_pdf:
        return ed_id, "edition_missing"

    if cit.cite_kind == "clause":
        cno = (cit.clause_no or "").strip()
        if not cno:
            return ed_id, "clause_not_in_db"
        if cno in content.clauses_by_edition.get(ed_id, ()):
            return ed_id, "matched"
        # Handle appendix-level citation such as "附录A" when appendix clauses/tables exist (e.g. "A.0.1")
        if cno.startswith("附录") and len(cno) == 3 and cno[2].isalpha():
            app_letter = cno[2].upper()
            if any(
                existing.startswith(f"{app_letter}.")
                for existing in content.clauses_by_edition.get(ed_id, ())
            ) or any(
                existing.startswith((f"{app_letter}.", app_letter))
                for existing in content.tables_by_edition.get(ed_id, ())
            ):
                return ed_id, "matched"
        return ed_id, "clause_not_in_db"

    if cit.cite_kind == "section":
        sec = (cit.clause_no or "").strip()
        if not sec:
            return ed_id, "clause_not_in_db"
        if (
            sec in content.clauses_by_edition.get(ed_id, ())
            or sec in content.parents_by_edition.get(ed_id, ())
            or sec in content.section_prefixes_by_edition.get(ed_id, ())
        ):
            return ed_id, "matched"
        return ed_id, "clause_not_in_db"

    if cit.cite_kind == "table":
        tno = (cit.table_no or "").strip()
        if not tno:
            return ed_id, "clause_not_in_db"
        if (
            tno in content.tables_by_edition.get(ed_id, ())
            or _normalize_table_key(tno) in content.normalized_tables_by_edition.get(ed_id, ())
        ):
            return ed_id, "matched"
        return ed_id, "clause_not_in_db"

    return ed_id, "clause_not_in_db"


def _load_bound_editions(
    conn: Connection,
    simulated_editions: dict[str, set[str]] | None = None,
) -> dict[str, list[str]]:
    bound: dict[str, set[str]] = {}
    for insp_id, ed_id in conn.execute(
        text(
            """
            SELECT DISTINCT inspection_id, edition_id
            FROM inspection_standards
            WHERE edition_id IS NOT NULL
            """
        )
    ).all():
        bound.setdefault(str(insp_id), set()).add(str(ed_id))

    if simulated_editions:
        for insp_id, eds in simulated_editions.items():
            bound.setdefault(insp_id, set()).update(eds)

    return {insp_id: sorted(eds) for insp_id, eds in bound.items()}


def _extract_target_column_texts(
    payload: Any,
    damage_desc: str | None,
) -> list[tuple[str, str]]:
    """Extract non-empty texts for the 4 target business columns from ``raw_rows.payload``."""
    acc = PayloadAccessor(payload if isinstance(payload, list) else [])
    out: list[tuple[str, str]] = []
    for header, col_letter in TARGET_COLUMNS:
        raw_val = acc.get_field(header=header, col_letter=col_letter)
        cleaned = _clean_text(raw_val)
        if cleaned is None and header == "鉴定结论-现场检查检测情况及主要损坏":
            cleaned = _clean_text(damage_desc)
        if cleaned is not None:
            out.append((header, cleaned))
    return out


def _upsert_citations_batch(
    conn: Connection,
    rows: Sequence[dict[str, Any]],
    *,
    chunk_size: int = 1000,
) -> int:
    if not rows:
        return 0
    stmt = text(
        """
        INSERT INTO inspection_clause_citations (
            inspection_id, source_column, edition_id, clause_no, table_no,
            cite_kind, raw_snippet, match_status, extractor_version
        )
        VALUES (
            :inspection_id, :source_column, :edition_id, :clause_no, :table_no,
            :cite_kind, :raw_snippet, :match_status, :extractor_version
        )
        ON CONFLICT ON CONSTRAINT uq_icc_dedupe DO UPDATE SET
            match_status = EXCLUDED.match_status,
            extractor_version = EXCLUDED.extractor_version
        """
    )
    total = 0
    for start in range(0, len(rows), max(1, chunk_size)):
        batch = rows[start : start + max(1, chunk_size)]
        conn.execute(stmt, batch)
        total += len(batch)
    return total


def _reconcile_citations_batch(
    conn: Connection,
    scanned_insp_ids: Sequence[str],
    desired_by_key: dict[tuple[Any, ...], dict[str, Any]],
    *,
    chunk_size: int = 1000,
) -> tuple[int, int]:
    """Idempotently upsert changed/new citations and delete stale ones for scanned inspections."""
    if not scanned_insp_ids:
        return 0, 0

    existing_rows = conn.execute(
        text(
            """
            SELECT id, inspection_id, source_column, edition_id, clause_no, table_no,
                   cite_kind, raw_snippet, match_status, extractor_version
            FROM inspection_clause_citations
            WHERE inspection_id = ANY(:insp_ids)
            """
        ),
        {"insp_ids": list(scanned_insp_ids)},
    ).mappings().all()

    existing_by_key: dict[tuple[Any, ...], tuple[int, str, str]] = {}
    for r in existing_rows:
        key = (
            str(r["inspection_id"]),
            str(r["source_column"]),
            str(r["edition_id"]) if r["edition_id"] is not None else None,
            str(r["clause_no"]) if r["clause_no"] is not None else None,
            str(r["table_no"]) if r["table_no"] is not None else None,
            str(r["cite_kind"]),
            str(r["raw_snippet"]),
        )
        existing_by_key[key] = (
            int(r["id"]),
            str(r["match_status"]),
            str(r["extractor_version"]),
        )

    stale_ids = [row_id for key, (row_id, _, _) in existing_by_key.items() if key not in desired_by_key]
    rows_to_upsert = [
        row
        for key, row in desired_by_key.items()
        if key not in existing_by_key
        or existing_by_key[key][1:] != (row["match_status"], row["extractor_version"])
    ]

    deleted = 0
    for start in range(0, len(stale_ids), max(1, chunk_size)):
        id_batch = stale_ids[start : start + max(1, chunk_size)]
        conn.execute(
            text("DELETE FROM inspection_clause_citations WHERE id = ANY(:ids)"),
            {"ids": id_batch},
        )
        deleted += len(id_batch)

    upserted = _upsert_citations_batch(conn, rows_to_upsert, chunk_size=chunk_size)
    return upserted, deleted


def run_backlink(
    *,
    dry_run: bool = False,
    database_url: str | None = None,
    engine: Engine | None = None,
    extractor_version: str = DEFAULT_EXTRACTOR_VERSION,
) -> BacklinkResult:
    """Execute Step A (alias backfill) and Step B (citation extraction + DB validation)."""
    ver = extractor_version.strip()
    if not ver:
        raise ValueError("extractor_version must not be empty")

    db_engine = engine or get_engine(database_url)
    with db_engine.begin() as conn:
        catalog = _load_catalog(conn)
        checked, updated, deduped, still_unmapped, simulated_editions = refresh_inspection_standards(
            conn, catalog, dry_run=dry_run
        )

        content = _load_content_index(conn)
        bound_by_insp = _load_bound_editions(
            conn,
            simulated_editions=simulated_editions if dry_run else None,
        )

        insp_rows = conn.execute(
            text(
                """
                SELECT i.inspection_id, i.damage_desc, r.payload
                FROM inspections i
                LEFT JOIN raw_rows r ON r.raw_id = i.raw_id
                ORDER BY i.inspection_id ASC
                """
            )
        ).mappings().all()

        deduped_citations: dict[tuple[Any, ...], dict[str, Any]] = {}
        raw_extracted_count = 0

        for row in insp_rows:
            insp_id = str(row["inspection_id"])
            bound = bound_by_insp.get(insp_id, ())
            col_texts = _extract_target_column_texts(row["payload"], row["damage_desc"])
            for col_header, col_text in col_texts:
                cits = extract_clause_citations(
                    col_text,
                    matcher=catalog.matcher,
                    bound_edition_ids=bound,
                    deduplicate=True,
                )
                for cit in cits:
                    raw_extracted_count += 1
                    ed_id, match_status = _validate_citation(cit, catalog, content)
                    dedupe_key = (
                        insp_id,
                        col_header,
                        ed_id,
                        cit.clause_no,
                        cit.table_no,
                        cit.cite_kind,
                        cit.raw_snippet,
                    )
                    if dedupe_key in deduped_citations:
                        continue
                    deduped_citations[dedupe_key] = {
                        "inspection_id": insp_id,
                        "source_column": col_header,
                        "edition_id": ed_id,
                        "clause_no": cit.clause_no,
                        "table_no": cit.table_no,
                        "cite_kind": cit.cite_kind,
                        "raw_snippet": cit.raw_snippet,
                        "match_status": match_status,
                        "extractor_version": ver,
                    }

        rows_to_write = list(deduped_citations.values())
        status_counts: Counter[str] = Counter(r["match_status"] for r in rows_to_write)
        if dry_run:
            upserted, deleted = 0, 0
        else:
            scanned_insp_ids = [str(r["inspection_id"]) for r in insp_rows]
            upserted, deleted = _reconcile_citations_batch(
                conn, scanned_insp_ids, deduped_citations
            )

    return BacklinkResult(
        dry_run=dry_run,
        extractor_version=ver,
        inspections_scanned=len(insp_rows),
        standards_rows_checked=checked,
        standards_rows_updated=updated,
        standards_rows_deduped=deduped,
        standards_rows_still_unmapped=still_unmapped,
        citations_extracted=raw_extracted_count,
        citations_upserted=upserted,
        citations_deleted=deleted,
        match_status_counts=dict(sorted(status_counts.items())),
    )


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m pipeline.ingest.backlink_citations",
        description="Refresh historical inspection_standards aliases and backlink clause citations.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Compute Step A/B counts without mutating Postgres.",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="Override DATABASE_URL (defaults to .env / env configuration).",
    )
    parser.add_argument(
        "--extractor-version",
        default=DEFAULT_EXTRACTOR_VERSION,
        help=f"Extractor version tag stored in inspection_clause_citations (default: {DEFAULT_EXTRACTOR_VERSION}).",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    res = run_backlink(
        dry_run=args.dry_run,
        database_url=args.database_url,
        extractor_version=args.extractor_version,
    )
    print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

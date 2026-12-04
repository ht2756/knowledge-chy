"""M2.3 standards chunking and vector ingest.

Standalone from ``pipeline/wave03_store.py``: this module never relaxes the
case-side ``_CLAUSES`` verification filter and never writes a
``published_timeline_snapshot`` row. It creates its own ``import_batch`` ->
``governance_publish`` -> ``wave03_index`` chain so the case baseline active
publish (``wave01-v1``) is untouched.

CLI::

    python -m pipeline.standards_chunk_ingest --publish-tag wave02-standards-v1
    python -m pipeline.standards_chunk_ingest --editions "GB 50009-2012,GB 50011-2010" --dry-run

Every vector comes from :class:`core.retrieval.embedding_client.CachedEmbeddingService`
against the configured local TEI endpoint. Any service failure aborts the run;
there is no fallback, skipped clause, or zero vector.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import time
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from app.config import get_settings
from app.db import get_engine
from core.retrieval.embedding_client import (
    CachedEmbeddingService,
    EmbeddingClient,
    _content_sha256,
)

SLICE_RULES_VERSION = "standards-slice-v2.2"
TARGET_CHARS = 850
HARD_MAX_CHARS = 900
OVERLAP_CHARS = 100
TABLE_TARGET_CHARS = 800
EXPECTED_DIM = 1024
DEFAULT_NAMESPACE = "standards_wave02"
DEFAULT_MAPPING_VERSION = "v2.2"
SOURCE_FILE = "postgres:clauses+clause_tables"


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class EditionMeta:
    edition_id: str
    standard_name: str
    status: str


@dataclass(frozen=True)
class SourceClause:
    edition_id: str
    clause_id: str
    clause_no: str
    parent_id: str | None
    text_part: str
    text: str
    page_from: int | None
    page_to: int | None
    edition_status: str
    standard_name: str


@dataclass(frozen=True)
class SourceTable:
    edition_id: str
    table_id: str
    clause_id: str | None
    parent_clause_no: str | None
    table_no: str
    title: str | None
    text_part: str
    page_from: int | None
    page_to: int | None
    headers: list[list[Any]]
    rows: list[list[Any]]
    footnotes: list[Any]
    markdown: str
    edition_status: str
    standard_name: str


@dataclass(frozen=True)
class PlannedChunk:
    source_id: str
    view: str
    fragment_no: int
    content: str
    locator: dict[str, Any]
    clause_id: str | None
    clause_no: str | None
    parent_id: str | None
    text_part: str


@dataclass
class EditionPlan:
    edition: EditionMeta
    clauses: list[SourceClause]
    tables: list[SourceTable]
    chunks: list[PlannedChunk]


# --------------------------------------------------------------------------- #
# Chunking
# --------------------------------------------------------------------------- #

def _render_row(cells: Sequence[Any], width: int | None = None) -> str:
    rendered = [
        str(cell).replace("\n", " ").replace("|", "\\|").strip()
        for cell in cells
    ]
    if width is not None and len(rendered) < width:
        rendered.extend([""] * (width - len(rendered)))
    return "| " + " | ".join(rendered) + " |"


def _separator(width: int) -> str:
    return "| " + " | ".join(["---"] * max(1, width)) + " |"


def _split_units(body: str) -> list[str]:
    """Split after Chinese sentence/clause boundaries, keeping the delimiter."""
    units: list[str] = []
    buffer: list[str] = []
    for char in body:
        buffer.append(char)
        if char in "。；\n":
            units.append("".join(buffer))
            buffer = []
    if buffer:
        units.append("".join(buffer))
    return units


def _hard_split(value: str, limit: int) -> list[str]:
    if limit <= 0:
        raise ValueError("chunk budget must be positive")
    return [value[start:start + limit] for start in range(0, len(value), limit)] or [""]


def _pack_clause(prefix: str, body: str) -> list[str]:
    rendered = f"{prefix} {body}"
    if len(rendered) <= TARGET_CHARS:
        return [rendered]
    budget = HARD_MAX_CHARS - len(prefix) - 1
    if budget <= 50:
        raise ValueError(f"prefix too long for chunk budget: {len(prefix)} chars")
    units: list[str] = []
    for unit in _split_units(body):
        units.extend([unit] if len(unit) <= budget else _hard_split(unit, budget))

    chunks: list[str] = []
    current: list[str] = []
    pending_overlap = ""

    def start(unit: str) -> None:
        nonlocal current, pending_overlap
        lead = pending_overlap
        if lead and len(prefix) + 1 + len(lead) + len(unit) > HARD_MAX_CHARS:
            lead = ""
        if len(prefix) + 1 + len(lead) + len(unit) > HARD_MAX_CHARS:
            raise ValueError(f"unit exceeds hard max after prefix: {len(unit)} chars")
        current = [lead, unit] if lead else [unit]
        pending_overlap = ""

    for unit in units:
        if not current:
            start(unit)
            continue
        if len(prefix) + 1 + sum(len(part) for part in current) + len(unit) > TARGET_CHARS:
            joined = "".join(current)
            chunks.append(f"{prefix} {joined}")
            pending_overlap = joined[-OVERLAP_CHARS:] if len(joined) > OVERLAP_CHARS else ""
            current = []
            start(unit)
        else:
            current.append(unit)
    if current:
        chunks.append(f"{prefix} {''.join(current)}")
    for chunk in chunks:
        if len(chunk) > HARD_MAX_CHARS:
            raise ValueError(f"clause chunk exceeds {HARD_MAX_CHARS} chars: {len(chunk)}")
    return chunks


def slice_clause(edition_id: str, standard_name: str, clause_no: str, body: str) -> list[str]:
    """Split one clause into prefixed chunks, target 850 / hard 900 chars."""
    body = (body or "").strip()
    if not body:
        raise ValueError("clause text is empty")
    prefix = f"[{edition_id} {standard_name}] 条文 {clause_no}".strip()
    return _pack_clause(prefix, body)


def _table_header_block(table: SourceTable) -> tuple[str, list[str], int]:
    """Return the repeated block, oversized-header lines, and the column width.

    OCR occasionally collapses a whole table into one header cell. A repeated
    header larger than the hard chunk budget is impossible to satisfy, so in
    that case every chunk gets a compact table marker and the original header
    lines become data rows, preserving every character exactly once.
    """
    header_rows = [row for row in table.headers if isinstance(row, list) and row]
    if header_rows:
        width = max(len(row) for row in header_rows)
        lines = [_render_row(row, width) for row in header_rows]
    else:
        width = 1
        lines = [f"| 表 {table.table_no} |"]
    block = "\n".join(lines + [_separator(width)])
    # _pack_table needs at least 51 data chars; leave enough room when the
    # header block itself is at or beyond that boundary (849-850 chars).
    if len(_table_prefix(table)) + 1 + len(block) >= HARD_MAX_CHARS - 51:
        compact = f"{_render_row([f'表 {table.table_no}'], 1)}\n{_separator(1)}"
        return compact, lines, width
    return block, [], width


def _table_prefix(table: SourceTable) -> str:
    parent = table.parent_clause_no or "无"
    title = f" {table.title.strip()}" if table.title and table.title.strip() else ""
    return f"[{table.edition_id} {table.standard_name}] 表 {table.table_no}{title}（关联条文 {parent}）"


def _pack_table(table: SourceTable) -> list[str]:
    prefix = _table_prefix(table)
    header_block, oversized_header_lines, width = _table_header_block(table)
    base = f"{prefix}\n{header_block}"
    hard_data = HARD_MAX_CHARS - len(base) - 1
    if hard_data <= 50:
        raise ValueError(f"table {table.table_id}: header block leaves no data budget")
    target_data = min(TABLE_TARGET_CHARS, hard_data)

    data_lines: list[str] = []
    for line in oversized_header_lines:
        data_lines.extend([line] if len(line) <= hard_data else _hard_split(line, hard_data))
    for row in table.rows:
        line = _render_row(row if isinstance(row, list) else [row], width)
        data_lines.extend([line] if len(line) <= hard_data else _hard_split(line, hard_data))

    chunks: list[str] = []
    current: list[str] = []

    def flush() -> None:
        nonlocal current
        if not current:
            return
        chunks.append(base + "\n" + "\n".join(current))
        current = []

    for line in data_lines:
        size = sum(len(part) + 1 for part in current)
        if current and size + len(line) > target_data:
            flush()
        current.append(line)
    if current:
        flush()
    if not chunks:
        chunks.append(base)

    footnote_lines: list[str] = []
    for note in table.footnotes:
        rendered = str(note).strip() if note is not None else ""
        if not rendered:
            continue
        if not rendered.startswith("注"):
            rendered = f"注：{rendered}"
        footnote_lines.extend(
            [rendered] if len(rendered) <= hard_data else _hard_split(rendered, hard_data)
        )
    for line in footnote_lines:
        if len(chunks[-1]) + 1 + len(line) <= HARD_MAX_CHARS:
            chunks[-1] = chunks[-1] + "\n" + line
        else:
            chunks.append(base + "\n" + line)
    for chunk in chunks:
        if len(chunk) > HARD_MAX_CHARS:
            raise ValueError(f"table chunk exceeds {HARD_MAX_CHARS} chars: {len(chunk)}")
    return chunks


def _clause_source_id(clause: SourceClause) -> str:
    return json.dumps([clause.edition_id, clause.clause_id], separators=(",", ":"),
                      ensure_ascii=False)


def _table_source_id(table: SourceTable) -> str:
    return json.dumps([table.edition_id, table.table_id], separators=(",", ":"),
                      ensure_ascii=False)


def plan_edition(edition: EditionMeta, clauses: Sequence[SourceClause],
                 tables: Sequence[SourceTable]) -> EditionPlan:
    chunks: list[PlannedChunk] = []
    for clause in clauses:
        pieces = slice_clause(clause.edition_id, clause.standard_name,
                              clause.clause_no, clause.text)
        total = len(pieces)
        source_id = _clause_source_id(clause)
        for index, content in enumerate(pieces):
            chunks.append(PlannedChunk(
                source_id=source_id,
                view="clause",
                fragment_no=index,
                content=content,
                locator={
                    "source_type": "clause",
                    "edition_id": clause.edition_id,
                    "clause_id": clause.clause_id,
                    "clause_no": clause.clause_no,
                    "parent_id": clause.parent_id,
                    "text_part": clause.text_part,
                    "page_from": clause.page_from,
                    "page_to": clause.page_to,
                    "chunk_index": index,
                    "chunk_total": total,
                    "edition_status": clause.edition_status,
                },
                clause_id=clause.clause_id,
                clause_no=clause.clause_no,
                parent_id=clause.parent_id,
                text_part=clause.text_part,
            ))

    for table in tables:
        pieces = _pack_table(table)
        total = len(pieces)
        source_id = _table_source_id(table)
        for index, content in enumerate(pieces):
            chunks.append(PlannedChunk(
                source_id=source_id,
                view="table",
                fragment_no=index,
                content=content,
                locator={
                    "source_type": "table",
                    "edition_id": table.edition_id,
                    "table_id": table.table_id,
                    "table_no": table.table_no,
                    "title": table.title,
                    "parent_clause_no": table.parent_clause_no,
                    "clause_id": table.clause_id,
                    "text_part": table.text_part,
                    "page_from": table.page_from,
                    "page_to": table.page_to,
                    "chunk_index": index,
                    "chunk_total": total,
                    "edition_status": table.edition_status,
                },
                clause_id=table.clause_id,
                clause_no=table.parent_clause_no,
                parent_id=None,
                text_part=table.text_part,
            ))
    return EditionPlan(edition=edition, clauses=list(clauses), tables=list(tables),
                       chunks=chunks)


# --------------------------------------------------------------------------- #
# Deterministic fingerprints
# --------------------------------------------------------------------------- #

def _digest_part(hasher: "hashlib._Hash", value: str) -> None:
    hasher.update(value.encode("utf-8"))
    hasher.update(b"\x00")


def corpus_fingerprint(clauses: Iterable[SourceClause], tables: Iterable[SourceTable]) -> str:
    """SHA-256 over sorted raw clause/table identity and raw text digests."""
    hasher = hashlib.sha256()
    for clause in sorted(clauses, key=lambda row: (row.edition_id, row.clause_id)):
        hasher.update(b"clause\x00")
        _digest_part(hasher, clause.edition_id)
        _digest_part(hasher, clause.clause_id)
        _digest_part(hasher, clause.text_part)
        _digest_part(hasher, hashlib.sha256(clause.text.encode("utf-8")).hexdigest())
    for table in sorted(tables, key=lambda row: (row.edition_id, row.table_id)):
        raw = table.markdown + "\x00" + json.dumps(
            table.footnotes, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        )
        hasher.update(b"table\x00")
        _digest_part(hasher, table.edition_id)
        _digest_part(hasher, table.table_id)
        _digest_part(hasher, table.text_part)
        _digest_part(hasher, hashlib.sha256(raw.encode("utf-8")).hexdigest())
    return hasher.hexdigest()


def manifest_fingerprint(chunks: Iterable[PlannedChunk]) -> str:
    """SHA-256 over slice rules, parameters and the final chunk identities."""
    hasher = hashlib.sha256()
    _digest_part(hasher, SLICE_RULES_VERSION)
    _digest_part(hasher, f"{TARGET_CHARS}/{HARD_MAX_CHARS}/{OVERLAP_CHARS}/{TABLE_TARGET_CHARS}")
    for chunk in sorted(chunks, key=lambda row: (row.source_id, row.view, row.fragment_no)):
        _digest_part(hasher, chunk.source_id)
        _digest_part(hasher, chunk.view)
        _digest_part(hasher, str(chunk.fragment_no))
        _digest_part(hasher, _content_sha256(chunk.content))
    return hasher.hexdigest()


def build_fingerprints(model_sha256: str, clause_fp: str, manifest_fp: str) -> dict[str, str]:
    if re.fullmatch(r"[0-9a-f]{64}", model_sha256) is None:
        raise ValueError("model_sha256 must be 64 lowercase hex characters")
    fingerprints = {
        # The case-side extractor/dictionary are not involved in standards
        # ingest. v2.2 requires deterministic empty-set constants here instead
        # of inheriting anything from wave01-v1.
        "extractor": hashlib.sha256(b"empty:extractor").hexdigest(),
        "dictionary": hashlib.sha256(b"empty:dictionary").hexdigest(),
        "clauses": clause_fp,
        "model": model_sha256,
        "manifest": manifest_fp,
    }
    for key, value in fingerprints.items():
        if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
            raise ValueError(f"fingerprint {key!r} must be 64 lowercase hex characters")
    return fingerprints


# --------------------------------------------------------------------------- #
# Database reads
# --------------------------------------------------------------------------- #

def available_editions(conn: Connection) -> list[str]:
    return [str(value) for value in conn.execute(text(
        """SELECT edition_id FROM (
               SELECT edition_id FROM clauses
               UNION
               SELECT edition_id FROM clause_tables
           ) scoped ORDER BY edition_id"""
    )).scalars()]


def load_corpus(conn: Connection, editions: Sequence[str]) -> tuple[
        list[EditionMeta], list[SourceClause], list[SourceTable]]:
    if not editions:
        raise ValueError("no editions selected")
    scope = sorted(set(editions))
    known = set(available_editions(conn))
    unknown = sorted(set(scope) - known)
    if unknown:
        raise ValueError(f"unknown editions: {', '.join(unknown)}")

    meta_rows = conn.execute(text(
        """SELECT e.edition_id, s.name, e.status
           FROM standard_edition e JOIN standards s ON s.standard_id = e.standard_id
           WHERE e.edition_id = ANY(CAST(:editions AS text[]))
           ORDER BY e.edition_id"""
    ), {"editions": scope}).mappings().all()
    metas = [EditionMeta(edition_id=row["edition_id"], standard_name=row["name"],
                         status=row["status"]) for row in meta_rows]
    if len(metas) != len(scope):
        raise ValueError("edition metadata is incomplete")

    clause_rows = conn.execute(text(
        """SELECT c.edition_id, c.clause_id, c.clause_no, c.parent_id, c.text_part,
                  c.text, c.page_from, c.page_to,
                  e.status AS edition_status, s.name AS standard_name
           FROM clauses c
           JOIN standard_edition e ON e.edition_id = c.edition_id
           JOIN standards s ON s.standard_id = e.standard_id
           WHERE c.edition_id = ANY(CAST(:editions AS text[]))
           ORDER BY c.edition_id, c.clause_id"""
    ), {"editions": scope}).mappings().all()
    clauses = [SourceClause(
        edition_id=row["edition_id"], clause_id=row["clause_id"], clause_no=row["clause_no"],
        parent_id=row["parent_id"], text_part=row["text_part"], text=row["text"],
        page_from=row["page_from"], page_to=row["page_to"],
        edition_status=row["edition_status"], standard_name=row["standard_name"],
    ) for row in clause_rows]

    table_rows = conn.execute(text(
        """SELECT t.edition_id, t.table_id, t.clause_id, t.parent_clause_no, t.table_no,
                  t.title, t.text_part, t.page_from, t.page_to, t.headers_json,
                  t.rows_json, t.footnotes, t.markdown,
                  e.status AS edition_status, s.name AS standard_name
           FROM clause_tables t
           JOIN standard_edition e ON e.edition_id = t.edition_id
           JOIN standards s ON s.standard_id = e.standard_id
           WHERE t.edition_id = ANY(CAST(:editions AS text[]))
           ORDER BY t.edition_id, t.table_id"""
    ), {"editions": scope}).mappings().all()
    tables = [SourceTable(
        edition_id=row["edition_id"], table_id=row["table_id"], clause_id=row["clause_id"],
        parent_clause_no=row["parent_clause_no"], table_no=row["table_no"],
        title=row["title"], text_part=row["text_part"],
        page_from=row["page_from"], page_to=row["page_to"],
        headers=row["headers_json"] or [], rows=row["rows_json"] or [],
        footnotes=row["footnotes"] or [], markdown=row["markdown"],
        edition_status=row["edition_status"], standard_name=row["standard_name"],
    ) for row in table_rows]
    return metas, clauses, tables


def build_plans(metas: Sequence[EditionMeta], clauses: Sequence[SourceClause],
                tables: Sequence[SourceTable]) -> list[EditionPlan]:
    by_edition_clauses: dict[str, list[SourceClause]] = {meta.edition_id: [] for meta in metas}
    by_edition_tables: dict[str, list[SourceTable]] = {meta.edition_id: [] for meta in metas}
    for clause in clauses:
        by_edition_clauses.setdefault(clause.edition_id, []).append(clause)
    for table in tables:
        by_edition_tables.setdefault(table.edition_id, []).append(table)
    return [plan_edition(meta, by_edition_clauses.get(meta.edition_id, []),
                         by_edition_tables.get(meta.edition_id, []))
            for meta in metas]


# --------------------------------------------------------------------------- #
# Database writes
# --------------------------------------------------------------------------- #

def ensure_import_batch(conn: Connection, corpus_sha256: str, row_count: int,
                        source_size: int) -> int:
    args = {
        "source_file": SOURCE_FILE,
        "source_namespace": DEFAULT_NAMESPACE,
        "source_sha256": corpus_sha256,
        "source_size": source_size,
        "row_count": row_count,
        "mapping_version": DEFAULT_MAPPING_VERSION,
    }
    existing = conn.execute(text(
        """SELECT batch_id FROM import_batch
           WHERE source_namespace=:source_namespace AND source_sha256=:source_sha256
             AND COALESCE(mapping_version,'')=COALESCE(:mapping_version,'')"""
    ), args).scalar_one_or_none()
    if existing is not None:
        conn.execute(text(
            """UPDATE import_batch SET status='governed', governed_at=now(),
                   source_size=:source_size, row_count=:row_count
               WHERE batch_id=:batch_id"""
        ), {**args, "batch_id": existing})
        return int(existing)
    return int(conn.execute(text(
        """INSERT INTO import_batch
               (source_file, source_namespace, source_sha256, source_size, row_count,
                mapping_version, status, imported_by, governed_at)
           VALUES (:source_file, :source_namespace, :source_sha256, :source_size, :row_count,
                   :mapping_version, 'governed', 'standards_chunk_ingest', now())
           RETURNING batch_id"""
    ), args).scalar_one())


def ensure_publish(conn: Connection, batch_id: int, stats: dict[str, Any] | None = None) -> int:
    existing = conn.execute(text(
        """SELECT publish_id FROM governance_publish
           WHERE batch_id=:batch_id AND status='published'"""
    ), {"batch_id": batch_id}).scalar_one_or_none()
    if existing is not None:
        return int(existing)
    return int(conn.execute(text(
        """INSERT INTO governance_publish (batch_id, mapping_version, status, stats)
           VALUES (:batch_id, :mapping_version, 'published', CAST(:stats AS jsonb))
           RETURNING publish_id"""
    ), {
        "batch_id": batch_id,
        "mapping_version": DEFAULT_MAPPING_VERSION,
        "stats": json.dumps(stats or {}, ensure_ascii=False),
    }).scalar_one())


def ensure_index(conn: Connection, index_version: str, publish_id: int, model: str,
                 fingerprints: dict[str, str]) -> tuple[str, dict[str, Any]]:
    row = conn.execute(text(
        """SELECT status, publish_id, model, fingerprints FROM wave03_index
           WHERE index_version=:v FOR UPDATE"""
    ), {"v": index_version}).mappings().one_or_none()
    if row is None:
        conn.execute(text(
            """INSERT INTO wave03_index (index_version, publish_id, model, fingerprints, status)
               VALUES (:v, :p, :m, CAST(:f AS jsonb), 'draft')"""
        ), {"v": index_version, "p": publish_id, "m": model,
            "f": json.dumps(fingerprints, sort_keys=True)})
        return "draft", dict(fingerprints)
    if row["status"] == "retired":
        raise ValueError("cannot ingest into retired index_version")
    if int(row["publish_id"]) != int(publish_id) or row["model"] != model:
        raise ValueError("index_version already bound to a different publish/model")
    existing = row["fingerprints"] or {}
    for key, value in fingerprints.items():
        if existing.get(key) != value:
            raise ValueError("index_version already bound to different fingerprints")
    return str(row["status"]), dict(existing)


def mark_index_ready(conn: Connection, index_version: str) -> None:
    conn.execute(text(
        "UPDATE wave03_index SET status='ready' WHERE index_version=:v"
    ), {"v": index_version})


def update_publish_stats(conn: Connection, publish_id: int, stats: dict[str, Any]) -> None:
    conn.execute(text(
        "UPDATE governance_publish SET stats=CAST(:stats AS jsonb) WHERE publish_id=:p"
    ), {"p": publish_id, "stats": json.dumps(stats, ensure_ascii=False)})


def _halfvec_type(conn: Connection) -> str:
    value = conn.scalar(text(
        """SELECT format('%I.halfvec(%s)', n.nspname, :dim)
           FROM pg_catalog.pg_extension e
           JOIN pg_catalog.pg_namespace n ON n.oid=e.extnamespace
           WHERE e.extname='vector'"""
    ), {"dim": EXPECTED_DIM})
    if not isinstance(value, str) or not value:
        raise ValueError("pgvector extension is missing")
    return value


def _validate_vector(vector: Sequence[float]) -> list[float]:
    if len(vector) != EXPECTED_DIM:
        raise ValueError(f"embedding dimension {len(vector)} != {EXPECTED_DIM}")
    values = []
    for item in vector:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item):
            raise ValueError("embedding contains a non-finite value")
        values.append(float(item))
    norm = math.hypot(*values)
    if not math.isfinite(norm) or norm == 0.0:
        raise ValueError("embedding vector has zero or non-finite norm")
    return values


def _insert_chunk(conn: Connection, index_version: str, publish_id: int,
                  chunk: PlannedChunk) -> int:
    content_sha = _content_sha256(chunk.content)
    inserted = conn.execute(text(
        """INSERT INTO kb_chunk
               (index_version, publish_id, corpus, source_id, view, fragment_no,
                edition_id, clause_id, clause_no, parent_id, text_part, citable,
                content, content_sha256, locator)
           VALUES (:index_version, :publish_id, 'standard', :source_id, :view, :fragment_no,
                   :edition_id, :clause_id, :clause_no, :parent_id, :text_part, false,
                   :content, :content_sha256, CAST(:locator AS jsonb))
           ON CONFLICT (index_version, corpus, source_id, view, fragment_no) DO NOTHING
           RETURNING chunk_id"""
    ), {
        "index_version": index_version,
        "publish_id": publish_id,
        "source_id": chunk.source_id,
        "view": chunk.view,
        "fragment_no": chunk.fragment_no,
        "edition_id": chunk.locator["edition_id"],
        "clause_id": chunk.clause_id,
        "clause_no": chunk.clause_no,
        "parent_id": chunk.parent_id,
        "text_part": chunk.text_part,
        "content": chunk.content,
        "content_sha256": content_sha,
        "locator": json.dumps(chunk.locator, ensure_ascii=False),
    }).scalar_one_or_none()
    if inserted is not None:
        return int(inserted)
    existing = conn.execute(text(
        """SELECT chunk_id, content_sha256, locator, clause_id, clause_no,
                  parent_id, text_part
           FROM kb_chunk
           WHERE index_version=:index_version AND corpus='standard'
             AND source_id=:source_id AND view=:view AND fragment_no=:fragment_no"""
    ), {
        "index_version": index_version,
        "source_id": chunk.source_id,
        "view": chunk.view,
        "fragment_no": chunk.fragment_no,
    }).mappings().one_or_none()
    if existing is None:
        raise ValueError("chunk conflict but existing row not found")
    if existing["content_sha256"] != content_sha:
        raise ValueError("kb_chunk identity already bound to different content")
    if (existing["locator"] != chunk.locator
            or existing["clause_id"] != chunk.clause_id
            or existing["clause_no"] != chunk.clause_no
            or existing["parent_id"] != chunk.parent_id
            or existing["text_part"] != chunk.text_part):
        raise ValueError("kb_chunk identity already bound to different metadata")
    return int(existing["chunk_id"])


def write_edition(conn: Connection, index_version: str, publish_id: int, model: str,
                  chunks: Sequence[PlannedChunk],
                  vectors: Sequence[Sequence[float]]) -> tuple[int, int]:
    """Idempotently write one edition's chunks and vectors; returns (chunks, vectors)."""
    if len(chunks) != len(vectors):
        raise ValueError("chunk/vector count mismatch")
    halfvec = _halfvec_type(conn)
    written_chunks = 0
    written_vectors = 0
    for chunk, vector in zip(chunks, vectors, strict=True):
        values = _validate_vector(vector)
        chunk_id = _insert_chunk(conn, index_version, publish_id, chunk)
        written_chunks += 1
        inserted = conn.execute(text(
            f"""INSERT INTO kb_embedding (chunk_id, corpus, model, emb)
                VALUES (:chunk_id, 'standard', :model, CAST(:emb AS {halfvec}))
                ON CONFLICT (chunk_id, model) DO NOTHING
                RETURNING chunk_id"""
        ), {
            "chunk_id": chunk_id,
            "model": model,
            "emb": json.dumps(values, allow_nan=False),
        }).scalar_one_or_none()
        if inserted is not None:
            written_vectors += 1
    return written_chunks, written_vectors


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #

def run(engine: Engine, *, publish_tag: str, editions: Sequence[str] | None,
        dry_run: bool, batch_size: int, base_url: str | None = None,
        timeout: float | None = None) -> dict[str, Any]:
    settings = get_settings()
    if settings.embed_expected_dim != EXPECTED_DIM:
        raise ValueError(
            f"EMBED_EXPECTED_DIM must be {EXPECTED_DIM} to match halfvec({EXPECTED_DIM})"
        )
    started = time.perf_counter()
    with engine.connect() as conn:
        available = available_editions(conn)
        scope = list(editions) if editions else list(available)
        full_scope = set(scope) == set(available)
        metas, clauses, tables = load_corpus(conn, scope)
    plans = build_plans(metas, clauses, tables)
    all_chunks = [chunk for plan in plans for chunk in plan.chunks]
    clause_fp = corpus_fingerprint(clauses, tables)
    manifest_fp = manifest_fingerprint(all_chunks)
    summary = {
        "publish_tag": publish_tag,
        "editions": len(metas),
        "clauses": len(clauses),
        "tables": len(tables),
        "chunks": len(all_chunks),
        "max_chunk_chars": max((len(chunk.content) for chunk in all_chunks), default=0),
        "corpus_sha256": clause_fp,
        "manifest_sha256": manifest_fp,
        "dry_run": bool(dry_run),
    }
    if dry_run:
        summary["elapsed_sec"] = round(time.perf_counter() - started, 3)
        return summary

    url = (base_url or settings.tei_base_url).strip()
    client = EmbeddingClient(
        url,
        timeout=timeout if timeout is not None else settings.embed_timeout_sec,
        expected_dim=settings.embed_expected_dim,
        batch_size=batch_size or settings.embed_batch_size,
    )
    try:
        model_sha = client.fetch_model_sha256()
        fingerprints = build_fingerprints(model_sha, clause_fp, manifest_fp)
        with engine.begin() as conn:
            batch_id = ensure_import_batch(conn, clause_fp, len(clauses) + len(tables),
                                           sum(len(item.text) for item in clauses)
                                           + sum(len(item.markdown) for item in tables))
            publish_id = ensure_publish(conn, batch_id)
            status, _existing = ensure_index(conn, publish_tag, publish_id, model_sha,
                                             fingerprints)
            if status == "retired":
                raise ValueError("cannot ingest into retired index_version")
        summary.update(batch_id=batch_id, publish_id=publish_id, model_sha256=model_sha,
                       fingerprints=fingerprints)

        cache_conn = engine.connect()
        try:
            service = CachedEmbeddingService(cache_conn, client, model_sha,
                                             expected_dim=settings.embed_expected_dim)
        except Exception:
            cache_conn.close()
            raise
        total_hits = total_misses = total_requested = 0
        chunks_written = vectors_written = 0
        total = len(plans)
        print(f"[0/{total}] publish_tag={publish_tag} publish_id={publish_id} "
              f"model={model_sha[:16]} chunks={len(all_chunks)}", flush=True)
        try:
            for index, plan in enumerate(plans, start=1):
                contents = [chunk.content for chunk in plan.chunks]
                if contents:
                    with cache_conn.begin():
                        vectors = service.embed_texts(contents)
                    stats = dict(service.last_stats)
                    total_hits += stats["hits"]
                    total_misses += stats["misses"]
                    total_requested += stats["requested"]
                else:
                    vectors = []
                with engine.begin() as conn:
                    written, inserted = write_edition(
                        conn, publish_tag, publish_id, model_sha, plan.chunks, vectors
                    )
                chunks_written += written
                vectors_written += inserted
                elapsed = time.perf_counter() - started
                rate = chunks_written / elapsed if elapsed > 0 else 0.0
                eta = elapsed / index * (total - index)
                print(
                    f"[{index}/{total}] {plan.edition.edition_id}: "
                    f"chunks={len(plan.chunks)} total={chunks_written} "
                    f"vectors_new={vectors_written} cache_hits={total_hits} "
                    f"misses={total_misses} rate={rate:.1f} chunk/s "
                    f"eta={eta / 60:.1f}min",
                    flush=True,
                )
        finally:
            cache_conn.close()

        stats = {
            **summary,
            "chunks_written": chunks_written,
            "vectors_written": vectors_written,
            "cache_hits": total_hits,
            "cache_misses": total_misses,
            "cache_requested": total_requested,
            "elapsed_sec": round(time.perf_counter() - started, 3),
        }
        with engine.begin() as conn:
            update_publish_stats(conn, publish_id, stats)
            if full_scope:
                mark_index_ready(conn, publish_tag)
        summary.update(chunks_written=chunks_written, vectors_written=vectors_written,
                       cache_hits=total_hits, cache_misses=total_misses,
                       cache_requested=total_requested,
                       elapsed_sec=stats["elapsed_sec"])
        return summary
    finally:
        client.close()


def _parse_editions(value: str | None) -> list[str] | None:
    if value is None:
        return None
    items = [item.strip() for item in value.split(",")]
    editions = [item for item in items if item]
    if not editions:
        raise argparse.ArgumentTypeError("--editions must contain at least one edition id")
    return editions


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ingest standards clauses/tables into kb_chunk + kb_embedding")
    parser.add_argument("--publish-tag", default="wave02-standards-v1",
                        help="governance_publish tag and wave03_index.index_version")
    parser.add_argument("--editions", default=None,
                        help="comma-separated edition_id subset for small-batch verification")
    parser.add_argument("--dry-run", action="store_true",
                        help="slice and fingerprint only; no database or service writes")
    parser.add_argument("--batch-size", type=int, default=32,
                        help="embedding HTTP batch size (default 32)")
    parser.add_argument("--database-url", default=None, help="override DATABASE_URL")
    parser.add_argument("--base-url", default=None, help="override TEI_BASE_URL")
    parser.add_argument("--timeout", type=float, default=None, help="override EMBED_TIMEOUT_SEC")
    args = parser.parse_args(argv)
    if not args.publish_tag.strip():
        parser.error("--publish-tag must not be empty")
    if args.batch_size < 1:
        parser.error("--batch-size must be >= 1")
    try:
        result = run(
            get_engine(args.database_url),
            publish_tag=args.publish_tag.strip(),
            editions=_parse_editions(args.editions),
            dry_run=args.dry_run,
            batch_size=args.batch_size,
            base_url=args.base_url,
            timeout=args.timeout,
        )
    except Exception as exc:  # fail fast with a non-zero exit
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

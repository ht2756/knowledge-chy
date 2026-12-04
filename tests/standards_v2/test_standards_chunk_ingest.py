"""M2.3 standards chunking, fingerprint and idempotent-write tests."""

from __future__ import annotations

import hashlib
import json
import secrets

import pytest
from sqlalchemy import text

from app.db import get_engine
from app.repo.building_repo import resolve_active_publish_id
from app.repo.case_repo import get_active_publish_id
from pipeline.standards_chunk_ingest import (
    HARD_MAX_CHARS,
    EditionMeta,
    PlannedChunk,
    SourceClause,
    SourceTable,
    build_fingerprints,
    corpus_fingerprint,
    ensure_import_batch,
    ensure_index,
    ensure_publish,
    manifest_fingerprint,
    plan_edition,
    slice_clause,
    write_edition,
)

PIN = "b" * 64


def _clause(clause_id: str = "cl-1", text_value: str = "条文内容。", no: str = "1.0.1") -> SourceClause:
    return SourceClause(
        edition_id="DB11/T 509-2025", clause_id=clause_id, clause_no=no,
        parent_id=None, text_part="正文", text=text_value,
        page_from=1, page_to=2, edition_status="现行", standard_name="测试标准",
    )


def _table(table_id: str = "t-1", *, rows=None, footnotes=None, clause_id="cl-1",
           markdown="| a | b |", headers=None) -> SourceTable:
    return SourceTable(
        edition_id="DB11/T 509-2025", table_id=table_id, clause_id=clause_id,
        parent_clause_no="1.0.1" if clause_id else None, table_no="T-1",
        title="测试表", text_part="正文", page_from=10, page_to=12,
        headers=headers or [["项次", "项目", "限值"]],
        rows=rows or [["1", "项目甲", "10"]],
        footnotes=footnotes or [], markdown=markdown,
        edition_status="现行", standard_name="测试标准",
    )


# --------------------------------------------------------------------------- #
# Clause slicing
# --------------------------------------------------------------------------- #

def test_short_clause_is_single_prefixed_chunk():
    chunks = slice_clause("DB11/T 509-2025", "测试标准", "1.0.1", "本条规定适用范围。")

    assert chunks == ["[DB11/T 509-2025 测试标准] 条文 1.0.1 本条规定适用范围。"]


def test_long_clause_bounded_and_overlapped():
    body = "本条要求承重墙体不得出现贯通裂缝，发现时应按规范评定。" * 80
    chunks = slice_clause("DB11/T 509-2025", "测试标准", "1.0.1", body)
    prefix = "[DB11/T 509-2025 测试标准] 条文 1.0.1 "

    assert len(chunks) > 1
    assert all(chunk.startswith(prefix) for chunk in chunks)
    assert max(len(chunk) for chunk in chunks) <= HARD_MAX_CHARS
    first_body = chunks[0][len(prefix):]
    second_body = chunks[1][len(prefix):]
    assert first_body[-100:] == second_body[:100]


def test_extreme_unpunctuated_clause_is_hard_split():
    body = "墙" * 2000
    chunks = slice_clause("DB11/T 509-2025", "测试标准", "1.0.1", body)

    assert len(chunks) >= 3
    assert max(len(chunk) for chunk in chunks) <= HARD_MAX_CHARS
    assert sum(chunk.count("墙") for chunk in chunks) >= 2000


def test_slice_rejects_empty_clause():
    with pytest.raises(ValueError, match="empty"):
        slice_clause("DB11/T 509-2025", "测试标准", "1.0.1", "   ")


# --------------------------------------------------------------------------- #
# Table slicing
# --------------------------------------------------------------------------- #

def test_table_chunks_repeat_header_and_put_footnotes_last():
    rows = [[str(index), f"项目{index}", "10"] for index in range(120)]
    table = _table(rows=rows, footnotes=["注：表中数值为最小值。", "注：其他情况另定。"])
    chunks = plan_edition(EditionMeta("DB11/T 509-2025", "测试标准", "现行"),
                          [], [table]).chunks
    contents = [chunk.content for chunk in chunks]

    assert len(contents) > 1
    assert all(content.startswith("[DB11/T 509-2025 测试标准] 表 T-1 测试表（关联条文 1.0.1）")
               for content in contents)
    assert all("| 项次 | 项目 | 限值 |\n| --- | --- | --- |" in content for content in contents)
    assert max(len(content) for content in contents) <= HARD_MAX_CHARS
    assert "注：表中数值为最小值。" not in "".join(contents[:-1])
    assert "注：表中数值为最小值。" in contents[-1]
    assert "注：其他情况另定。" in contents[-1]


def test_long_table_with_oversized_cell_is_split():
    rows = [["1", "长单元格", "值" * 3000]] + [["2", f"行{index}", "值"] for index in range(300)]
    table = _table(rows=rows, footnotes=["注：本表共三百余行。"])
    chunks = plan_edition(EditionMeta("DB11/T 509-2025", "测试标准", "现行"),
                          [], [table]).chunks
    contents = [chunk.content for chunk in chunks]

    assert len(contents) > 5
    assert max(len(content) for content in contents) <= HARD_MAX_CHARS
    assert all("| 项次 | 项目 | 限值 |" in content for content in contents)
    assert "注：本表共三百余行。" in contents[-1]


def test_table_cells_escape_pipes_and_pad_columns():
    table = _table(headers=[["项次", "项目"]], rows=[["1", "a|b"], ["2"]])
    content = plan_edition(EditionMeta("DB11/T 509-2025", "测试标准", "现行"),
                           [], [table]).chunks[0].content

    assert "| 1 | a\\|b |" in content
    assert "| 2 |  |" in content


@pytest.mark.parametrize("cell_len", [820, 830, 840, 845, 848, 849, 850, 851, 860, 880])
def test_table_header_boundary_never_aborts(cell_len):
    table = _table(headers=[["x" * cell_len, "y"]], rows=[["1", "2"]])
    chunks = plan_edition(EditionMeta("DB11/T 509-2025", "测试标准", "现行"),
                          [], [table]).chunks

    assert max(len(chunk.content) for chunk in chunks) <= HARD_MAX_CHARS


def test_oversized_ocr_header_falls_back_to_compact_marker():
    table = _table(headers=[["一" * 1200, "二"]],
                   rows=[["1", "数据行"], ["2", "数据行"]])
    chunks = plan_edition(EditionMeta("DB11/T 509-2025", "测试标准", "现行"),
                          [], [table]).chunks
    contents = [chunk.content for chunk in chunks]

    assert max(len(content) for content in contents) <= HARD_MAX_CHARS
    assert all("| 表 T-1 |\n| --- |" in content for content in contents)
    assert "".join(contents).count("一") >= 1200


def test_table_without_clause_id_keeps_page_locator():
    table = _table(table_id="t-no-clause", clause_id=None, rows=[["1", "甲", "2"]])
    plan = plan_edition(EditionMeta("DB11/T 509-2025", "测试标准", "现行"), [], [table])

    assert len(plan.chunks) == 1
    chunk = plan.chunks[0]
    assert chunk.view == "table"
    assert chunk.clause_id is None
    assert chunk.clause_no is None
    assert chunk.locator["table_id"] == "t-no-clause"
    assert chunk.locator["parent_clause_no"] is None
    assert chunk.locator["page_from"] == 10
    assert chunk.locator["page_to"] == 12
    assert chunk.locator["chunk_index"] == 0
    assert chunk.locator["chunk_total"] == 1
    assert "无" in chunk.content.splitlines()[0]


# --------------------------------------------------------------------------- #
# Deterministic fingerprints
# --------------------------------------------------------------------------- #

def test_corpus_fingerprint_is_order_independent_and_stable():
    clauses = [_clause("cl-1", "甲。"), _clause("cl-2", "乙。", no="1.0.2")]
    tables = [_table("t-1"), _table("t-2", clause_id=None)]
    first = corpus_fingerprint(clauses, tables)
    second = corpus_fingerprint(list(reversed(clauses)), list(reversed(tables)))

    assert first == second
    assert len(first) == 64 and all(char in "0123456789abcdef" for char in first)


def test_corpus_fingerprint_changes_with_raw_text():
    assert corpus_fingerprint([_clause("cl-1", "甲。")], []) != \
        corpus_fingerprint([_clause("cl-1", "乙。")], [])


def test_manifest_fingerprint_is_stable_and_content_sensitive():
    plan = plan_edition(EditionMeta("DB11/T 509-2025", "测试标准", "现行"),
                        [_clause()], [_table()])
    first = manifest_fingerprint(plan.chunks)
    second = manifest_fingerprint(list(reversed(plan.chunks)))
    changed = list(plan.chunks)
    changed[0] = PlannedChunk(**{**changed[0].__dict__, "content": changed[0].content + "变更"})

    assert first == second
    assert first != manifest_fingerprint(changed)
    assert len(first) == 64


def test_build_fingerprints_requires_five_hex_keys():
    fingerprints = build_fingerprints(PIN, "c" * 64, "d" * 64)

    assert set(fingerprints) == {"extractor", "dictionary", "clauses", "model", "manifest"}
    assert all(len(value) == 64 for value in fingerprints.values())
    assert fingerprints["model"] == PIN
    assert fingerprints["extractor"] == hashlib.sha256(b"empty:extractor").hexdigest()
    assert fingerprints["dictionary"] == hashlib.sha256(b"empty:dictionary").hexdigest()
    with pytest.raises(ValueError, match="model_sha256"):
        build_fingerprints("not-a-pin", "c" * 64, "d" * 64)


@pytest.mark.parametrize("bad", ["", "c" * 63, "C" * 64, "g" * 64])
def test_build_fingerprints_rejects_invalid_values(bad):
    with pytest.raises(ValueError):
        build_fingerprints(PIN, bad, "d" * 64)
    with pytest.raises(ValueError):
        build_fingerprints(PIN, "c" * 64, bad)


# --------------------------------------------------------------------------- #
# Database chain and idempotency (skip without PostgreSQL)
# --------------------------------------------------------------------------- #

@pytest.fixture(scope="module")
def db_engine():
    engine = get_engine()
    try:
        with engine.connect() as conn:
            conn.scalar(text("SELECT 1"))
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"PostgreSQL is unavailable: {exc}")
    return engine


def _chain(conn, tag: str) -> tuple[int, int]:
    corpus_sha = secrets.token_hex(32)
    batch_id = ensure_import_batch(conn, corpus_sha, 1, 100)
    publish_id = ensure_publish(conn, batch_id)
    ensure_index(conn, tag, publish_id, PIN, build_fingerprints(PIN, "c" * 64, "d" * 64))
    return batch_id, publish_id


def test_chain_does_not_hijack_case_baseline(db_engine):
    with db_engine.connect() as conn:
        trans = conn.begin()
        try:
            before = resolve_active_publish_id(conn)
            assert before is not None
            _batch, publish_id = _chain(conn, f"test-{secrets.token_hex(8)}")
            assert publish_id != before
            assert resolve_active_publish_id(conn) == before
            assert get_active_publish_id(conn) == before
        finally:
            trans.rollback()


def test_write_edition_is_idempotent(db_engine):
    with db_engine.connect() as conn:
        trans = conn.begin()
        try:
            tag = f"test-{secrets.token_hex(8)}"
            _batch, publish_id = _chain(conn, tag)
            row = conn.execute(text(
                """SELECT c.edition_id, c.clause_id, c.clause_no, c.parent_id, c.text_part,
                          c.text, c.page_from, c.page_to, e.status, s.name
                   FROM clauses c
                   JOIN standard_edition e USING(edition_id)
                   JOIN standards s ON s.standard_id=e.standard_id
                   WHERE c.edition_id='DB11/T 509-2025' AND length(c.text) < 400
                   ORDER BY c.clause_id LIMIT 1"""
            )).mappings().one()
            clause = SourceClause(
                edition_id=row["edition_id"], clause_id=row["clause_id"],
                clause_no=row["clause_no"], parent_id=row["parent_id"],
                text_part=row["text_part"], text=row["text"],
                page_from=row["page_from"], page_to=row["page_to"],
                edition_status=row["status"], standard_name=row["name"],
            )
            plan = plan_edition(EditionMeta(clause.edition_id, clause.standard_name,
                                            clause.edition_status), [clause], [])
            vectors = [[0.5] * 1024 for _ in plan.chunks]

            first = write_edition(conn, tag, publish_id, PIN, plan.chunks, vectors)
            second = write_edition(conn, tag, publish_id, PIN, plan.chunks, vectors)

            count_chunks = conn.scalar(text(
                "SELECT count(*) FROM kb_chunk WHERE index_version=:v"
            ), {"v": tag})
            count_vectors = conn.scalar(text(
                """SELECT count(*) FROM kb_embedding b JOIN kb_chunk c USING(chunk_id)
                   WHERE c.index_version=:v"""
            ), {"v": tag})
            assert first[0] == second[0] == len(plan.chunks)
            assert first[1] == len(plan.chunks)
            assert second[1] == 0
            assert count_chunks == len(plan.chunks)
            assert count_vectors == len(plan.chunks)

            changed = PlannedChunk(**{
                **plan.chunks[0].__dict__,
                "locator": {**plan.chunks[0].locator, "page_from": 999},
            })
            with pytest.raises(ValueError, match="different metadata"):
                write_edition(conn, tag, publish_id, PIN, [changed], [vectors[0]])
            with pytest.raises(ValueError, match="zero or non-finite norm"):
                write_edition(conn, tag, publish_id, PIN, plan.chunks,
                              [[0.0] * 1024 for _ in plan.chunks])
        finally:
            trans.rollback()

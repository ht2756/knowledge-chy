"""P1-8 slicing quality: table bodies never enter the clause stream."""

from __future__ import annotations

import pytest

from pipeline.standards_chunk_ingest import (
    HARD_MAX_CHARS,
    HEADER_MISSING_MARKER,
    EditionMeta,
    SourceClause,
    SourceTable,
    is_table_body_clause,
    numeric_wall_whitelist,
    plan_edition,
)

EDITION = EditionMeta("DB11/T 509-2025", "测试标准", "现行")


def _clause(text_value: str, *, clause_id: str = "cl-1", no: str = "1.0.1") -> SourceClause:
    return SourceClause(
        edition_id=EDITION.edition_id,
        clause_id=clause_id,
        clause_no=no,
        parent_id=None,
        text_part="条文",
        text=text_value,
        page_from=1,
        page_to=2,
        edition_status="现行",
        standard_name=EDITION.standard_name,
    )


def _table(*, table_id: str = "t-1", clause_id: str = "cl-1",
           parent_clause_no: str | None = "1.0.1", headers=None,
           rows=None, markdown: str = "| a | b |") -> SourceTable:
    return SourceTable(
        edition_id=EDITION.edition_id,
        table_id=table_id,
        clause_id=clause_id,
        parent_clause_no=parent_clause_no,
        table_no="T-1",
        title="测试表",
        text_part="条文",
        page_from=10,
        page_to=12,
        headers=headers if headers is not None else [["项次", "项目", "限值"]],
        rows=rows or [["1", "项目甲", "10"]],
        footnotes=[],
        markdown=markdown,
        edition_status="现行",
        standard_name=EDITION.standard_name,
    )


TABLE_DUMP = (
    "表E.0.5 柱上端为自由的双阶柱下段的计算长度系数μ3 可按下表取值。\n"
    "续表\n"
    + "\n".join(
        ".".join(f"{value}.{value + 1}.{value + 2}" for value in range(8))
        for _ in range(6)
    )
)


def test_table_dump_clause_is_not_emitted_as_clause():
    plan = plan_edition(EDITION, [_clause(TABLE_DUMP)], [])

    assert plan.chunks
    assert all(chunk.view == "table" for chunk in plan.chunks)
    assert all(
        chunk.locator["source_type"] == "clause_table_fallback"
        for chunk in plan.chunks
    )
    assert all(chunk.locator["header_repeated"] is False for chunk in plan.chunks)
    assert all(HEADER_MISSING_MARKER in chunk.content for chunk in plan.chunks)
    assert all(len(chunk.content) <= HARD_MAX_CHARS for chunk in plan.chunks)


def test_short_numeric_only_clause_goes_to_table_stream():
    plan = plan_edition(EDITION, [_clause("1.151.157", no="1.151.157")], [])

    assert plan.chunks
    assert all(chunk.view == "table" for chunk in plan.chunks)
    assert plan.chunks[0].locator["table_no"] == "1.151.157"


def test_normal_clause_stays_in_clause_view():
    plan = plan_edition(EDITION, [_clause("承重墙体不得出现贯通裂缝，发现时应按规范评定。")], [])

    assert [chunk.view for chunk in plan.chunks] == ["clause"]
    assert plan.chunks[0].locator["chunk_total"] == 1


def test_covering_table_skips_duplicate_table_body_but_keeps_prose():
    covering_markdown = "| 0.20 | 0.30 | 0.40 |\n" * 80
    plan = plan_edition(
        EDITION,
        [_clause("本条表的取值应按表E.0.5 采用。\n" + TABLE_DUMP)],
        [_table(markdown=covering_markdown)],
    )

    fallback = [
        chunk for chunk in plan.chunks
        if chunk.locator.get("source_type") == "clause_table_fallback"
    ]
    clause_chunks = [chunk for chunk in plan.chunks if chunk.view == "clause"]
    assert fallback == []
    assert clause_chunks
    assert len(clause_chunks) == 1
    assert "本条表的取值应按表E.0.5 采用。" in clause_chunks[0].content


def test_missing_header_marks_header_repeated_false():
    plan = plan_edition(
        EDITION,
        [],
        [_table(headers=[], rows=[["1", "2", "3"]])],
    )

    assert len(plan.chunks) == 1
    chunk = plan.chunks[0]
    assert HEADER_MISSING_MARKER in chunk.content
    assert chunk.locator["header_repeated"] is False
    assert "| 表 T-1 |" in chunk.content


def test_collapsed_header_is_marked_and_preserved_as_data():
    collapsed = "一" * 1200
    plan = plan_edition(
        EDITION,
        [],
        [_table(headers=[[collapsed, "二"]], rows=[["1", "数据行"], ["2", "数据行"]])],
    )

    assert all(HEADER_MISSING_MARKER in chunk.content for chunk in plan.chunks)
    assert all(chunk.locator["header_repeated"] is False for chunk in plan.chunks)
    assert "".join(chunk.content for chunk in plan.chunks).count("一") >= 1200


def test_regular_table_header_is_repeated_and_flagged_true():
    plan = plan_edition(EDITION, [], [_table()])

    assert plan.chunks[0].locator["header_repeated"] is True
    assert "| 项次 | 项目 | 限值 |" in plan.chunks[0].content


@pytest.mark.parametrize(
    ("text_value", "expected"),
    [
        ("1.151.157", True),
        ("0.20 0.30 0.40 0.50", True),
        ("表E.0.5 的数值应按下列规定采用。" + "0.1 " * 80, True),
        ("承重墙体不得出现贯通裂缝，发现时应按规范评定。", False),
        ("", False),
    ],
)
def test_table_body_classifier(text_value, expected):
    assert is_table_body_clause(text_value) is expected


def test_review_whitelist_is_complete_and_forces_reclassification():
    whitelist = numeric_wall_whitelist()
    assert len(whitelist) == 80

    edition_id, clause_id = sorted(whitelist)[0]
    clause = SourceClause(
        edition_id=edition_id,
        clause_id=clause_id,
        clause_no="1.0.1",
        parent_id=None,
        text_part="条文",
        text="这是正常的中文条文说明，不含数字矩阵。",
        page_from=1,
        page_to=2,
        edition_status="现行",
        standard_name="测试标准",
    )
    plan = plan_edition(
        EditionMeta(edition_id, "测试标准", "现行"),
        [clause],
        [],
    )

    assert all(chunk.view == "table" for chunk in plan.chunks)
    assert all(
        chunk.locator["source_type"] == "clause_table_fallback"
        for chunk in plan.chunks
    )

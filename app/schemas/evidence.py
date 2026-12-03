"""Schemas for sanitized evidence inspection."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ExcelCellEvidenceOut(BaseModel):
    """Sanitized single Excel cell excerpt."""

    evidence_id: str
    kind: Literal["excel_cell"] = "excel_cell"
    cell: str
    col_letter: str
    row_no: int
    sheet: str
    header: str | None = None
    value: Any = None
    source_file: str
    source_sha256: str
    available: bool = True


class ClauseEvidenceOut(BaseModel):
    """Verified standard clause excerpt and PDF page locator."""

    evidence_id: str
    kind: Literal["clause"] = "clause"
    edition_id: str
    clause_no: str
    text_part: str = "正文"
    level: str | None = None
    text: str | None = None
    page_from: int | None = None
    page_to: int | None = None
    doc_sha256: str | None = None
    citation_label: str = "当年引用"
    transcription_verified: bool = False
    available: bool = False
    pdf_available: bool = False
    pdf_url: str | None = None
    reason: str | None = None


class CaseFactEvidenceOut(BaseModel):
    """Sanitized current-case confirmed/unknown fact evidence projection."""

    evidence_id: str
    kind: Literal["case_fact"] = "case_fact"
    case_id: int
    fact_id: int
    question_id: str | None = None
    fact_key: str
    label: str
    value: Any = None
    source: str
    verify_status: str
    fact_version: int
    confirmed_at: str | None = None
    available: bool = True
    reason: str | None = None


class NeighborChunkEvidenceOut(BaseModel):
    """Sanitized neighbor case chunk projection without building PK, address, raw cell, or file paths."""

    evidence_id: str
    kind: Literal["neighbor_chunk"] = "neighbor_chunk"
    neighbor_alias: str
    track: str | None = None
    edition_era: str | None = None
    structure_type: str | None = None
    build_year: int | None = None
    floors_count: int | None = None
    defect_tags: list[str] = Field(default_factory=list)
    summary: str
    detection_date: str | None = None
    date_unknown: bool = True
    project_type: str | None = None
    damage_desc: str | None = None
    appraisal_name: str | None = None
    appraisal_type: str | None = None
    grade_code: str | None = None
    grade_raw: str | None = None
    conclusion_raw: str | None = None
    suggestion: str | None = None
    editions: list[str] = Field(default_factory=list)
    edition_details: list[dict[str, Any]] = Field(default_factory=list)
    available: bool = True
    reason: str | None = None


EvidenceResponse = (
    ExcelCellEvidenceOut
    | ClauseEvidenceOut
    | CaseFactEvidenceOut
    | NeighborChunkEvidenceOut
)

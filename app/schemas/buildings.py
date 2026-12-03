"""Schemas for sanitized building search and published timeline endpoints."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class BuildingSummary(BaseModel):
    """Building summary with optional unmasked building_code/address when enabled."""

    building_id: int
    building_alias: str
    short_alias: str
    building_code: str | None = None
    zhuang_id: str | None = None
    unique_code: str | None = None
    address: str | None = None
    display_name: str | None = None
    structure_type: str | None = None
    build_year: int | None = None
    floors_count: int | None = None
    building_category: str | None = None
    tracks: list[str] = Field(default_factory=list)
    event_count: int = 0
    known_date_count: int = 0
    unknown_date_count: int = 0
    latest_detection_date: str | None = None
    is_s0_pilot: bool = False
    publish_id: int | None = None


class BuildingListResponse(BaseModel):
    """Paginated/filtered building list for the authenticated org."""

    items: list[BuildingSummary] = Field(default_factory=list)
    total: int = 0
    publish_id: int | None = None


class AbolishedEditionNoticeOut(BaseModel):
    """Explicit notice for an abolished historical standard edition."""

    edition_id: str
    status: str = "废止"
    warning: str = "已废止，仅作历史说明"
    current_edition_id: str = "待核"


class ApplicableEditionOut(BaseModel):
    """Currently applicable active standard edition for a track."""

    track: str
    edition_id: str
    standard_name: str
    version: str
    status: str
    role: str | None = None


class CellCitation(BaseModel):
    """Whitelisted Excel cell excerpt linked to an opaque evidence_id."""

    cell: str
    col_letter: str
    header: str | None = None
    value: Any = None
    evidence_id: str


class StandardCitation(BaseModel):
    """Verified standard clause reference linked to an opaque evidence_id."""

    evidence_id: str
    edition_code: str
    clause_no: str
    text_part: str
    heading: str | None = None
    page_from: int | None = None
    page_to: int | None = None
    citation_label: str
    pdf_available: bool = False
    pdf_url: str | None = None


class TimelineEventOut(BaseModel):
    """Single published historical event without raw_id, inspection_id, or org_code."""

    event_key: str
    detection_date: str | None = None
    date_unknown: bool = False
    track: str
    grade_code: str | None = None
    grade_raw: str | None = None
    source_column: str | None = None
    mapping_status: str
    editions_raw: list[str] = Field(default_factory=list)
    editions: list[str] = Field(default_factory=list)
    edition_era: str | None = None
    edition_matches_matrix: bool | None = None
    defect_tags: list[str] = Field(default_factory=list)
    suggestion: str | None = None
    appraisal_name: str | None = None
    appraisal_type: str | None = None
    project_type: str | None = None
    damage_desc: str | None = None
    conclusion_raw: str | None = None
    sheet: str
    row_no: int
    source_file: str
    source_sha256: str
    cell_citations: list[CellCitation] = Field(default_factory=list)
    standard_citations: list[StandardCitation] = Field(default_factory=list)
    abolished_notices: list[AbolishedEditionNoticeOut] = Field(default_factory=list)


class TimelineResponse(BaseModel):
    """Published building timeline split into known-date and unknown-date events."""

    building_id: int
    building_alias: str
    short_alias: str
    building_code: str | None = None
    zhuang_id: str | None = None
    unique_code: str | None = None
    address: str | None = None
    display_name: str | None = None
    publish_id: int | None = None
    track: str | None = None
    total_events: int = 0
    known_date_events: list[TimelineEventOut] = Field(default_factory=list)
    unknown_date_events: list[TimelineEventOut] = Field(default_factory=list)
    standard_citations: list[StandardCitation] = Field(default_factory=list)
    applicable_editions: list[ApplicableEditionOut] = Field(default_factory=list)

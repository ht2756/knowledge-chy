"""Pure-Python data models for ``core.tracks``."""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field

GradeStatus = Literal["mapped", "conflict", "missing", "unmapped"]
ReviewStatus = Literal["pending", "verified", "rejected"]
TrackName = Literal["repair_fund", "safety"]


class NormalizedBuildingAttrs(BaseModel):
    """Normalized building core attributes with verbatim raw values preserved."""

    structure_type: str | None = None
    structure_type_raw: str | None = None
    build_year: int | None = None
    build_year_raw: str | None = None
    build_year_era: str | None = None
    floors_count: int | None = None
    floors_raw: str | None = None


class StandardSegment(BaseModel):
    """One split segment from a multi-value standard basis field."""

    raw_segment: str
    code_candidate: str | None = None
    standard_id: str | None = None
    edition_id: str | None = None
    year: int | None = None
    alias_matched: str | None = None
    is_other_or_noise: bool = False


class StandardMatchResult(BaseModel):
    """Structured result of standard splitting, candidate matching, and matrix check."""

    editions_raw: list[str] = Field(default_factory=list)
    editions: list[str] = Field(default_factory=list)
    edition_era: str | None = None
    segments: list[StandardSegment] = Field(default_factory=list)
    edition_matches_matrix: bool | None = None
    match_reason: str = ""


class TrackAssignment(BaseModel):
    """Result of assigning a historical inspection record to Wave-01 tracks."""

    tracks: list[str] = Field(default_factory=list)
    primary_track: str | None = None
    is_unmapped: bool = True
    project_type: str | None = None
    appraisal_name: str | None = None
    historical_basis: str | None = None
    assignment_reason: str = ""
    mapping_version: str = "wave01-v1"


class GradeMappingResult(BaseModel):
    """Axis-isolated grade mapping output for a single track."""

    track: str
    grade_raw: str | None = None
    grade_code: str | None = None
    grade_level: str | None = None
    source_column: str | None = None
    mapping_version: str = "wave01-v1"
    status: GradeStatus


class StandardSeed(BaseModel):
    """Seed row for ``standards`` table."""

    standard_id: str
    code: str
    name: str
    level: str
    mandatory: bool = False
    scope: str = ""
    doc_path: str | None = None


class StandardEditionSeed(BaseModel):
    """Seed row for ``standard_edition`` table."""

    edition_id: str
    standard_id: str
    version: str
    effective_from: date | None = None
    effective_to: date | None = None
    status: str = "现行"
    supersedes: str | None = None
    doc_path: str | None = None


class StandardAliasSeed(BaseModel):
    """Seed row for ``standard_aliases`` table."""

    alias: str
    standard_id: str
    edition_id: str | None = None


class TrackStandardRuleSeed(BaseModel):
    """Seed row for ``track_standard_rule`` table."""

    track: str
    edition_id: str
    role: str
    valid_from: date
    valid_to: date | None = None
    scope: dict[str, Any] = Field(default_factory=dict)
    source_note: str
    review_status: ReviewStatus = "pending"


class Tier1ChecklistItem(BaseModel):
    """One Tier-1 verification / reverse-exclusion item bound to a standard clause."""

    item_id: str
    track: str
    category: str
    question: str
    fact_key: str
    blocks_positive_tendency: bool = False
    standard_code: str
    edition_id: str
    clause_no: str
    page_from: int
    page_to: int
    element_file: str
    verification_status: ReviewStatus = "pending"
    excerpt_summary: str = ""
    condition_note: str = ""


class Tier1Checklist(BaseModel):
    """Validated container for ``tier1_checklist.yaml``."""

    version: str
    items: list[Tier1ChecklistItem] = Field(default_factory=list)

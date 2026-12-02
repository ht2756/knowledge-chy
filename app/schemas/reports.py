"""Schemas for immutable report revisions, Claim inputs, render jobs, and field reviews."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ClaimInput(BaseModel):
    """Explicit client-submitted Claim quadruple (server-verified against DB evidence)."""

    model_config = ConfigDict(extra="allow")

    text: str = Field(min_length=1)
    evidence_id: str = Field(min_length=1)
    subject_type: Literal["current_case", "self_history", "neighbor_case", "standard_clause"]
    subject_id: str = Field(min_length=1)
    event_date: str | None = None
    assertion_type: str = "general"
    target_section: str = ""
    fact_version: int | None = None


class CreateReportRevisionRequest(BaseModel):
    """Request to freeze a report revision from an existing turn snapshot."""

    model_config = ConfigDict(extra="forbid")

    turn_id: int = Field(ge=1)
    expected_fact_version: int = Field(ge=1)
    idempotency_key: str = Field(min_length=1, max_length=128)
    claims: list[ClaimInput] | None = None

    @field_validator("idempotency_key")
    @classmethod
    def _validate_key(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("idempotency_key 不能为空")
        return cleaned


class FieldReviewRequest(BaseModel):
    """Request to append an authorized field review record for one track of a revision.

    ``extra="forbid"`` rejects client-supplied ``review_kind`` or reviewer identity fields.
    """

    model_config = ConfigDict(extra="forbid")

    track: str = Field(min_length=1, max_length=64)
    verdict: Literal["agree", "modify"]
    final_grade: str | None = Field(default=None, max_length=128)
    reason: str | None = Field(default=None, max_length=2000)


class FieldReviewOut(BaseModel):
    """Single appended field review record (never mutating frozen report_json)."""

    review_id: int
    revision_id: int
    case_id: int
    track: str
    verdict: Literal["agree", "modify"]
    final_grade: str | None = None
    reason: str | None = None
    review_kind: Literal["test", "real"]
    reviewer: str
    reviewed_at: str


class FieldReviewResponse(BaseModel):
    """Response returned after appending a field review opinion."""

    review: FieldReviewOut
    case_status: str
    review_status: str = "unreviewed"
    derived_review_status: str
    reviewed_tracks_real: list[str] = Field(default_factory=list)
    pending_tracks_real: list[str] = Field(default_factory=list)
    field_reviews: list[FieldReviewOut] = Field(default_factory=list)


class CreateReportRevisionResponse(BaseModel):
    """202 Accepted response on freezing/enqueueing a report revision."""

    revision_id: int
    revision_no: int
    job_id: int
    status: str
    template_version: str = "s3_repair_fund_v1"
    review_status: str = "unreviewed"
    derived_review_status: str = "unreviewed"
    report_json: dict[str, Any] = Field(default_factory=dict)


class ReportRevisionSummary(BaseModel):
    """Summary of a frozen report revision, derived review status, and latest render job."""

    revision_id: int
    case_id: int
    revision_no: int
    turn_id: int
    fact_version: int
    template_version: str
    review_status: str
    derived_review_status: str = "unreviewed"
    reviewed_tracks_real: list[str] = Field(default_factory=list)
    reviewed_tracks_test: list[str] = Field(default_factory=list)
    field_reviews: list[FieldReviewOut] = Field(default_factory=list)
    status: str
    pdf_sha256: str | None = None
    job_id: int | None = None
    job_status: str
    attempt_count: int = 0
    error_message: str | None = None
    created_at: str
    updated_at: str | None = None


class ReportRevisionDetailResponse(ReportRevisionSummary):
    """Full revision detail including frozen report_json for preview & polling."""

    report_json: dict[str, Any] = Field(default_factory=dict)

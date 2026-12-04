"""Schemas for assessment cases, conversations, controlled Q&A, and fact confirmation."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .reports import ReportRevisionSummary


class CreateCaseRequest(BaseModel):
    """Create a Wave-02 S3 or Wave-04 S7 assessment case."""

    model_config = ConfigDict(extra="forbid")

    building_id: int | None = None
    tracks: list[str] = Field(min_length=1)
    case_mode: Literal["history_playback", "new_case", "recurrence_check"] = "new_case"
    initial_description: str = ""
    edition_overrides: list[str] = Field(default_factory=list)
    purpose_ambiguous: bool = False
    initial_purpose: str | None = None


class CreateCaseResponse(BaseModel):
    """Created assessment case state."""

    case_id: int
    building_id: int | None = None
    building_alias: str
    short_alias: str | None = None
    building_code: str | None = None
    address: str | None = None
    display_name: str | None = None
    publish_id: int
    tracks: list[str]
    selected_editions: list[dict[str, Any]] = Field(default_factory=list)
    edition_overrides: list[str] = Field(default_factory=list)
    status: str
    fact_version: int
    case_mode: str
    workflow_version: str = "s3"


class ConversationCreateResponse(BaseModel):
    """Created conversation identifier bound to an assessment case."""

    conversation_id: int
    case_id: int
    status: str
    fact_version: int


class AllowedIntentOption(BaseModel):
    """Selectable controlled S3 intent option."""

    intent: str
    label: str


class QuestionOption(BaseModel):
    """Selectable answer option for a Tier-1 question."""

    value: str
    label: str


class QuestionOut(BaseModel):
    """Structured Tier-1 or Tier-2 question card."""

    question_id: str
    fact_key: str
    tier: int = 1
    prompt: str
    why_asked: str
    clause_ref: str | None = None
    allow_unknown: bool = True
    options: list[QuestionOption] = Field(default_factory=list)
    unknown_options: list[QuestionOption] = Field(default_factory=list)
    info_gain: float | None = None


class EvidenceItemOut(BaseModel):
    """Unified evidence item attached to a Q&A turn or case snapshot."""

    evidence_id: str | None = None
    kind: Literal[
        "excel_cell", "clause", "case_fact", "neighbor_chunk", "standard_reference"
    ]
    title: str
    citation_label: str
    summary: str
    cell: str | None = None
    row_no: int | None = None
    sheet: str | None = None
    edition_code: str | None = None
    clause_no: str | None = None
    text_part: str | None = None
    page_from: int | None = None
    page_to: int | None = None
    available: bool = True
    pdf_available: bool = False
    pdf_url: str | None = None
    # Optional fields for case_fact / neighbor_chunk
    case_id: int | None = None
    fact_id: int | None = None
    fact_key: str | None = None
    verify_status: str | None = None
    fact_version: int | None = None
    confirmed_at: str | None = None
    neighbor_alias: str | None = None
    track: str | None = None
    edition_era: str | None = None
    structure_type: str | None = None
    build_year: int | None = None
    floors_count: int | None = None
    defect_tags: list[str] = Field(default_factory=list)
    detection_date: str | None = None
    date_unknown: bool | None = None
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
    # Optional fields for standard_reference (M2.4 optional QA references)
    edition_status: str | None = None
    view: str | None = None
    table_no: str | None = None
    parent_clause_no: str | None = None
    citable: bool | None = None
    reference_only: bool = False
    score: float | None = None
    locator: Any | None = None
    collapsed_count: int = 0
    folded_pages: list[list[int]] = Field(default_factory=list)
    folded_page_from: int | None = None
    folded_page_to: int | None = None


class CaseFactOut(BaseModel):
    """Active confirmed/unknown/pending case fact."""

    fact_id: int
    question_id: str | None = None
    fact_key: str
    label: str
    value: Any
    source: str
    verify_status: str
    fact_version: int
    evidence_id: str | None = None
    created_at: str
    options: list[QuestionOption] = Field(default_factory=list)
    unknown_options: list[QuestionOption] = Field(default_factory=list)


class MessageOut(BaseModel):
    """Persisted conversation message."""

    message_id: int
    client_msg_id: str
    role: Literal["user", "assistant", "system"]
    intent: str | None = None
    content: str
    created_at: str


class SendMessageRequest(BaseModel):
    """Idempotent message submission for controlled S3/S6 Q&A."""

    model_config = ConfigDict(extra="forbid")

    client_msg_id: str = Field(min_length=1, max_length=128)
    intent: Literal[
        "auto",
        "history_playback",
        "new_case",
        "recurrence_check",
        "emergency_report",
    ] = "auto"
    text: str
    expected_fact_version: int | None = Field(default=None, ge=1)
    clarification_choice: Literal["compare_reference", "new_case"] | None = None

    @field_validator("text")
    @classmethod
    def _validate_non_empty_text(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("消息内容不能为空")
        return cleaned

    @field_validator("client_msg_id")
    @classmethod
    def _validate_client_msg_id(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("client_msg_id 不能为空")
        return cleaned


class ConfirmFactRequest(BaseModel):
    """Optimistic-locked fact confirmation or correction request."""

    model_config = ConfigDict(extra="forbid")

    question_id: str = Field(min_length=1, max_length=128)
    value: str | bool
    expected_fact_version: int = Field(ge=1)
    conversation_id: int | None = None
    evidence_id: str | None = None


class TrackInferenceOut(BaseModel):
    """Per-track diagnostic or formal backtest inference output."""

    track: str
    fact_version: int
    publish_id: int | None = None
    eval_status: Literal["verified", "unverified", "pending"] = "unverified"
    mode: Literal["formal_backtest", "rule_only", "rejected_unverified", "pending"] = "pending"
    outcome: str = "pending"
    tendency_grade: str | None = None
    distribution: dict[str, float] = Field(default_factory=dict)
    n_eff: float = 0.0
    sample_count: int = 0
    sample_note: str | None = None
    reason_code: str = ""
    reason_detail: str = ""
    rule_version: str | None = None
    backtest_run_id: int | None = None
    backtest_metrics: dict[str, Any] | None = None
    neighbors: list[dict[str, Any]] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    is_current: bool = True
    created_at: str | None = None


class AICrosscheckOut(BaseModel):
    """Sanitized A/B AI crosscheck output strictly separated from formal backtest & raw prompts."""

    run_id: int | None = None
    track: str
    fact_version: int
    publish_id: int | None = None
    status: str = "not_run"
    reason_code: str | None = None
    label: str = "AI 初判，待核验"
    input_scope: str = "synthetic"
    auth_ref: str | None = None
    policy_version: str | None = None
    bundle_sha256: str | None = None
    model_a: str | None = None
    prompt_version_a: str | None = None
    finish_reason_a: str | None = None
    model_b: str | None = None
    prompt_version_b: str | None = None
    finish_reason_b: str | None = None
    comparisons: list[dict[str, Any]] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)
    is_current: bool = True
    created_at: str | None = None


class CaseInferenceResponse(BaseModel):
    """Read-only per-track inference/diagnostic & AI crosscheck view for current fact_version."""

    case_id: int
    publish_id: int | None = None
    fact_version: int
    tracks: list[TrackInferenceOut] = Field(default_factory=list)
    ai_crosscheck: list[AICrosscheckOut] = Field(default_factory=list)


class NeighborReferenceOut(BaseModel):
    """Sanitized neighbor reference item without building PK, address, or raw files."""

    evidence_id: str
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
    address: str | None = None
    building_code: str | None = None
    note: str = "邻楼历史仅作参考，严禁写入本楼事实或定级结论"


class QuestionPlanMetaOut(BaseModel):
    """Metadata describing how follow-up questions were selected."""

    tier: str = "tier1"
    mode: str = "tier1_mandatory"
    stop_reason: str | None = None
    n_eff: float = 0.0
    credible_distribution: bool = False
    slot_gains: list[dict[str, Any]] = Field(default_factory=list)


class TurnResponse(BaseModel):
    """Full response returned by messages and facts/confirm endpoints."""

    turn_id: int
    case_id: int
    conversation_id: int
    message_id: int
    status: str
    intent: str
    emergency_active: bool = False
    warning: str | None = None
    answer: str
    sections_preview: dict[str, Any] = Field(default_factory=dict)
    questions: list[QuestionOut] = Field(default_factory=list)
    evidence: list[EvidenceItemOut] = Field(default_factory=list)
    facts: list[CaseFactOut] = Field(default_factory=list)
    allowed_intents: list[AllowedIntentOption] = Field(default_factory=list)
    fact_version: int
    workflow_version: str = "s3"
    pending_building_clarification: dict[str, Any] | None = None
    question_plan_meta: QuestionPlanMetaOut | None = None
    inference: list[TrackInferenceOut] = Field(default_factory=list)
    ai_crosscheck: list[AICrosscheckOut] = Field(default_factory=list)
    neighbor_references: list[NeighborReferenceOut] = Field(default_factory=list)


class CaseDetailResponse(BaseModel):
    """Full case state for page-refresh / cross-day recovery."""

    case_id: int
    building_id: int | None = None
    building_alias: str
    short_alias: str
    building_code: str | None = None
    zhuang_id: str | None = None
    unique_code: str | None = None
    address: str | None = None
    display_name: str | None = None
    publish_id: int | None = None
    tracks: list[str] = Field(default_factory=list)
    selected_editions: list[dict[str, Any]] = Field(default_factory=list)
    edition_overrides: list[str] = Field(default_factory=list)
    status: str
    fact_version: int
    case_mode: str
    workflow_version: str = "s3"
    conversation_id: int | None = None
    messages: list[MessageOut] = Field(default_factory=list)
    latest_turn: TurnResponse | None = None
    facts: list[CaseFactOut] = Field(default_factory=list)
    fact_question_definitions: list[QuestionOut] = Field(default_factory=list)
    pending_questions: list[QuestionOut] = Field(default_factory=list)
    evidence: list[EvidenceItemOut] = Field(default_factory=list)
    emergency_active: bool = False
    emergency_warning: str | None = None
    pending_building_clarification: dict[str, Any] | None = None
    inference: list[TrackInferenceOut] = Field(default_factory=list)
    ai_crosscheck: list[AICrosscheckOut] = Field(default_factory=list)
    neighbor_references: list[NeighborReferenceOut] = Field(default_factory=list)
    applicable_editions: list[dict[str, Any]] = Field(default_factory=list)
    capabilities: dict[str, Any] = Field(default_factory=dict)
    report_revisions: list[ReportRevisionSummary] = Field(default_factory=list)
    created_at: str
    updated_at: str


class StandardClauseSearchItem(BaseModel):
    """Single clause returned by GET /search/standards with strict citation gating."""

    evidence_id: str | None = None
    edition_id: str
    standard_code: str
    standard_name: str
    version: str
    edition_status: str
    abolished_notice: str | None = None
    current_edition_id: str | None = None
    tracks: list[str] = Field(default_factory=list)
    clause_no: str
    text_part: str
    heading: str | None = None
    text: str | None = None
    citable: bool = False
    transcription_verified: bool = False
    pdf_available: bool = False
    page_from: int | None = None
    page_to: int | None = None
    pdf_url: str | None = None
    reason: str | None = None
    # M2.4 hybrid retrieval metadata
    view: str | None = None
    table_id: str | None = None
    table_no: str | None = None
    parent_clause_no: str | None = None
    title: str | None = None
    locator: dict[str, Any] | None = None
    score: float | None = None
    matched_by: list[str] = Field(default_factory=list)
    collapsed_count: int = 0
    folded_pages: list[list[int]] = Field(default_factory=list)
    folded_page_from: int | None = None
    folded_page_to: int | None = None
    reference_only: bool = False


class StandardSearchResponse(BaseModel):
    """Response for GET /search/standards."""

    items: list[StandardClauseSearchItem] = Field(default_factory=list)
    total: int = 0
    abolished_notices: list[dict[str, str]] = Field(default_factory=list)
    search_mode: str = "clause"
    index_version: str | None = None
    model: str | None = None

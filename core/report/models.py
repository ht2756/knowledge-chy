"""Pure-Python Claim quadruple, evidence registry record, and report structure models."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SubjectType = Literal["current_case", "self_history", "neighbor_case", "standard_clause"]
TemplateVersion = Literal["s3_repair_fund_v1", "s7_multitrack_v1"]

DEFAULT_TEMPLATE_VERSION = "s3_repair_fund_v1"
S7_TEMPLATE_VERSION = "s7_multitrack_v1"

TEMPLATE_REGISTRY: dict[str, dict[str, Any]] = {
    "s3_repair_fund_v1": {
        "schema_version": "s3-report-v1",
        "supported_tracks": ("repair_fund",),
        "multitrack": False,
    },
    "s7_multitrack_v1": {
        "schema_version": "s7-multitrack-v1",
        "supported_tracks": ("repair_fund", "safety"),
        "multitrack": True,
    },
}


class ExportBlockedError(ValueError):
    """Raised when deterministic Claim, domain, version, or redaction checks fail."""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        claim_index: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.error_code = error_code
        self.message = message
        self.claim_index = claim_index
        self.details = dict(details or {})
        super().__init__(f"[{error_code}] {message}")

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "error_code": self.error_code,
            "message": self.message,
        }
        if self.claim_index is not None:
            payload["claim_index"] = self.claim_index
        if self.details:
            payload["details"] = self.details
        return payload


class ClaimTuple(BaseModel):
    """Structured report statement bound to evidence, subject, and event date."""

    model_config = ConfigDict(extra="ignore")

    text: str = Field(min_length=1)
    evidence_id: str = Field(min_length=1)
    subject_type: SubjectType
    subject_id: str = Field(min_length=1)
    event_date: str | None = None
    # Internal provenance / routing fields (optional for S3 compat)
    assertion_type: str = "general"
    target_section: str = ""
    fact_version: int | None = None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "evidence_id": self.evidence_id,
            "subject_type": self.subject_type,
            "subject_id": self.subject_id,
            "event_date": self.event_date,
        }

    def to_internal_dict(self) -> dict[str, Any]:
        d = self.to_public_dict()
        d["assertion_type"] = self.assertion_type
        d["target_section"] = self.target_section
        d["fact_version"] = self.fact_version
        return d


@dataclass(frozen=True)
class EvidenceRecord:
    """Authoritative server-resolved evidence record for Claim validation."""

    evidence_id: str
    kind: Literal["excel_cell", "clause", "case_fact", "neighbor_chunk"]
    subject_type: SubjectType
    subject_id: str
    case_id: int | None = None
    org_code: str | None = None
    building_id: int | None = None
    fact_version: int | None = None
    event_date: str | None = None
    verified: bool = True
    text_part: str | None = None
    allowed_summary: str | None = None
    allowed_grade: str | None = None
    edition_code: str | None = None
    clause_no: str | None = None
    page_no: int | None = None
    cell_ref: str | None = None
    field_label: str | None = None
    is_unknown_fact: bool = False
    fact_key: str | None = None
    # Optional structured fields populated only by authoritative evidence resolvers.
    fact_label: str | None = None
    fact_value: Any = None
    fact_verify_status: str | None = None
    historical_standard_raw: str | None = None


@dataclass(frozen=True)
class AbolishedEditionNotice:
    """Warning notice when a historical or cited standard edition is abolished."""

    edition_id: str
    status: str
    warning: str
    current_edition_id: str

    def to_dict(self) -> dict[str, str]:
        return {
            "edition_id": self.edition_id,
            "status": self.status,
            "warning": self.warning,
            "current_edition_id": self.current_edition_id,
        }


@dataclass(frozen=True)
class TrackReportSection:
    """Structured per-track section for ``s7_multitrack_v1``."""

    track: str
    track_label: str
    selected_editions: tuple[str, ...] = ()
    diagnostic_mode: str = "rule_only"
    reason_code: str = "rule_only_no_formal_backtest"
    hard_blocked: bool = False
    conclusion_summary: str = ""
    distribution: dict[str, float] | None = None
    n_eff: float | None = None
    sample_count: int | None = None
    backtest_status: str = "unverified"
    missing_materials: tuple[str, ...] = ()
    boundary_notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "track": self.track,
            "track_label": self.track_label,
            "selected_editions": list(self.selected_editions),
            "diagnostic_mode": self.diagnostic_mode,
            "reason_code": self.reason_code,
            "hard_blocked": self.hard_blocked,
            "conclusion_summary": self.conclusion_summary,
            "distribution": self.distribution,
            "n_eff": self.n_eff,
            "sample_count": self.sample_count,
            "backtest_status": self.backtest_status,
            "missing_materials": list(self.missing_materials),
            "boundary_notes": list(self.boundary_notes),
        }

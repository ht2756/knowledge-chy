"""Pure-Python data models for deterministic domain rules."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from core.ontology.emergency import EmergencyAssessment


@dataclass(frozen=True)
class EvidenceDescriptor:
    """Server-resolved descriptor of an evidence record for rule verification."""

    evidence_id: str
    kind: Literal["excel_cell", "clause", "case_fact", "neighbor_chunk"]
    verified: bool = True
    text_part: str | None = None
    subject_type: str = "current_case"
    subject_id: str = ""
    summary: str = ""
    event_date: str | None = None


@dataclass(frozen=True)
class AICandidateClaim:
    """Candidate assertion proposed by AI A/B before deterministic rule filtering."""

    claim_key: str
    finding: str
    evidence_ids: tuple[str, ...] = ()
    assertion_type: str = "general"
    subject_type: str = "current_case"
    subject_id: str = ""
    event_date: str | None = None
    agreed_by_both: bool = False


@dataclass(frozen=True)
class RejectedAIClaim:
    """An AI candidate claim rejected by deterministic rules (even if A & B agreed)."""

    claim_key: str
    finding: str
    reason_code: str
    reason_detail: str
    agreed_by_both: bool = False


@dataclass(frozen=True)
class TrackRuleVerdict:
    """Deterministic per-track diagnostic verdict when no formal backtest is active."""

    track: str
    hard_blocked: bool
    block_reasons: tuple[str, ...]
    exclusion_hits: tuple[str, ...]
    unknown_exclusions: tuple[str, ...]
    diagnostic_mode: Literal["rule_only", "rejected_unverified"]
    reason_code: str
    summary_text: str


@dataclass(frozen=True)
class CaseRuleEvaluation:
    """Full deterministic rule evaluation for a single- or multi-track case turn."""

    rule_version: str
    emergency_active: bool
    emergency_assessment: EmergencyAssessment
    hard_blocked: bool
    block_reasons: tuple[str, ...]
    exclusion_hits: tuple[str, ...]
    unknown_exclusions: tuple[str, ...]
    recurrence_status: Literal[
        "cannot_confirm",
        "not_recurrence",
        "verified_recurrence",
        "not_applicable",
    ]
    has_unverified_completion_self_claim: bool
    risk_conclusions: tuple[str, ...]
    missing_materials: tuple[str, ...]
    boundary_notes: tuple[str, ...]
    recommendations: tuple[str, ...]
    track_verdicts: dict[str, TrackRuleVerdict]
    accepted_ai_claims: tuple[AICandidateClaim, ...] = ()
    rejected_ai_claims: tuple[RejectedAIClaim, ...] = ()

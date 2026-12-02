"""Pure-Python deterministic rules engine for safety, exclusions, recurrence, and AI gates."""

from .engine import (
    RULE_VERSION,
    evaluate_case_rules,
    evaluate_emergency_priority,
    evaluate_recurrence_without_completion,
    evaluate_repair_fund_exclusions,
    extract_fact_map,
    validate_ai_claims_against_rules,
)
from .models import (
    AICandidateClaim,
    CaseRuleEvaluation,
    EvidenceDescriptor,
    RejectedAIClaim,
    TrackRuleVerdict,
)

__all__ = [
    "AICandidateClaim",
    "CaseRuleEvaluation",
    "EvidenceDescriptor",
    "RULE_VERSION",
    "RejectedAIClaim",
    "TrackRuleVerdict",
    "evaluate_case_rules",
    "evaluate_emergency_priority",
    "evaluate_recurrence_without_completion",
    "evaluate_repair_fund_exclusions",
    "extract_fact_map",
    "validate_ai_claims_against_rules",
]

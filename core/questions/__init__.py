"""Pure-Python controlled Q&A slots, intent detection, and Tier 1 / Tier 2 planner."""

from .extract import extract_facts_from_user_text
from .intent import (
    ALLOWED_INTENT_OPTIONS,
    detect_building_switch_intent,
    is_old_standard_request,
    resolve_intent,
)
from .models import (
    BuildingSwitchDetection,
    QuestionCard,
    QuestionOption,
    QuestionPlan,
    SlotGainInfo,
    SlotSpec,
    Tier2Candidate,
)
from .planner import (
    DEFAULT_MAX_QUESTIONS,
    DEFAULT_MAX_UNKNOWN_RATE,
    DEFAULT_MIN_N_EFF,
    compute_shannon_entropy,
    compute_slot_information_gain,
    pending_s3_questions,
    plan_questions,
)
from .slots import (
    ASSESSMENT_PURPOSE_SLOT,
    QUESTION_BY_ID,
    SLOT_BY_KEY,
    TIER1_QUESTIONS_DEF,
    TIER1_SLOTS,
    TIER2_SLOTS,
    UNKNOWN_ANSWER_OPTIONS,
    normalize_fact_answer,
    resolve_tracks_for_purpose,
)

__all__ = [
    # Models
    "BuildingSwitchDetection",
    "QuestionCard",
    "QuestionOption",
    "QuestionPlan",
    "SlotGainInfo",
    "SlotSpec",
    "Tier2Candidate",
    # Slots & S3 compat
    "ALLOWED_INTENT_OPTIONS",
    "ASSESSMENT_PURPOSE_SLOT",
    "QUESTION_BY_ID",
    "SLOT_BY_KEY",
    "TIER1_QUESTIONS_DEF",
    "TIER1_SLOTS",
    "TIER2_SLOTS",
    "UNKNOWN_ANSWER_OPTIONS",
    "normalize_fact_answer",
    "resolve_tracks_for_purpose",
    # Intent & building switch
    "detect_building_switch_intent",
    "extract_facts_from_user_text",
    "is_old_standard_request",
    "resolve_intent",
    # Planner & entropy gain
    "DEFAULT_MAX_QUESTIONS",
    "DEFAULT_MAX_UNKNOWN_RATE",
    "DEFAULT_MIN_N_EFF",
    "compute_shannon_entropy",
    "compute_slot_information_gain",
    "pending_s3_questions",
    "plan_questions",
]

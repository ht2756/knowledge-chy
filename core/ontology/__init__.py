"""Pure-Python building safety ontology, canonical vocabularies, and emergency hazard detection."""

from .emergency import (
    DISCLAIMER_TEXT,
    EMERGENCY_KEYWORDS,
    EMERGENCY_WARNING_TEXT,
    EmergencyAssessment,
    assess_emergency_danger,
    detect_active_emergency,
)
from .vocab import (
    CANONICAL_DEFECTS,
    CANONICAL_PARTS,
    CANONICAL_SEVERITIES,
    COMMON_PART_SET,
    LOAD_BEARING_PART_SET,
    UNKNOWN_CANONICAL_MAP,
    UNKNOWN_TOKENS,
    UnknownKind,
    is_common_part_name,
    is_load_bearing_part_name,
    is_unknown_value,
    normalize_answer_value,
    normalize_defect,
    normalize_grade_label,
    normalize_part,
    normalize_severity,
    normalize_unknown_kind,
)

__all__ = [
    # Vocabularies & normalization
    "CANONICAL_DEFECTS",
    "CANONICAL_PARTS",
    "CANONICAL_SEVERITIES",
    "COMMON_PART_SET",
    "LOAD_BEARING_PART_SET",
    "UNKNOWN_CANONICAL_MAP",
    "UNKNOWN_TOKENS",
    "UnknownKind",
    "is_common_part_name",
    "is_load_bearing_part_name",
    "is_unknown_value",
    "normalize_answer_value",
    "normalize_defect",
    "normalize_grade_label",
    "normalize_part",
    "normalize_severity",
    "normalize_unknown_kind",
    # Emergency detection
    "DISCLAIMER_TEXT",
    "EMERGENCY_KEYWORDS",
    "EMERGENCY_WARNING_TEXT",
    "EmergencyAssessment",
    "assess_emergency_danger",
    "detect_active_emergency",
]

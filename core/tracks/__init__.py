"""Public pure-Python API for ``core.tracks``."""

from .assign import assign_tracks
from .checklist import DEFAULT_CHECKLIST_PATH, get_checklist_items_for_track, load_tier1_checklist
from .grades import (
    DEFAULT_MAPPING_VERSION,
    REPAIR_FUND_CODE_MAP,
    SAFETY_AE_CODE_MAP,
    SAFETY_BH_BL_CODE_MAP,
    map_grade_for_track,
    map_repair_fund_grade,
    map_safety_grade,
)
from .models import (
    GradeMappingResult,
    GradeStatus,
    NormalizedBuildingAttrs,
    ReviewStatus,
    StandardAliasSeed,
    StandardEditionSeed,
    StandardMatchResult,
    StandardSeed,
    StandardSegment,
    Tier1Checklist,
    Tier1ChecklistItem,
    TrackAssignment,
    TrackName,
    TrackStandardRuleSeed,
)
from .normalize import (
    STRUCTURE_CODE_MAP,
    are_attributes_compatible,
    classify_build_year_era,
    extract_standard_candidates,
    normalize_build_year,
    normalize_building_attrs,
    normalize_floors_count,
    normalize_structure_type,
    resolve_edition_matches_matrix,
    split_standard_segments,
)
from .seeds import (
    BASIS_CODE_MAP,
    STANDARD_ALIAS_SEEDS,
    STANDARD_EDITION_SEEDS,
    STANDARDS_SEEDS,
    TRACK_STANDARD_RULE_SEEDS,
    get_seed_bundle,
)

__all__ = [
    # Models
    "GradeMappingResult",
    "GradeStatus",
    "NormalizedBuildingAttrs",
    "ReviewStatus",
    "StandardAliasSeed",
    "StandardEditionSeed",
    "StandardMatchResult",
    "StandardSeed",
    "StandardSegment",
    "Tier1Checklist",
    "Tier1ChecklistItem",
    "TrackAssignment",
    "TrackName",
    "TrackStandardRuleSeed",
    # Seeds
    "BASIS_CODE_MAP",
    "STANDARD_ALIAS_SEEDS",
    "STANDARD_EDITION_SEEDS",
    "STANDARDS_SEEDS",
    "TRACK_STANDARD_RULE_SEEDS",
    "get_seed_bundle",
    # Normalization & standard splitting
    "STRUCTURE_CODE_MAP",
    "are_attributes_compatible",
    "classify_build_year_era",
    "extract_standard_candidates",
    "normalize_build_year",
    "normalize_building_attrs",
    "normalize_floors_count",
    "normalize_structure_type",
    "resolve_edition_matches_matrix",
    "split_standard_segments",
    # Track assignment
    "assign_tracks",
    # Grade mapping
    "DEFAULT_MAPPING_VERSION",
    "REPAIR_FUND_CODE_MAP",
    "SAFETY_AE_CODE_MAP",
    "SAFETY_BH_BL_CODE_MAP",
    "map_grade_for_track",
    "map_repair_fund_grade",
    "map_safety_grade",
    # Tier 1 checklist
    "DEFAULT_CHECKLIST_PATH",
    "get_checklist_items_for_track",
    "load_tier1_checklist",
]

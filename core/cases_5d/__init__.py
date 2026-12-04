"""Pure-Python building blocks for the five-dimension (5D) case corpus.

The package is deliberately framework- and database-free: migration ``0012``
adds columns, while these modules own the deterministic rules that the ingest
pipeline and the retrieval layer share.
"""

from __future__ import annotations

from .chunker import (
    ObservationChunk,
    build_house_header,
    build_observations,
    classify_boilerplate,
    extract_defect_tags,
    has_label_leakage,
    rule_self_check,
    split_semantic_blocks,
    strip_rating_clauses,
)
from .columns import (
    COLUMN_SPECS,
    ColumnContractError,
    ColumnSpec,
    cell_value,
    column_index,
    row_to_dict,
    spec_for,
    validate_headers,
)
from .conclusions import (
    AXES,
    AxisConclusion,
    ConclusionInput,
    EditionResolution,
    classify_sample_sufficiency,
    conclusion_records,
    extract_conclusions,
    freshness_distribution,
    resolve_editions,
    summarize_row_editions,
)
from .gates import (
    GateDecision,
    GateSummary,
    IngestStatus,
    classify_ingest_status,
    summarize,
)
from .profile import ProfileInput, ProfileResult, build_profile

__all__ = [
    "AXES",
    "COLUMN_SPECS",
    "AxisConclusion",
    "ColumnContractError",
    "ColumnSpec",
    "ConclusionInput",
    "EditionResolution",
    "GateDecision",
    "GateSummary",
    "IngestStatus",
    "ObservationChunk",
    "ProfileInput",
    "ProfileResult",
    "build_house_header",
    "build_observations",
    "build_profile",
    "cell_value",
    "classify_boilerplate",
    "classify_ingest_status",
    "classify_sample_sufficiency",
    "column_index",
    "conclusion_records",
    "extract_conclusions",
    "extract_defect_tags",
    "freshness_distribution",
    "has_label_leakage",
    "resolve_editions",
    "row_to_dict",
    "rule_self_check",
    "spec_for",
    "split_semantic_blocks",
    "strip_rating_clauses",
    "summarize",
    "summarize_row_editions",
    "validate_headers",
]

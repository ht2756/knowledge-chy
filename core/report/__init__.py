"""Pure-Python Claim quadruple validation, controlled rendering, and S3/S7 report assembly."""

from .builder import (
    build_s3_report_json,
    build_s7_multitrack_report_json,
    render_clause_line,
    render_current_fact_line,
    render_neighbor_reference_line,
    render_self_history_line,
    resolve_abolished_edition_notices,
)
from .excel_conclusion import build_excel_conclusion
from .models import (
    DEFAULT_TEMPLATE_VERSION,
    S7_TEMPLATE_VERSION,
    TEMPLATE_REGISTRY,
    AbolishedEditionNotice,
    ClaimTuple,
    EvidenceRecord,
    ExportBlockedError,
    SubjectType,
    TemplateVersion,
    TrackReportSection,
)
from .validator import (
    ERROR_CODES,
    assert_no_forbidden_tokens,
    validate_claim,
    validate_claims,
    validate_template_version,
)

__all__ = [
    # Models & errors
    "AbolishedEditionNotice",
    "ClaimTuple",
    "DEFAULT_TEMPLATE_VERSION",
    "ERROR_CODES",
    "EvidenceRecord",
    "ExportBlockedError",
    "S7_TEMPLATE_VERSION",
    "SubjectType",
    "TEMPLATE_REGISTRY",
    "TemplateVersion",
    "TrackReportSection",
    # Validation
    "assert_no_forbidden_tokens",
    "validate_claim",
    "validate_claims",
    "validate_template_version",
    # Controlled rendering & builders
    "build_excel_conclusion",
    "build_s3_report_json",
    "build_s7_multitrack_report_json",
    "render_clause_line",
    "render_current_fact_line",
    "render_neighbor_reference_line",
    "render_self_history_line",
    "resolve_abolished_edition_notices",
]

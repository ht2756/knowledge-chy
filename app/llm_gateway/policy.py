"""Outbound boundary policy & server-verified input_scope enforcement."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal, Sequence

from .audit import InMemoryAuditStore, OutboundAuditRecord, utc_now

DEFAULT_POLICY_VERSION = "wave04-v1"

ALLOWED_SYNTHETIC_KINDS = frozenset({"synthetic"})
REAL_SOURCE_KINDS = frozenset(
    {
        "case_fact",
        "building_excerpt",
        "standard_clause",
        "neighbor_excerpt",
        "inspection_record",
    }
)


def get_policy_version() -> str:
    """Resolve active gateway policy version from environment, app.config, or default."""
    env_val = (os.environ.get("LLM_GATEWAY_POLICY_VERSION") or "").strip()
    if env_val:
        return env_val
    try:
        from app.config import get_settings

        return get_settings().llm_gateway_policy_version
    except Exception:
        return DEFAULT_POLICY_VERSION


class OutboundPolicyError(PermissionError):
    """Raised when an outbound request or offline bundle export violates boundary policy."""

    def __init__(self, reason_code: str, message: str, audit_record: OutboundAuditRecord) -> None:
        super().__init__(f"{reason_code}: {message}")
        self.reason_code = reason_code
        self.audit_record = audit_record


@dataclass(frozen=True)
class SourceProvenance:
    """Server-side provenance descriptor for each evidence/fact item in a bundle."""

    source_kind: str
    source_id: str
    server_origin: Literal["synthetic", "real", "derived", "unknown"]
    fields: frozenset[str]
    org_code: str | None = None
    server_provenance_verified: bool = True
    internal_read_only: bool = False
    self_reported_redacted: bool = False
    reviewed_safe: bool = False

    @classmethod
    def synthetic(
        cls,
        *,
        source_id: str,
        fields: Sequence[str],
        reviewed_safe: bool = True,
    ) -> "SourceProvenance":
        """Construct a server-verified synthetic provenance record."""
        return cls(
            source_kind="synthetic",
            source_id=source_id,
            server_origin="synthetic",
            fields=frozenset(fields),
            org_code=None,
            server_provenance_verified=True,
            internal_read_only=False,
            self_reported_redacted=False,
            reviewed_safe=reviewed_safe,
        )

    @classmethod
    def real_record(
        cls,
        *,
        source_kind: str,
        source_id: str,
        fields: Sequence[str],
        org_code: str,
        derived: bool = False,
        internal_read_only: bool = False,
        self_reported_redacted: bool = False,
        reviewed_safe: bool = True,
    ) -> "SourceProvenance":
        """Construct a server-verified provenance record for real/derived content."""
        if source_kind not in REAL_SOURCE_KINDS:
            raise ValueError(f"Unsupported real source_kind: {source_kind!r}")
        return cls(
            source_kind=source_kind,
            source_id=source_id,
            server_origin="derived" if derived else "real",
            fields=frozenset(fields),
            org_code=org_code,
            server_provenance_verified=True,
            internal_read_only=internal_read_only,
            self_reported_redacted=self_reported_redacted,
            reviewed_safe=reviewed_safe,
        )


@dataclass(frozen=True)
class OutboundAuthorization:
    """Server-issued authorization grant covering source, fields, purpose, recipient, and TTL."""

    auth_ref: str
    allowed_sources: frozenset[str]
    allowed_fields: frozenset[str]
    allowed_purposes: frozenset[str]
    allowed_recipients: frozenset[str]
    expires_at: datetime
    org_code: str | None = None
    allow_offline_export: bool = True
    revoked: bool = False


@dataclass(frozen=True)
class PolicyDecision:
    """Result of evaluating outbound policy on a set of server provenance items."""

    allowed: bool
    input_scope: str
    reason_code: str
    reason_detail: str
    auth_ref: str | None
    policy_version: str
    recipient: str
    purpose: str
    is_offline_export: bool
    audit_record: OutboundAuditRecord


def _normalize_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _reject(
    *,
    input_scope: str,
    reason_code: str,
    reason_detail: str,
    auth: OutboundAuthorization | None,
    recipient: str,
    purpose: str,
    case_id: int | None,
    bundle_sha256: str | None,
    is_offline_export: bool,
    policy_version: str,
    audit_store: InMemoryAuditStore | None,
) -> PolicyDecision:
    record = OutboundAuditRecord(
        input_scope=input_scope,
        auth_ref=auth.auth_ref if auth is not None else None,
        recipient=recipient,
        policy_version=policy_version,
        bundle_sha256=bundle_sha256,
        allowed=False,
        reason_code=reason_code,
        case_id=case_id,
        purpose=purpose,
        is_offline_export=is_offline_export,
    )
    if audit_store is not None:
        record = audit_store.record_outbound(record)
    return PolicyDecision(
        allowed=False,
        input_scope=input_scope,
        reason_code=reason_code,
        reason_detail=reason_detail,
        auth_ref=record.auth_ref,
        policy_version=policy_version,
        recipient=recipient,
        purpose=purpose,
        is_offline_export=is_offline_export,
        audit_record=record,
    )


def evaluate_outbound_policy(
    provenances: Sequence[SourceProvenance],
    *,
    recipient: str,
    purpose: str = "crosscheck_ab",
    authorization: OutboundAuthorization | None = None,
    case_id: int | None = None,
    bundle_sha256: str | None = None,
    is_offline_export: bool = False,
    now: datetime | None = None,
    policy_version: str | None = None,
    audit_store: InMemoryAuditStore | None = None,
) -> PolicyDecision:
    """Evaluate server provenance chain and authorization before request/export."""
    ver = policy_version or get_policy_version()
    current_time = _normalize_utc(now or utc_now())
    clean_recipient = (recipient or "").strip()
    clean_purpose = (purpose or "").strip()

    if not clean_recipient or not clean_purpose:
        return _reject(
            input_scope="unknown",
            reason_code="invalid_recipient_or_purpose",
            reason_detail="Recipient and purpose must be non-empty.",
            auth=authorization,
            recipient=clean_recipient or "<empty>",
            purpose=clean_purpose or "<empty>",
            case_id=case_id,
            bundle_sha256=bundle_sha256,
            is_offline_export=is_offline_export,
            policy_version=ver,
            audit_store=audit_store,
        )

    if not provenances:
        return _reject(
            input_scope="unknown",
            reason_code="empty_provenance_chain",
            reason_detail="At least one server-verified provenance item is required.",
            auth=authorization,
            recipient=clean_recipient,
            purpose=clean_purpose,
            case_id=case_id,
            bundle_sha256=bundle_sha256,
            is_offline_export=is_offline_export,
            policy_version=ver,
            audit_store=audit_store,
        )

    # 1. Inspect provenance chain for unknown / unverified / unreviewed / self-reported flags.
    has_synthetic = False
    real_items: list[SourceProvenance] = []

    for item in provenances:
        if not item.server_provenance_verified or item.server_origin == "unknown" or item.source_kind == "unknown":
            scope = "mixed_unauthorized" if (has_synthetic or real_items) else "unknown_provenance"
            return _reject(
                input_scope=scope,
                reason_code="unknown_provenance",
                reason_detail="Unverified or unknown source provenance cannot leave boundary.",
                auth=authorization,
                recipient=clean_recipient,
                purpose=clean_purpose,
                case_id=case_id,
                bundle_sha256=bundle_sha256,
                is_offline_export=is_offline_export,
                policy_version=ver,
                audit_store=audit_store,
            )

        if not item.reviewed_safe:
            scope = "unauthorized_real" if item.server_origin != "synthetic" else "synthetic"
            return _reject(
                input_scope=scope,
                reason_code="unreviewed_free_text_rejected",
                reason_detail="Unreviewed free text or unvetted item cannot leave boundary.",
                auth=authorization,
                recipient=clean_recipient,
                purpose=clean_purpose,
                case_id=case_id,
                bundle_sha256=bundle_sha256,
                is_offline_export=is_offline_export,
                policy_version=ver,
                audit_store=audit_store,
            )

        is_synth = item.server_origin == "synthetic" and item.source_kind in ALLOWED_SYNTHETIC_KINDS
        if is_synth:
            if item.self_reported_redacted:
                return _reject(
                    input_scope="unknown_provenance",
                    reason_code="self_reported_redaction_rejected",
                    reason_detail="Self-reported redaction flag on synthetic item is invalid.",
                    auth=authorization,
                    recipient=clean_recipient,
                    purpose=clean_purpose,
                    case_id=case_id,
                    bundle_sha256=bundle_sha256,
                    is_offline_export=is_offline_export,
                    policy_version=ver,
                    audit_store=audit_store,
                )
            has_synthetic = True
        else:
            if item.source_kind not in REAL_SOURCE_KINDS:
                return _reject(
                    input_scope="unknown_provenance",
                    reason_code="unknown_provenance",
                    reason_detail="Unrecognized source_kind is rejected.",
                    auth=authorization,
                    recipient=clean_recipient,
                    purpose=clean_purpose,
                    case_id=case_id,
                    bundle_sha256=bundle_sha256,
                    is_offline_export=is_offline_export,
                    policy_version=ver,
                    audit_store=audit_store,
                )
            real_items.append(item)

    # Pure synthetic path (no real or derived items mixed in).
    if has_synthetic and not real_items:
        record = OutboundAuditRecord(
            input_scope="synthetic",
            auth_ref=None,
            recipient=clean_recipient,
            policy_version=ver,
            bundle_sha256=bundle_sha256,
            allowed=True,
            reason_code="ok",
            case_id=case_id,
            purpose=clean_purpose,
            is_offline_export=is_offline_export,
        )
        if audit_store is not None:
            record = audit_store.record_outbound(record)
        return PolicyDecision(
            allowed=True,
            input_scope="synthetic",
            reason_code="ok",
            reason_detail="All inputs verified synthetic.",
            auth_ref=None,
            policy_version=ver,
            recipient=clean_recipient,
            purpose=clean_purpose,
            is_offline_export=is_offline_export,
            audit_record=record,
        )

    # Real or derived content present (possibly mixed with synthetic).
    scope_on_reject = "mixed_unauthorized" if has_synthetic else "unauthorized_real"

    if any(item.internal_read_only for item in real_items):
        return _reject(
            input_scope=scope_on_reject,
            reason_code="internal_read_only_not_outbound_authorized",
            reason_detail="Org-internal read permission does not grant outbound LLM or export access.",
            auth=authorization,
            recipient=clean_recipient,
            purpose=clean_purpose,
            case_id=case_id,
            bundle_sha256=bundle_sha256,
            is_offline_export=is_offline_export,
            policy_version=ver,
            audit_store=audit_store,
        )

    if any(item.self_reported_redacted for item in real_items):
        return _reject(
            input_scope=scope_on_reject,
            reason_code="self_reported_redaction_rejected",
            reason_detail="Self-reported redaction cannot substitute for server-verified redaction and outbound authorization.",
            auth=authorization,
            recipient=clean_recipient,
            purpose=clean_purpose,
            case_id=case_id,
            bundle_sha256=bundle_sha256,
            is_offline_export=is_offline_export,
            policy_version=ver,
            audit_store=audit_store,
        )

    if authorization is None:
        return _reject(
            input_scope=scope_on_reject,
            reason_code="missing_outbound_authorization",
            reason_detail="Real or derived content requires explicit outbound authorization.",
            auth=None,
            recipient=clean_recipient,
            purpose=clean_purpose,
            case_id=case_id,
            bundle_sha256=bundle_sha256,
            is_offline_export=is_offline_export,
            policy_version=ver,
            audit_store=audit_store,
        )

    if authorization.revoked:
        return _reject(
            input_scope=scope_on_reject,
            reason_code="authorization_revoked",
            reason_detail="Outbound authorization grant has been revoked.",
            auth=authorization,
            recipient=clean_recipient,
            purpose=clean_purpose,
            case_id=case_id,
            bundle_sha256=bundle_sha256,
            is_offline_export=is_offline_export,
            policy_version=ver,
            audit_store=audit_store,
        )

    if _normalize_utc(authorization.expires_at) <= current_time:
        return _reject(
            input_scope=scope_on_reject,
            reason_code="authorization_expired",
            reason_detail="Outbound authorization grant has expired.",
            auth=authorization,
            recipient=clean_recipient,
            purpose=clean_purpose,
            case_id=case_id,
            bundle_sha256=bundle_sha256,
            is_offline_export=is_offline_export,
            policy_version=ver,
            audit_store=audit_store,
        )

    if clean_purpose not in authorization.allowed_purposes:
        return _reject(
            input_scope=scope_on_reject,
            reason_code="authorization_purpose_mismatch",
            reason_detail="Authorization grant does not cover the requested purpose.",
            auth=authorization,
            recipient=clean_recipient,
            purpose=clean_purpose,
            case_id=case_id,
            bundle_sha256=bundle_sha256,
            is_offline_export=is_offline_export,
            policy_version=ver,
            audit_store=audit_store,
        )

    if clean_recipient not in authorization.allowed_recipients:
        return _reject(
            input_scope=scope_on_reject,
            reason_code="authorization_recipient_mismatch",
            reason_detail="Authorization grant does not cover the target recipient.",
            auth=authorization,
            recipient=clean_recipient,
            purpose=clean_purpose,
            case_id=case_id,
            bundle_sha256=bundle_sha256,
            is_offline_export=is_offline_export,
            policy_version=ver,
            audit_store=audit_store,
        )

    if is_offline_export and not authorization.allow_offline_export:
        return _reject(
            input_scope=scope_on_reject,
            reason_code="offline_export_not_authorized",
            reason_detail="Authorization grant does not permit offline bundle export.",
            auth=authorization,
            recipient=clean_recipient,
            purpose=clean_purpose,
            case_id=case_id,
            bundle_sha256=bundle_sha256,
            is_offline_export=is_offline_export,
            policy_version=ver,
            audit_store=audit_store,
        )

    for item in real_items:
        source_covered = (
            item.source_kind in authorization.allowed_sources
            or item.source_id in authorization.allowed_sources
        )
        if not source_covered:
            return _reject(
                input_scope=scope_on_reject,
                reason_code="mixed_unauthorized_source" if len(provenances) > 1 else "authorization_source_mismatch",
                reason_detail="Authorization grant does not cover one or more source records.",
                auth=authorization,
                recipient=clean_recipient,
                purpose=clean_purpose,
                case_id=case_id,
                bundle_sha256=bundle_sha256,
                is_offline_export=is_offline_export,
                policy_version=ver,
                audit_store=audit_store,
            )

        if authorization.org_code is not None and item.org_code != authorization.org_code:
            return _reject(
                input_scope=scope_on_reject,
                reason_code="authorization_org_mismatch",
                reason_detail="Authorization org_code does not match record org_code.",
                auth=authorization,
                recipient=clean_recipient,
                purpose=clean_purpose,
                case_id=case_id,
                bundle_sha256=bundle_sha256,
                is_offline_export=is_offline_export,
                policy_version=ver,
                audit_store=audit_store,
            )

        if not item.fields or not item.fields.issubset(authorization.allowed_fields):
            return _reject(
                input_scope=scope_on_reject,
                reason_code="authorization_fields_mismatch",
                reason_detail="Authorization grant does not cover all fields in the payload.",
                auth=authorization,
                recipient=clean_recipient,
                purpose=clean_purpose,
                case_id=case_id,
                bundle_sha256=bundle_sha256,
                is_offline_export=is_offline_export,
                policy_version=ver,
                audit_store=audit_store,
            )

    record = OutboundAuditRecord(
        input_scope="authorized_redacted",
        auth_ref=authorization.auth_ref,
        recipient=clean_recipient,
        policy_version=ver,
        bundle_sha256=bundle_sha256,
        allowed=True,
        reason_code="ok",
        case_id=case_id,
        purpose=clean_purpose,
        is_offline_export=is_offline_export,
    )
    if audit_store is not None:
        record = audit_store.record_outbound(record)

    return PolicyDecision(
        allowed=True,
        input_scope="authorized_redacted",
        reason_code="ok",
        reason_detail="Outbound authorization verified across source, fields, purpose, recipient, and TTL.",
        auth_ref=authorization.auth_ref,
        policy_version=ver,
        recipient=clean_recipient,
        purpose=clean_purpose,
        is_offline_export=is_offline_export,
        audit_record=record,
    )

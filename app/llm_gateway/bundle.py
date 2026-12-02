"""Allowlist evidence bundle reconstruction, leak scanning, and offline bundle I/O."""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Literal, Sequence

from core.questions import SLOT_BY_KEY

from .audit import InMemoryAuditStore, OutboundAuditRecord, sha256_canonical, utc_now
from .policy import (
    OutboundAuthorization,
    OutboundPolicyError,
    PolicyDecision,
    SourceProvenance,
    evaluate_outbound_policy,
)

BUNDLE_SCHEMA_VERSION = "llm-bundle-v2"

FORBIDDEN_OUTBOUND_KEYS = frozenset(
    {
        "case_id",
        "building_id",
        "zhuang_id",
        "unique_code",
        "raw_id",
        "org_code",
        "address",
        "building_address",
        "source_file",
        "pdf_path",
        "docx_path",
        "target_ref",
        "mapping_table",
        "provenance_map",
        "reasoning_content",
        "password_hash",
    }
)

_FILE_PATH_RE = re.compile(
    r"(?:/Users/|/home/|/var/|/tmp/|/data/|[A-Za-z]:\\|[\w./-]+\.(?:xlsx|xls|pdf|docx|doc|csv))",
    re.IGNORECASE,
)
_ADDRESS_RE = re.compile(
    r"(?:[\u4e00-\u9fa5]{1,12}(?:区|县)[\u4e00-\u9fa5]{1,16}(?:路|街|道|巷|胡同)\s*\d+号|"
    r"[\u4e00-\u9fa5]{2,15}(?:小区|家园|公寓|苑|里)\s*\d+号?楼(?:\d+单元)?)"
)
_PHONE_RE = re.compile(r"(?<![0-9A-Za-z])1[3-9]\d{9}(?![0-9A-Za-z])")
_IDCARD_RE = re.compile(r"(?<![0-9A-Za-z])\d{17}[\dXx](?![0-9A-Za-z])")
_INTERNAL_KEY_TEXT_RE = re.compile(
    r"\b(?:building_id|zhuang_id|unique_code|raw_id|case_id|target_ref|provenance_map|mapping_table)\b",
    re.IGNORECASE,
)

ALLOWED_FACT_VALUE_TYPES = (str, int, float, bool)


@dataclass(frozen=True)
class SupportedAssertion:
    """Server-reviewed statement supported by this exact evidence object and date.

    Never populate this from model output. Real sources must separately authorize
    the supported_assertions field; ordinary extracts do not establish causation.
    """

    finding: str
    assertion_type: Literal["general", "cause_inference", "completion_confirmed", "recurrence_confirmed"]


@dataclass(frozen=True)
class UnknownItemInput:
    text: str
    provenance: SourceProvenance


@dataclass(frozen=True)
class FactInput:
    """Server-side fact candidate to be allowlist-projected into an outbound bundle."""

    fact_key: str
    fact_value: Any
    verify_status: Literal["confirmed", "unknown"]
    internal_evidence_id: str
    provenance: SourceProvenance
    event_date: str | None = None
    subject_ref: str = "subject_current"
    supported_assertions: tuple[SupportedAssertion, ...] = ()


@dataclass(frozen=True)
class CellExcerptInput:
    """Server-side cell excerpt candidate to be allowlist-projected."""

    subject_role: Literal["self_history", "neighbor_reference"]
    subject_alias: str
    field_label: str
    excerpt: str
    internal_evidence_id: str
    provenance: SourceProvenance
    event_date: str | None = None
    supported_assertions: tuple[SupportedAssertion, ...] = ()


@dataclass(frozen=True)
class ClauseLocatorInput:
    """Verified standard clause locator to be allowlist-projected."""

    edition_code: str
    clause_no: str
    text_part: str
    citable: bool
    transcription_verified: bool
    internal_evidence_id: str
    provenance: SourceProvenance
    page_from: int | None = None
    page_to: int | None = None
    clause_excerpt: str | None = None


@dataclass(frozen=True)
class BundleBuildRequest:
    """Complete server-side input for freezing an evidence bundle."""

    case_id: int
    publish_id: int | None
    fact_version: int
    track: str
    facts: Sequence[FactInput] = ()
    unknown_items: Sequence[str | UnknownItemInput] = ()
    cell_excerpts: Sequence[CellExcerptInput] = ()
    clauses: Sequence[ClauseLocatorInput] = ()
    forbidden_tokens: Sequence[str] = ()


@dataclass(frozen=True)
class FrozenOutboundBundle:
    """Frozen bundle: outbound payload (safe to send/export) + server-only provenance map."""

    bundle_id: str
    bundle_sha256: str
    case_id: int
    publish_id: int | None
    fact_version: int
    track: str
    input_scope: str
    auth_ref: str | None
    policy_version: str
    recipient: str
    purpose: str
    outbound_payload: dict[str, Any]
    provenance_map: dict[str, dict[str, Any]]
    valid_evidence_ids: frozenset[str]
    valid_subjects: frozenset[str]
    known_event_dates: dict[str, str]
    audit_record: OutboundAuditRecord
    provenances: tuple[SourceProvenance, ...] = ()


def revalidate_outbound_bundle(
    bundle: FrozenOutboundBundle,
    *,
    recipient: str,
    purpose: str,
    authorization: OutboundAuthorization | None = None,
    is_offline_export: bool = False,
    audit_store: InMemoryAuditStore | None = None,
) -> OutboundAuditRecord:
    """Check live authorization and exact bytes immediately before a boundary action."""
    decision = evaluate_outbound_policy(
        bundle.provenances, recipient=recipient, purpose=purpose,
        authorization=authorization, case_id=bundle.case_id,
        bundle_sha256=bundle.bundle_sha256, is_offline_export=is_offline_export,
        audit_store=None,
    )
    record = replace(decision.audit_record, track=bundle.track, fact_version=bundle.fact_version,
                     publish_id=bundle.publish_id)
    if authorization is not None and authorization.auth_ref != bundle.auth_ref:
        record = replace(record, allowed=False, reason_code="authorization_reference_mismatch")
    if audit_store is not None:
        record = audit_store.record_outbound(record)
    if not record.allowed:
        raise OutboundPolicyError(record.reason_code, decision.reason_detail, record)
    if sha256_canonical(bundle.outbound_payload) != bundle.bundle_sha256:
        raise ValueError("frozen_bundle_digest_mismatch")
    if bundle.outbound_payload.get("fact_version") != bundle.fact_version:
        raise ValueError("frozen_bundle_version_mismatch")
    return record


def _sanitize_scalar_or_unknown(value: Any) -> Any:
    if value is None:
        return "unknown"
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        return stripped if stripped else "unknown"
    if isinstance(value, dict) and set(value.keys()) <= {"value", "status"}:
        return _sanitize_scalar_or_unknown(value.get("value"))
    raise ValueError("Unsupported non-scalar fact value in outbound allowlist")


def _normalize_event_date(raw: str | None) -> str:
    if raw is None:
        return "unknown"
    text = str(raw).strip()
    return text if text else "unknown"


def _scan_text_for_leaks(text: str, forbidden_tokens: Sequence[str]) -> str | None:
    if _FILE_PATH_RE.search(text):
        return "file_path_detected"
    if _ADDRESS_RE.search(text):
        return "address_detected"
    if _PHONE_RE.search(text):
        return "phone_number_detected"
    if _IDCARD_RE.search(text):
        return "id_number_detected"
    if _INTERNAL_KEY_TEXT_RE.search(text):
        return "internal_key_reference_detected"
    for token in forbidden_tokens:
        clean = (token or "").strip()
        if not clean:
            continue
        if len(clean) >= 3:
            if clean in text:
                return "forbidden_identifier_detected"
        else:
            if re.search(rf"(?<![A-Za-z0-9_]){re.escape(clean)}(?![A-Za-z0-9_])", text):
                return "forbidden_identifier_detected"
    return None


def assert_no_outbound_leak(
    payload: Any,
    *,
    forbidden_tokens: Sequence[str] = (),
) -> None:
    """Defense-in-depth scan verifying zero forbidden keys or sensitive values in payload."""
    if isinstance(payload, dict):
        for k, v in payload.items():
            key_str = str(k)
            if key_str.lower() in FORBIDDEN_OUTBOUND_KEYS:
                raise ValueError(f"forbidden_key_in_outbound_payload:{key_str}")
            assert_no_outbound_leak(v, forbidden_tokens=forbidden_tokens)
    elif isinstance(payload, list):
        for item in payload:
            assert_no_outbound_leak(item, forbidden_tokens=forbidden_tokens)
    elif isinstance(payload, str):
        issue = _scan_text_for_leaks(payload, forbidden_tokens)
        if issue is not None:
            raise ValueError(issue)


def _record_leak_rejection(
    *,
    case_id: int,
    track: str | None,
    fact_version: int | None,
    publish_id: int | None,
    input_scope: str,
    authorization: OutboundAuthorization | None,
    recipient: str,
    purpose: str,
    is_offline_export: bool,
    policy_version: str,
    reason_code: str,
    audit_store: InMemoryAuditStore | None,
) -> OutboundAuditRecord:
    rec = OutboundAuditRecord(
        input_scope=input_scope,
        auth_ref=authorization.auth_ref if authorization is not None else None,
        recipient=recipient,
        policy_version=policy_version,
        bundle_sha256=None,
        allowed=False,
        reason_code=reason_code,
        case_id=case_id,
        track=track,
        fact_version=fact_version,
        publish_id=publish_id,
        purpose=purpose,
        is_offline_export=is_offline_export,
    )
    if audit_store is not None:
        rec = audit_store.record_outbound(rec)
    return rec


def build_frozen_bundle(
    request: BundleBuildRequest,
    *,
    recipient: str,
    purpose: str = "crosscheck_ab",
    authorization: OutboundAuthorization | None = None,
    is_offline_export: bool = False,
    audit_store: InMemoryAuditStore | None = None,
    policy_version: str | None = None,
) -> FrozenOutboundBundle:
    """Validate provenance/authorization and allowlist-reconstruct a frozen outbound bundle."""
    provenances: list[SourceProvenance] = []
    provenances.extend(item.provenance for item in request.facts)
    provenances.extend(item.provenance for item in request.cell_excerpts)
    provenances.extend(item.provenance for item in request.clauses)
    for item in request.unknown_items:
        if isinstance(item, UnknownItemInput):
            provenances.append(item.provenance)

    decision: PolicyDecision = evaluate_outbound_policy(
        provenances,
        recipient=recipient,
        purpose=purpose,
        authorization=authorization,
        case_id=request.case_id,
        is_offline_export=is_offline_export,
        policy_version=policy_version,
        audit_store=None,  # Record after payload digest / leak validation so sha256 is accurate.
    )
    if not decision.allowed:
        rec = OutboundAuditRecord(
            input_scope=decision.audit_record.input_scope,
            auth_ref=decision.audit_record.auth_ref,
            recipient=decision.audit_record.recipient,
            policy_version=decision.audit_record.policy_version,
            bundle_sha256=decision.audit_record.bundle_sha256,
            allowed=False,
            reason_code=decision.audit_record.reason_code,
            case_id=request.case_id,
            track=request.track.strip(),
            fact_version=request.fact_version,
            publish_id=request.publish_id,
            purpose=decision.purpose,
            is_offline_export=is_offline_export,
        )
        if audit_store is not None:
            rec = audit_store.record_outbound(rec)
        raise OutboundPolicyError(decision.reason_code, decision.reason_detail, rec)

    invalid_unknown = any(
        (isinstance(item, str) and item not in SLOT_BY_KEY)
        or (isinstance(item, UnknownItemInput) and "unknown_items" not in item.provenance.fields)
        or not isinstance(item, (str, UnknownItemInput))
        for item in request.unknown_items
    )
    invalid_assertions = any(
        item.supported_assertions and (
            "supported_assertions" not in item.provenance.fields
            or any(a.assertion_type not in {"general", "cause_inference", "completion_confirmed", "recurrence_confirmed"}
                   or not a.finding.strip() for a in item.supported_assertions)
        )
        for item in (*request.facts, *request.cell_excerpts)
    )
    if invalid_unknown or invalid_assertions:
        reason = "unknown_item_not_authorized" if invalid_unknown else "assertion_not_authorized"
        rec = _record_leak_rejection(
            case_id=request.case_id, track=request.track, fact_version=request.fact_version,
            publish_id=request.publish_id, input_scope=decision.input_scope,
            authorization=authorization, recipient=recipient, purpose=purpose,
            is_offline_export=is_offline_export, policy_version=decision.policy_version,
            reason_code=reason, audit_store=audit_store,
        )
        raise OutboundPolicyError(reason, "Uncontrolled or unauthorised outbound field.", rec)

    # Validate clause verification rules and safe fields before constructing allowlist payload.
    for clause in request.clauses:
        if not clause.citable or not clause.transcription_verified or clause.text_part != "正文":
            rec = _record_leak_rejection(
                case_id=request.case_id,
                track=request.track.strip(),
                fact_version=request.fact_version,
                publish_id=request.publish_id,
                input_scope=decision.input_scope,
                authorization=authorization,
                recipient=decision.recipient,
                purpose=decision.purpose,
                is_offline_export=is_offline_export,
                policy_version=decision.policy_version,
                reason_code="unverified_clause_rejected",
                audit_store=audit_store,
            )
            raise OutboundPolicyError(
                "unverified_clause_rejected",
                "Only verified citable 正文 clauses may enter outbound bundle.",
                rec,
            )

    # Reject any subject alias that looks like a raw internal key or real address.
    for excerpt in request.cell_excerpts:
        if not excerpt.subject_alias or _INTERNAL_KEY_TEXT_RE.search(excerpt.subject_alias):
            rec = _record_leak_rejection(
                case_id=request.case_id,
                track=request.track.strip(),
                fact_version=request.fact_version,
                publish_id=request.publish_id,
                input_scope=decision.input_scope,
                authorization=authorization,
                recipient=decision.recipient,
                purpose=decision.purpose,
                is_offline_export=is_offline_export,
                policy_version=decision.policy_version,
                reason_code="invalid_subject_alias",
                audit_store=audit_store,
            )
            raise OutboundPolicyError("invalid_subject_alias", "Excerpt alias violates redaction rules.", rec)

    # Reconstruct strictly allowlisted outbound fields with bundle-local temporary evidence IDs.
    ev_counter = 0
    provenance_map: dict[str, dict[str, Any]] = {}
    known_event_dates: dict[str, str] = {}
    valid_subjects: set[str] = {"subject_current"}

    def _next_ev_id() -> str:
        nonlocal ev_counter
        ev_counter += 1
        return f"ev_{ev_counter:02d}"

    facts_out: list[dict[str, Any]] = []
    for fact in request.facts:
        ev_ref = _next_ev_id()
        safe_val = (
            "unknown"
            if fact.verify_status == "unknown"
            else _sanitize_scalar_or_unknown(fact.fact_value)
        )
        safe_date = _normalize_event_date(fact.event_date)
        subj = fact.subject_ref.strip() or "subject_current"
        valid_subjects.add(subj)
        known_event_dates[ev_ref] = safe_date
        known_event_dates[fact.fact_key] = safe_date
        facts_out.append(
            {
                "evidence_ref": ev_ref,
                "fact_key": fact.fact_key.strip(),
                "value": safe_val,
                "status": fact.verify_status,
                "subject_ref": subj,
                "event_date": safe_date,
                "supported_assertions": [
                    {"finding": a.finding.strip(), "assertion_type": a.assertion_type}
                    for a in fact.supported_assertions
                ],
            }
        )
        provenance_map[ev_ref] = {
            "internal_evidence_id": fact.internal_evidence_id,
            "source_kind": fact.provenance.source_kind,
            "source_id": fact.provenance.source_id,
            "subject_type": "current_case",
        }

    excerpts_out: list[dict[str, Any]] = []
    for ex in request.cell_excerpts:
        ev_ref = _next_ev_id()
        safe_date = _normalize_event_date(ex.event_date)
        subj = ex.subject_alias.strip()
        valid_subjects.add(subj)
        known_event_dates[ev_ref] = safe_date
        excerpts_out.append(
            {
                "evidence_ref": ev_ref,
                "subject_role": ex.subject_role,
                "subject_ref": subj,
                "field_label": ex.field_label.strip(),
                "excerpt": ex.excerpt.strip(),
                "event_date": safe_date,
                "supported_assertions": [
                    {"finding": a.finding.strip(), "assertion_type": a.assertion_type}
                    for a in ex.supported_assertions
                ],
            }
        )
        provenance_map[ev_ref] = {
            "internal_evidence_id": ex.internal_evidence_id,
            "source_kind": ex.provenance.source_kind,
            "source_id": ex.provenance.source_id,
            "subject_type": ex.subject_role,
        }

    clauses_out: list[dict[str, Any]] = []
    for cl in request.clauses:
        ev_ref = _next_ev_id()
        known_event_dates[ev_ref] = "unknown"
        clause_entry: dict[str, Any] = {
            "evidence_ref": ev_ref,
            "edition_code": cl.edition_code.strip(),
            "clause_no": cl.clause_no.strip(),
            "text_part": cl.text_part,
            "page_from": cl.page_from,
            "page_to": cl.page_to,
        }
        if cl.clause_excerpt:
            clause_entry["clause_excerpt"] = cl.clause_excerpt.strip()
        clauses_out.append(clause_entry)
        valid_subjects.add(f"{cl.edition_code.strip()}:{cl.clause_no.strip()}")
        provenance_map[ev_ref] = {
            "internal_evidence_id": cl.internal_evidence_id,
            "source_kind": cl.provenance.source_kind,
            "source_id": cl.provenance.source_id,
            "subject_type": "standard_clause",
        }

    unknowns_out = [u.text.strip() if isinstance(u, UnknownItemInput) else u for u in request.unknown_items]

    core_payload = {
        "schema_version": BUNDLE_SCHEMA_VERSION,
        "track": request.track.strip(),
        "fact_version": int(request.fact_version),
        "input_scope": decision.input_scope,
        "subject_ref": "subject_current",
        "facts": facts_out,
        "unknown_items": unknowns_out,
        "cell_excerpts": excerpts_out,
        "verified_clauses": clauses_out,
    }
    pre_sha = sha256_canonical({
        "case_id": request.case_id, "publish_id": request.publish_id, "payload": core_payload,
    })
    bundle_id = f"bnd_{pre_sha[:16]}"
    outbound_payload = {
        "bundle_id": bundle_id,
        **core_payload,
    }

    try:
        assert_no_outbound_leak(outbound_payload, forbidden_tokens=request.forbidden_tokens)
    except ValueError as exc:
        rec = _record_leak_rejection(
            case_id=request.case_id,
            track=request.track.strip(),
            fact_version=request.fact_version,
            publish_id=request.publish_id,
            input_scope=decision.input_scope,
            authorization=authorization,
            recipient=decision.recipient,
            purpose=decision.purpose,
            is_offline_export=is_offline_export,
            policy_version=decision.policy_version,
            reason_code=f"leak_blocked:{exc}",
            audit_store=audit_store,
        )
        raise OutboundPolicyError("leak_blocked", f"Allowlist leak check failed: {exc}", rec) from None

    bundle_sha256 = sha256_canonical(outbound_payload)
    audit_record = OutboundAuditRecord(
        input_scope=decision.input_scope,
        auth_ref=decision.auth_ref,
        recipient=decision.recipient,
        policy_version=decision.policy_version,
        bundle_sha256=bundle_sha256,
        allowed=True,
        reason_code="ok",
        case_id=request.case_id,
        track=request.track.strip(),
        fact_version=request.fact_version,
        publish_id=request.publish_id,
        purpose=decision.purpose,
        is_offline_export=is_offline_export,
    )
    if audit_store is not None:
        audit_record = audit_store.record_outbound(audit_record)

    return FrozenOutboundBundle(
        bundle_id=bundle_id,
        bundle_sha256=bundle_sha256,
        case_id=request.case_id,
        publish_id=request.publish_id,
        fact_version=request.fact_version,
        track=request.track.strip(),
        input_scope=decision.input_scope,
        auth_ref=decision.auth_ref,
        policy_version=decision.policy_version,
        recipient=decision.recipient,
        purpose=decision.purpose,
        outbound_payload=outbound_payload,
        provenance_map=provenance_map,
        valid_evidence_ids=frozenset(provenance_map.keys()),
        valid_subjects=frozenset(valid_subjects),
        known_event_dates=known_event_dates,
        audit_record=audit_record,
        provenances=tuple(provenances),
    )


def export_offline_bundle(
    request: BundleBuildRequest,
    output_path: Path,
    *,
    recipient: str = "offline_bundle",
    purpose: str = "crosscheck_ab",
    authorization: OutboundAuthorization | None = None,
    audit_store: InMemoryAuditStore | None = None,
    policy_version: str | None = None,
    authorization_resolver: Callable[[str], OutboundAuthorization | None] | None = None,
) -> FrozenOutboundBundle:
    """Policy-check, build, and atomically write an offline evidence bundle to disk.

    If policy or allowlist validation fails, raises OutboundPolicyError and writes ZERO files.
    """
    frozen = build_frozen_bundle(
        request,
        recipient=recipient,
        purpose=purpose,
        authorization=authorization,
        is_offline_export=True,
        audit_store=audit_store,
        policy_version=policy_version,
    )
    envelope = {
        "schema_version": BUNDLE_SCHEMA_VERSION,
        "bundle_sha256": frozen.bundle_sha256,
        "input_scope": frozen.input_scope,
        "auth_ref": frozen.auth_ref,
        "policy_version": frozen.policy_version,
        "recipient": frozen.recipient,
        "purpose": frozen.purpose,
        "exported_at": utc_now().isoformat(),
        "outbound_payload": frozen.outbound_payload,
    }
    assert_no_outbound_leak(envelope, forbidden_tokens=request.forbidden_tokens)

    encoded = (json.dumps(envelope, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    current_auth = authorization_resolver(frozen.auth_ref) if authorization_resolver and frozen.auth_ref else authorization
    revalidate_outbound_bundle(
        frozen, recipient=recipient, purpose=purpose, authorization=current_auth,
        is_offline_export=True, audit_store=audit_store,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output_path.parent, delete=False) as tmp:
        try:
            tmp.write(encoded)
            tmp.flush()
            os.replace(tmp.name, output_path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    return frozen


def load_offline_bundle(
    bundle_path: Path,
    *,
    expected_sha256: str | None = None,
    forbidden_tokens: Sequence[str] = (),
) -> dict[str, Any]:
    """Load and verify an offline evidence bundle (digest, scope, and leak check)."""
    raw = json.loads(bundle_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("invalid_offline_bundle_format")
    payload = raw.get("outbound_payload")
    embedded_sha = raw.get("bundle_sha256")
    scope = raw.get("input_scope")
    if not isinstance(payload, dict) or not isinstance(embedded_sha, str):
        raise ValueError("invalid_offline_bundle_fields")
    if scope not in {"synthetic", "authorized_redacted"}:
        raise ValueError("invalid_offline_bundle_scope")

    computed = sha256_canonical(payload)
    if computed != embedded_sha:
        raise ValueError("bundle_sha256_mismatch")
    if expected_sha256 is not None and computed != expected_sha256:
        raise ValueError("bundle_sha256_unexpected")
    assert_no_outbound_leak(raw, forbidden_tokens=forbidden_tokens)
    return raw

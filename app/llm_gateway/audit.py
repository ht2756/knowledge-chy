"""Sanitized outbound audit and crosscheck persistence helpers."""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import Connection, text

logger = logging.getLogger("app.llm_gateway")

FORBIDDEN_AUDIT_KEYS = frozenset(
    {
        "prompt",
        "raw_prompt",
        "system_prompt",
        "user_prompt",
        "messages",
        "content",
        "raw_content",
        "raw_response",
        "response_text",
        "sensitive_text",
        "reasoning_content",
        "thinking",
        "building_id",
        "zhuang_id",
        "unique_code",
        "raw_id",
        "address",
        "source_file",
        "provenance_map",
    }
)


def utc_now() -> datetime:
    """Return current UTC timestamp."""
    return datetime.now(timezone.utc)


def sha256_canonical(obj: Any) -> str:
    """Compute SHA-256 hex digest of a canonical JSON value."""
    encoded = json.dumps(
        obj,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def strip_forbidden_audit_fields(payload: Any) -> Any:
    """Recursively strip forbidden prompt/body/reasoning keys from audit payloads."""
    if isinstance(payload, dict):
        cleaned: dict[str, Any] = {}
        for k, v in payload.items():
            key_lower = str(k).lower()
            if key_lower in FORBIDDEN_AUDIT_KEYS or "reasoning_content" in key_lower:
                continue
            cleaned[str(k)] = strip_forbidden_audit_fields(v)
        return cleaned
    if isinstance(payload, list):
        return [strip_forbidden_audit_fields(item) for item in payload]
    return payload


@dataclass(frozen=True)
class OutboundAuditRecord:
    """Sanitized audit record for every outbound request or offline bundle export."""

    input_scope: str
    auth_ref: str | None
    recipient: str
    policy_version: str
    bundle_sha256: str | None
    allowed: bool
    reason_code: str
    case_id: int | None = None
    track: str | None = None
    fact_version: int | None = None
    publish_id: int | None = None
    purpose: str = "crosscheck_ab"
    is_offline_export: bool = False
    created_at: datetime = field(default_factory=utc_now)
    audit_id: int | None = None

    def to_safe_dict(self) -> dict[str, Any]:
        """Return a strictly sanitized dict safe for logging and persistence."""
        return {
            "audit_id": self.audit_id,
            "case_id": self.case_id,
            "track": self.track,
            "fact_version": self.fact_version,
            "publish_id": self.publish_id,
            "input_scope": self.input_scope,
            "auth_ref": self.auth_ref,
            "recipient": self.recipient,
            "purpose": self.purpose,
            "policy_version": self.policy_version,
            "bundle_sha256": self.bundle_sha256,
            "allowed": self.allowed,
            "reason_code": self.reason_code,
            "is_offline_export": self.is_offline_export,
            "created_at": self.created_at.isoformat(),
        }


@dataclass(frozen=True)
class CrosscheckRunRecord:
    """Sanitized record for an A/B crosscheck execution (persisted or in-memory)."""

    case_id: int | None
    track: str
    publish_id: int | None
    fact_version: int
    input_scope: str
    auth_ref: str | None
    policy_version: str
    outbound_audit_id: int | None
    bundle_sha256: str | None
    model_a: str | None
    prompt_version_a: str | None
    digest_a: str | None
    finish_reason_a: str | None
    model_b: str | None
    prompt_version_b: str | None
    digest_b: str | None
    finish_reason_b: str | None
    comparisons: list[dict[str, Any]]
    summary: dict[str, Any]
    status: str
    created_at: datetime = field(default_factory=utc_now)
    run_id: int | None = None

    def idempotency_key(self) -> str:
        """Compute deterministic dedup key across bundle, models/prompts, and output digests."""
        return sha256_canonical(
            {
                "case_id": self.case_id,
                "track": self.track,
                "publish_id": self.publish_id,
                "fact_version": self.fact_version,
                "bundle_sha256": self.bundle_sha256,
                "model_a": self.model_a,
                "prompt_version_a": self.prompt_version_a,
                "digest_a": self.digest_a,
                "finish_reason_a": self.finish_reason_a,
                "model_b": self.model_b,
                "prompt_version_b": self.prompt_version_b,
                "digest_b": self.digest_b,
                "finish_reason_b": self.finish_reason_b,
                "status": self.status,
            }
        )

    def to_safe_dict(self) -> dict[str, Any]:
        """Return sanitized representation with zero prompts or reasoning_content."""
        return {
            "run_id": self.run_id,
            "case_id": self.case_id,
            "track": self.track,
            "publish_id": self.publish_id,
            "fact_version": self.fact_version,
            "input_scope": self.input_scope,
            "auth_ref": self.auth_ref,
            "policy_version": self.policy_version,
            "outbound_audit_id": self.outbound_audit_id,
            "bundle_sha256": self.bundle_sha256,
            "model_a": self.model_a,
            "prompt_version_a": self.prompt_version_a,
            "digest_a": self.digest_a,
            "finish_reason_a": self.finish_reason_a,
            "model_b": self.model_b,
            "prompt_version_b": self.prompt_version_b,
            "digest_b": self.digest_b,
            "finish_reason_b": self.finish_reason_b,
            "comparisons": strip_forbidden_audit_fields(self.comparisons),
            "summary": strip_forbidden_audit_fields(self.summary),
            "status": self.status,
            "created_at": self.created_at.isoformat(),
        }


class InMemoryAuditStore:
    """Thread-unsafe simple in-memory audit sink for tests and stateless callers."""

    def __init__(self) -> None:
        self.outbound_audits: list[OutboundAuditRecord] = []
        self.crosscheck_runs: list[CrosscheckRunRecord] = []
        self._seen_run_keys: dict[str, CrosscheckRunRecord] = {}

    def record_outbound(self, record: OutboundAuditRecord) -> OutboundAuditRecord:
        assigned = OutboundAuditRecord(
            input_scope=record.input_scope,
            auth_ref=record.auth_ref,
            recipient=record.recipient,
            policy_version=record.policy_version,
            bundle_sha256=record.bundle_sha256,
            allowed=record.allowed,
            reason_code=record.reason_code,
            case_id=record.case_id,
            track=record.track,
            fact_version=record.fact_version,
            publish_id=record.publish_id,
            purpose=record.purpose,
            is_offline_export=record.is_offline_export,
            created_at=record.created_at,
            audit_id=len(self.outbound_audits) + 1,
        )
        self.outbound_audits.append(assigned)
        log_outbound_audit(assigned)
        return assigned

    def record_crosscheck(self, record: CrosscheckRunRecord) -> CrosscheckRunRecord:
        dedup_key = record.idempotency_key()
        existing = self._seen_run_keys.get(dedup_key)
        if existing is not None:
            return existing
        assigned = CrosscheckRunRecord(
            case_id=record.case_id,
            track=record.track,
            publish_id=record.publish_id,
            fact_version=record.fact_version,
            input_scope=record.input_scope,
            auth_ref=record.auth_ref,
            policy_version=record.policy_version,
            outbound_audit_id=record.outbound_audit_id,
            bundle_sha256=record.bundle_sha256,
            model_a=record.model_a,
            prompt_version_a=record.prompt_version_a,
            digest_a=record.digest_a,
            finish_reason_a=record.finish_reason_a,
            model_b=record.model_b,
            prompt_version_b=record.prompt_version_b,
            digest_b=record.digest_b,
            finish_reason_b=record.finish_reason_b,
            comparisons=strip_forbidden_audit_fields(record.comparisons),
            summary=strip_forbidden_audit_fields(record.summary),
            status=record.status,
            created_at=record.created_at,
            run_id=len(self.crosscheck_runs) + 1,
        )
        self.crosscheck_runs.append(assigned)
        self._seen_run_keys[dedup_key] = assigned
        return assigned


def log_outbound_audit(record: OutboundAuditRecord) -> None:
    """Emit a sanitized structured log line without prompts, content, or reasoning_content."""
    safe = record.to_safe_dict()
    logger.info(
        "llm_gateway_outbound case_id=%s scope=%s recipient=%s allowed=%s reason=%s policy=%s sha256=%s",
        safe["case_id"],
        safe["input_scope"],
        safe["recipient"],
        safe["allowed"],
        safe["reason_code"],
        safe["policy_version"],
        safe["bundle_sha256"],
    )


def persist_outbound_audit(
    conn: Connection,
    record: OutboundAuditRecord,
) -> int:
    """Insert a sanitized outbound_audit row and return its audit_id."""
    log_outbound_audit(record)
    row = conn.execute(
        text(
            """
            INSERT INTO outbound_audit (
                case_id, track, fact_version, publish_id,
                input_scope, auth_ref, recipient, policy_version,
                bundle_sha256, allowed, reason_code, created_at
            )
            VALUES (
                :case_id, :track, :fact_version, :publish_id,
                :input_scope, :auth_ref, :recipient, :policy_version,
                :bundle_sha256, :allowed, :reason_code, :created_at
            )
            RETURNING audit_id
            """
        ),
        {
            "case_id": record.case_id,
            "track": record.track,
            "fact_version": record.fact_version,
            "publish_id": record.publish_id,
            "input_scope": record.input_scope,
            "auth_ref": record.auth_ref,
            "recipient": record.recipient,
            "policy_version": record.policy_version,
            "bundle_sha256": record.bundle_sha256,
            "allowed": record.allowed,
            "reason_code": record.reason_code,
            "created_at": record.created_at,
        },
    ).one()
    return int(row[0])


def persist_crosscheck_run(
    conn: Connection,
    record: CrosscheckRunRecord,
) -> int:
    """Idempotently persist an ai_crosscheck_run row matching (bundle, models/prompts, digests)."""
    safe_comparisons = strip_forbidden_audit_fields(record.comparisons)
    safe_summary = strip_forbidden_audit_fields(record.summary)
    non_empty_sha = (
        record.bundle_sha256
        if (record.bundle_sha256 and record.bundle_sha256.strip())
        else sha256_canonical(
            {
                "rejected_or_not_run": True,
                "case_id": record.case_id,
                "fact_version": record.fact_version,
                "track": record.track,
                "status": record.status,
            }
        )
    )

    inserted = conn.execute(
        text(
            """
            INSERT INTO ai_crosscheck_run (
                case_id, track, publish_id, fact_version,
                input_scope, auth_ref, policy_version, outbound_audit_id,
                bundle_sha256,
                model_a, prompt_version_a, digest_a, finish_reason_a,
                model_b, prompt_version_b, digest_b, finish_reason_b,
                comparisons, summary, status, created_at
            )
            VALUES (
                :case_id, :track, :publish_id, :fact_version,
                :input_scope, :auth_ref, :policy_version, :outbound_audit_id,
                :bundle_sha256,
                :model_a, :prompt_version_a, :digest_a, :finish_reason_a,
                :model_b, :prompt_version_b, :digest_b, :finish_reason_b,
                CAST(:comparisons AS JSONB), CAST(:summary AS JSONB), :status, :created_at
            )
            ON CONFLICT ON CONSTRAINT uq_ai_crosscheck_idempotent DO NOTHING
            RETURNING run_id
            """
        ),
        {
            "case_id": record.case_id,
            "track": record.track,
            "publish_id": record.publish_id,
            "fact_version": record.fact_version,
            "input_scope": record.input_scope,
            "auth_ref": record.auth_ref,
            "policy_version": record.policy_version,
            "outbound_audit_id": record.outbound_audit_id,
            "bundle_sha256": non_empty_sha,
            "model_a": record.model_a,
            "prompt_version_a": record.prompt_version_a,
            "digest_a": record.digest_a,
            "finish_reason_a": record.finish_reason_a,
            "model_b": record.model_b,
            "prompt_version_b": record.prompt_version_b,
            "digest_b": record.digest_b,
            "finish_reason_b": record.finish_reason_b,
            "comparisons": json.dumps(safe_comparisons, ensure_ascii=False),
            "summary": json.dumps(safe_summary, ensure_ascii=False),
            "status": record.status,
            "created_at": record.created_at,
        },
    ).first()
    if inserted is not None:
        return int(inserted[0])

    existing = conn.execute(
        text(
            """
            SELECT run_id
            FROM ai_crosscheck_run
            WHERE case_id = :case_id
              AND fact_version = :fact_version
              AND track = :track
              AND bundle_sha256 = :bundle_sha256
              AND model_a IS NOT DISTINCT FROM :model_a
              AND prompt_version_a IS NOT DISTINCT FROM :prompt_version_a
              AND digest_a IS NOT DISTINCT FROM :digest_a
              AND model_b IS NOT DISTINCT FROM :model_b
              AND prompt_version_b IS NOT DISTINCT FROM :prompt_version_b
              AND digest_b IS NOT DISTINCT FROM :digest_b
            ORDER BY run_id DESC
            LIMIT 1
            """
        ),
        {
            "case_id": record.case_id,
            "fact_version": record.fact_version,
            "track": record.track,
            "bundle_sha256": non_empty_sha,
            "model_a": record.model_a,
            "prompt_version_a": record.prompt_version_a,
            "digest_a": record.digest_a,
            "model_b": record.model_b,
            "prompt_version_b": record.prompt_version_b,
            "digest_b": record.digest_b,
        },
    ).one()
    return int(existing[0])

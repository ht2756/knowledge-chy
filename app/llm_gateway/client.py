"""Online LLM HTTP client, offline response importer, and response sanitizer."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import httpx

from .audit import sha256_canonical, utc_now
from .bundle import FrozenOutboundBundle

PROMPT_VERSION_A = "s6-ab-proposer-v1"
PROMPT_VERSION_B = "s6-ab-verifier-v1"
DEFAULT_MAX_TOKENS = 2500

_THINK_TAG_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)

ResponseOrigin = Literal["online_model", "offline_file", "fixture", "not_run"]
ResponseStatus = Literal["ok", "failed", "not_run"]


@dataclass(frozen=True)
class ParsedClaim:
    """Normalized claim emitted by Model A or Model B."""

    claim_key: str
    subject: str
    event_date: str
    evidence_ids: tuple[str, ...]
    finding: str
    gaps: tuple[str, ...]
    stance: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "claim_key": self.claim_key,
            "subject": self.subject,
            "event_date": self.event_date,
            "evidence_ids": list(self.evidence_ids),
            "finding": self.finding,
            "gaps": list(self.gaps),
        }
        if self.stance is not None:
            data["stance"] = self.stance
        return data


@dataclass(frozen=True)
class ModelResponseResult:
    """Sanitized parsed result of one model leg (A or B); never stores reasoning_content."""

    role: Literal["A", "B"]
    status: ResponseStatus
    origin: ResponseOrigin
    model: str | None
    prompt_version: str
    input_digest: str | None
    output_digest: str | None
    finish_reason: str | None
    responded_at: datetime = field(default_factory=utc_now)
    claims: tuple[ParsedClaim, ...] = ()
    reason_code: str = "ok"
    is_fixture: bool = False

    @property
    def is_genuine_success(self) -> bool:
        """True only when a non-fixture response finished with stop and valid claims."""
        return (
            self.status == "ok"
            and not self.is_fixture
            and self.origin in {"online_model", "offline_file"}
            and self.finish_reason == "stop"
        )


def _strip_reasoning_from_content(raw_content: str) -> str:
    cleaned = _THINK_TAG_RE.sub("", raw_content).strip()
    fence_match = _JSON_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    return cleaned


def _parse_claim_item(raw_item: Any) -> ParsedClaim:
    if not isinstance(raw_item, dict):
        raise ValueError("claim_item_not_dict")

    required = {"claim_key", "subject", "event_date", "evidence_ids", "finding", "gaps"}
    if not required.issubset(raw_item.keys()):
        raise ValueError("claim_missing_required_fields")

    claim_key = str(raw_item["claim_key"] or "").strip()
    subject = str(raw_item["subject"] or "").strip() or "unknown"
    raw_date = raw_item["event_date"]
    event_date = str(raw_date).strip() if raw_date is not None and str(raw_date).strip() else "unknown"
    finding = str(raw_item["finding"] or "").strip()

    ev_ids_raw = raw_item["evidence_ids"]
    gaps_raw = raw_item["gaps"]
    if not isinstance(ev_ids_raw, list) or not isinstance(gaps_raw, list):
        raise ValueError("claim_list_field_invalid")

    evidence_ids = tuple(str(x).strip() for x in ev_ids_raw if str(x).strip())
    gaps = tuple(str(x).strip() for x in gaps_raw if str(x).strip())

    if not claim_key or not finding:
        raise ValueError("claim_empty_key_or_finding")

    stance_raw = raw_item.get("stance")
    stance = str(stance_raw).strip() if stance_raw is not None and str(stance_raw).strip() else None

    return ParsedClaim(
        claim_key=claim_key,
        subject=subject,
        event_date=event_date,
        evidence_ids=evidence_ids,
        finding=finding,
        gaps=gaps,
        stance=stance,
    )


def parse_chat_completion_response(
    raw_response: dict[str, Any],
    *,
    role: Literal["A", "B"],
    model: str | None,
    prompt_version: str,
    input_digest: str,
    origin: ResponseOrigin,
    responded_at: datetime | None = None,
    is_fixture: bool = False,
) -> ModelResponseResult:
    """Parse OpenAI-compatible response, stripping reasoning_content and checking finish_reason == 'stop'."""
    ts = responded_at or utc_now()
    if not isinstance(raw_response, dict):
        return ModelResponseResult(
            role=role,
            status="failed",
            origin=origin,
            model=model,
            prompt_version=prompt_version,
            input_digest=input_digest,
            output_digest=None,
            finish_reason=None,
            responded_at=ts,
            reason_code="invalid_response_envelope",
            is_fixture=is_fixture or origin == "fixture",
        )

    choices = raw_response.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        return ModelResponseResult(
            role=role,
            status="failed",
            origin=origin,
            model=model,
            prompt_version=prompt_version,
            input_digest=input_digest,
            output_digest=None,
            finish_reason=None,
            responded_at=ts,
            reason_code="invalid_choices",
            is_fixture=is_fixture or origin == "fixture",
        )

    choice = choices[0]
    finish_reason_raw = choice.get("finish_reason")
    finish_reason = str(finish_reason_raw).strip() if finish_reason_raw is not None else None
    if finish_reason != "stop":
        return ModelResponseResult(
            role=role,
            status="failed",
            origin=origin,
            model=model,
            prompt_version=prompt_version,
            input_digest=input_digest,
            output_digest=None,
            finish_reason=finish_reason,
            responded_at=ts,
            reason_code="missing_finish_reason" if not finish_reason else f"finish_reason_{finish_reason}",
            is_fixture=is_fixture or origin == "fixture",
        )

    message = choice.get("message")
    if not isinstance(message, dict):
        return ModelResponseResult(
            role=role,
            status="failed",
            origin=origin,
            model=model,
            prompt_version=prompt_version,
            input_digest=input_digest,
            output_digest=None,
            finish_reason=finish_reason,
            responded_at=ts,
            reason_code="missing_message",
            is_fixture=is_fixture or origin == "fixture",
        )

    # Explicitly ignore message.get("reasoning_content") — never read, store, or log it.
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        return ModelResponseResult(
            role=role,
            status="failed",
            origin=origin,
            model=model,
            prompt_version=prompt_version,
            input_digest=input_digest,
            output_digest=None,
            finish_reason=finish_reason,
            responded_at=ts,
            reason_code="empty_content",
            is_fixture=is_fixture or origin == "fixture",
        )

    cleaned_content = _strip_reasoning_from_content(content)
    try:
        parsed_json = json.loads(cleaned_content)
        if not isinstance(parsed_json, dict) or not isinstance(parsed_json.get("claims"), list):
            raise ValueError("claims_list_required")
        claims = tuple(_parse_claim_item(item) for item in parsed_json["claims"])
    except (json.JSONDecodeError, ValueError, TypeError) as exc:
        return ModelResponseResult(
            role=role,
            status="failed",
            origin=origin,
            model=model,
            prompt_version=prompt_version,
            input_digest=input_digest,
            output_digest=None,
            finish_reason=finish_reason,
            responded_at=ts,
            reason_code=f"invalid_content_json:{exc}",
            is_fixture=is_fixture or origin == "fixture",
        )

    output_digest = sha256_canonical([c.to_dict() for c in claims])
    return ModelResponseResult(
        role=role,
        status="ok",
        origin="fixture" if (is_fixture or origin == "fixture") else origin,
        model=model,
        prompt_version=prompt_version,
        input_digest=input_digest,
        output_digest=output_digest,
        finish_reason="stop",
        responded_at=ts,
        claims=claims,
        reason_code="ok",
        is_fixture=is_fixture or origin == "fixture",
    )


def build_chat_request_payload(
    bundle: FrozenOutboundBundle,
    *,
    role: Literal["A", "B"],
    model: str,
    prompt_version: str | None = None,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> tuple[dict[str, Any], str]:
    """Build an allowlisted OpenAI-compatible request body strictly from a FrozenOutboundBundle."""
    if not bundle.audit_record.allowed or bundle.input_scope not in {"synthetic", "authorized_redacted"}:
        raise PermissionError("Cannot build LLM request from unapproved bundle")

    ver = prompt_version or (PROMPT_VERSION_A if role == "A" else PROMPT_VERSION_B)
    if role == "A":
        system_prompt = (
            "You are Model A (proposer). Read only the frozen evidence bundle JSON and output "
            "candidate claims in JSON: {\"claims\":[{\"claim_key\":...,\"subject\":...,"
            "\"event_date\":...,\"evidence_ids\":[...],\"finding\":...,\"gaps\":[...]}]}. "
            "Never invent IDs or dates not present in the bundle."
        )
    else:
        # B is strictly independent and never receives A's output.
        system_prompt = (
            "You are Model B (independent verifier). Independently list supported, unsupported, "
            "or contradictory claims from the frozen evidence bundle JSON in JSON: "
            "{\"claims\":[{\"claim_key\":...,\"subject\":...,\"event_date\":...,"
            "\"evidence_ids\":[...],\"finding\":...,\"gaps\":[...],"
            "\"stance\":\"support|unsupported|contradict\"}]}. "
            "Never invent IDs or dates not present in the bundle."
        )

    user_content = json.dumps(bundle.outbound_payload, ensure_ascii=False, sort_keys=True)
    request_body = {
        "model": model,
        "temperature": 0,
        "max_tokens": max(DEFAULT_MAX_TOKENS, int(max_tokens)),
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
    }
    input_digest = sha256_canonical(
        {
            "role": role,
            "model": model,
            "prompt_version": ver,
            "bundle_sha256": bundle.bundle_sha256,
        }
    )
    return request_body, input_digest


def load_offline_response_file(
    response_path: Path,
    *,
    expected_bundle_sha256: str,
    role: Literal["A", "B"],
) -> ModelResponseResult:
    """Import and verify an offline A or B model response file against bundle_sha256."""
    raw = json.loads(response_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("invalid_offline_response_file")

    file_sha = raw.get("bundle_sha256")
    if file_sha != expected_bundle_sha256:
        raise ValueError("offline_response_bundle_sha256_mismatch")

    file_role = raw.get("role")
    if file_role is not None and file_role != role:
        raise ValueError("offline_response_role_mismatch")

    model = str(raw.get("model") or "").strip() or None
    prompt_version = str(
        raw.get("prompt_version") or (PROMPT_VERSION_A if role == "A" else PROMPT_VERSION_B)
    ).strip()
    is_fixture = bool(raw.get("is_fixture", False))

    ts_raw = raw.get("responded_at") or raw.get("timestamp")
    responded_at = utc_now()
    if isinstance(ts_raw, str) and ts_raw.strip():
        responded_at = datetime.fromisoformat(ts_raw.strip().replace("Z", "+00:00"))

    input_digest = sha256_canonical(
        {
            "role": role,
            "model": model,
            "prompt_version": prompt_version,
            "bundle_sha256": expected_bundle_sha256,
        }
    )
    envelope = raw.get("response")
    if not isinstance(envelope, dict):
        return ModelResponseResult(
            role=role,
            status="failed",
            origin="fixture" if is_fixture else "offline_file",
            model=model,
            prompt_version=prompt_version,
            input_digest=input_digest,
            output_digest=None,
            finish_reason=None,
            responded_at=responded_at,
            reason_code="missing_response_payload",
            is_fixture=is_fixture,
        )

    return parse_chat_completion_response(
        envelope,
        role=role,
        model=model,
        prompt_version=prompt_version,
        input_digest=input_digest,
        origin="fixture" if is_fixture else "offline_file",
        responded_at=responded_at,
        is_fixture=is_fixture,
    )


class LLMGatewayClient:
    """Outbound HTTP client that accepts only FrozenOutboundBundle and degrades cleanly when offline."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout_seconds: float = 30.0,
        http_client: httpx.Client | None = None,
        network_offline: bool = False,
    ) -> None:
        self.base_url = (base_url if base_url is not None else os.environ.get("LLM_BASE_URL", "")).strip().rstrip("/")
        self.api_key = (
            api_key
            if api_key is not None
            else (os.environ.get("LLM_API_KEY") or os.environ.get("DEEPSEEK_API_KEY") or "")
        ).strip()
        self.timeout_seconds = timeout_seconds
        self._http_client = http_client
        self.network_offline = network_offline

    @classmethod
    def from_settings(cls, *, http_client: httpx.Client | None = None) -> "LLMGatewayClient":
        """Build client from runtime Settings; stays offline when llm_outbound_enabled is False."""
        from app.config import get_settings

        cfg = get_settings()
        return cls(
            base_url=cfg.llm_base_url,
            api_key=cfg.llm_api_key,
            timeout_seconds=cfg.llm_timeout_seconds,
            http_client=http_client,
            network_offline=not cfg.llm_outbound_enabled,
        )

    def invoke_bundle(
        self,
        bundle: FrozenOutboundBundle,
        *,
        role: Literal["A", "B"],
        model: str | None = None,
        prompt_version: str | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
    ) -> ModelResponseResult:
        """Send an allowlisted frozen bundle to the configured OpenAI-compatible endpoint."""
        target_model = (model or os.environ.get("LLM_MODEL", "")).strip()
        ver = prompt_version or (PROMPT_VERSION_A if role == "A" else PROMPT_VERSION_B)
        input_digest = sha256_canonical(
            {
                "role": role,
                "model": target_model or None,
                "prompt_version": ver,
                "bundle_sha256": bundle.bundle_sha256,
            }
        )

        if self.network_offline or not self.base_url or not target_model:
            return ModelResponseResult(
                role=role,
                status="not_run",
                origin="not_run",
                model=target_model or None,
                prompt_version=ver,
                input_digest=input_digest,
                output_digest=None,
                finish_reason=None,
                reason_code="network_offline" if self.network_offline else "model_unavailable",
            )

        if not bundle.audit_record.allowed or bundle.input_scope not in {"synthetic", "authorized_redacted"}:
            return ModelResponseResult(
                role=role,
                status="not_run",
                origin="not_run",
                model=target_model,
                prompt_version=ver,
                input_digest=input_digest,
                output_digest=None,
                finish_reason=None,
                reason_code="outbound_policy_rejected",
            )

        request_body, input_digest = build_chat_request_payload(
            bundle,
            role=role,
            model=target_model,
            prompt_version=ver,
            max_tokens=max_tokens,
        )
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        url = f"{self.base_url}/chat/completions"
        try:
            if self._http_client is not None:
                resp = self._http_client.post(url, json=request_body, headers=headers, timeout=self.timeout_seconds)
            else:
                with httpx.Client(timeout=self.timeout_seconds) as client:
                    resp = client.post(url, json=request_body, headers=headers)
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, OSError, ValueError):
            return ModelResponseResult(
                role=role,
                status="not_run",
                origin="not_run",
                model=target_model,
                prompt_version=ver,
                input_digest=input_digest,
                output_digest=None,
                finish_reason=None,
                reason_code="network_or_endpoint_error",
            )

        return parse_chat_completion_response(
            data,
            role=role,
            model=target_model,
            prompt_version=ver,
            input_digest=input_digest,
            origin="online_model",
        )

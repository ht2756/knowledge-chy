"""Comprehensive tests for app.llm_gateway outbound boundary, sanitization, and A/B crosscheck."""

from __future__ import annotations

import json
import logging
import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import Engine

from app.llm_gateway import (
    BundleBuildRequest,
    CellExcerptInput,
    ClauseLocatorInput,
    FactInput,
    InMemoryAuditStore,
    LLMGatewayClient,
    OutboundAuthorization,
    OutboundPolicyError,
    PROMPT_VERSION_A,
    PROMPT_VERSION_B,
    SourceProvenance,
    build_chat_request_payload,
    chat_request_digest,
    build_frozen_bundle,
    export_offline_bundle,
    load_offline_bundle,
    load_offline_response_file,
    parse_chat_completion_response,
    run_ab_crosscheck,
    compare_claims,
)


@pytest.fixture(autouse=True)
def no_external_io(monkeypatch: pytest.MonkeyPatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Pure gateway tests must not open network or database connections")
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(Engine, "connect", forbidden)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://unused@127.0.0.1:1/disposable_no_connect")
    monkeypatch.setenv("LLM_OUTBOUND_ENABLED", "false")
    from app.config import get_settings
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _digest(bundle, role, model):
    return chat_request_digest(bundle, role=role, model=model)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _valid_auth(**overrides: Any) -> OutboundAuthorization:
    defaults: dict[str, Any] = {
        "auth_ref": "auth-wave04-test-001",
        "allowed_sources": frozenset({"case_fact", "building_excerpt", "standard_clause", "neighbor_excerpt"}),
        "allowed_fields": frozenset(
            {
                "damage.part",
                "damage.defect",
                "repair.completion_or_review_record",
                "repair.within_warranty",
                "repair.active_falling_risk",
                "excerpt_text",
                "clause_text",
            }
        ),
        "allowed_purposes": frozenset({"crosscheck_ab"}),
        "allowed_recipients": frozenset({
            "deepseek-flash", "offline_bundle",
            "http://llm.internal.local/v1/chat/completions#model=deepseek-flash",
        }),
        "expires_at": _now_utc() + timedelta(hours=2),
        "org_code": "01029",
        "allow_offline_export": True,
        "revoked": False,
    }
    defaults.update(overrides)
    return OutboundAuthorization(**defaults)


def _synthetic_request(*, facts: list[FactInput] | None = None) -> BundleBuildRequest:
    default_facts = facts or [
        FactInput(
            fact_key="damage.part",
            fact_value="外墙",
            verify_status="confirmed",
            internal_evidence_id="ev_internal_fact_1",
            provenance=SourceProvenance.synthetic(source_id="syn_fact_1", fields=["damage.part"]),
            event_date="unknown",
        ),
        FactInput(
            fact_key="repair.completion_or_review_record",
            fact_value="无",
            verify_status="confirmed",
            internal_evidence_id="ev_internal_fact_2",
            provenance=SourceProvenance.synthetic(
                source_id="syn_fact_2",
                fields=["repair.completion_or_review_record"],
            ),
            event_date="unknown",
        ),
    ]
    return BundleBuildRequest(
        case_id=9001,
        publish_id=12,
        fact_version=3,
        track="repair_fund",
        facts=default_facts,
        unknown_items=["repair.completion_or_review_record"],
        cell_excerpts=[
            CellExcerptInput(
                subject_role="self_history",
                subject_alias="subject_self",
                field_label="损坏情况记录",
                excerpt="档案记载外墙局部脱落，建议局部维修（无成因记录）",
                internal_evidence_id="ev_internal_cell_99",
                provenance=SourceProvenance.synthetic(source_id="syn_cell_1", fields=["excerpt_text"]),
                event_date="2023-05-10",
            )
        ],
        clauses=[
            ClauseLocatorInput(
                edition_code="京建发〔2010〕272号",
                clause_no="2.2",
                text_part="正文",
                citable=True,
                transcription_verified=True,
                internal_evidence_id="ev_internal_clause_22",
                provenance=SourceProvenance.synthetic(source_id="syn_clause_22", fields=["clause_text"]),
                page_from=1,
                page_to=1,
                clause_excerpt="住宅共用部位维修适用范围",
            )
        ],
    )


def _real_request(
    *,
    internal_read_only: bool = False,
    self_reported_redacted: bool = False,
    reviewed_safe: bool = True,
    extra_forbidden: list[str] | None = None,
    excerpt_override: str | None = None,
    include_within_warranty: bool = False,
    include_neighbor: bool = False,
) -> BundleBuildRequest:
    facts = [
        FactInput(
            fact_key="damage.part",
            fact_value="外墙",
            verify_status="confirmed",
            internal_evidence_id="db_fact_771",
            provenance=SourceProvenance.real_record(
                source_kind="case_fact",
                source_id="db_fact_771",
                fields=["damage.part"],
                org_code="01029",
                internal_read_only=internal_read_only,
                self_reported_redacted=self_reported_redacted,
                reviewed_safe=reviewed_safe,
            ),
            event_date="unknown",
        ),
        FactInput(
            fact_key="repair.completion_or_review_record",
            fact_value="无",
            verify_status="confirmed",
            internal_evidence_id="db_fact_772",
            provenance=SourceProvenance.real_record(
                source_kind="case_fact",
                source_id="db_fact_772",
                fields=["repair.completion_or_review_record"],
                org_code="01029",
                internal_read_only=internal_read_only,
                self_reported_redacted=self_reported_redacted,
                reviewed_safe=reviewed_safe,
            ),
            event_date="unknown",
        ),
    ]
    if include_within_warranty:
        facts.append(
            FactInput(
                fact_key="repair.within_warranty",
                fact_value="是",
                verify_status="confirmed",
                internal_evidence_id="db_fact_773",
                provenance=SourceProvenance.real_record(
                    source_kind="case_fact",
                    source_id="db_fact_773",
                    fields=["repair.within_warranty"],
                    org_code="01029",
                    internal_read_only=internal_read_only,
                    self_reported_redacted=self_reported_redacted,
                    reviewed_safe=reviewed_safe,
                ),
            )
        )

    excerpts = [
        CellExcerptInput(
            subject_role="self_history",
            subject_alias="subject_self",
            field_label="历史档案摘录",
            excerpt=excerpt_override or "档案记载外墙局部脱落，曾列维修建议",
            internal_evidence_id="db_cell_445",
            provenance=SourceProvenance.real_record(
                source_kind="building_excerpt",
                source_id="db_cell_445",
                fields=["excerpt_text"],
                org_code="01029",
                derived=True,
                internal_read_only=internal_read_only,
                self_reported_redacted=self_reported_redacted,
                reviewed_safe=reviewed_safe,
            ),
            event_date="2023-05-10",
        )
    ]
    if include_neighbor:
        excerpts.append(
            CellExcerptInput(
                subject_role="neighbor_reference",
                subject_alias="neighbor_01",
                field_label="邻楼参考摘要",
                excerpt="同结构邻楼曾出现外墙面层空鼓",
                internal_evidence_id="db_kb_chunk_88",
                provenance=SourceProvenance.real_record(
                    source_kind="neighbor_excerpt",
                    source_id="db_kb_chunk_88",
                    fields=["excerpt_text"],
                    org_code="01029",
                    derived=True,
                    internal_read_only=internal_read_only,
                    self_reported_redacted=self_reported_redacted,
                    reviewed_safe=reviewed_safe,
                ),
                event_date="2022-09-01",
            )
        )

    return BundleBuildRequest(
        case_id=88421,
        publish_id=5,
        fact_version=2,
        track="repair_fund",
        facts=facts,
        unknown_items=["repair.completion_or_review_record"],
        cell_excerpts=excerpts,
        forbidden_tokens=extra_forbidden or ["ZHUANG-88421", "88421", "01029", "朝阳区建国路88号", "data_small.xlsx"],
    )


def _chat_envelope(
    claims: list[dict[str, Any]],
    *,
    finish_reason: str | None = "stop",
    reasoning_content: str | None = "SECRET_CHAIN_OF_THOUGHT_MUST_NOT_LEAK",
) -> dict[str, Any]:
    msg: dict[str, Any] = {"role": "assistant", "content": json.dumps({"claims": claims}, ensure_ascii=False)}
    if reasoning_content is not None:
        msg["reasoning_content"] = reasoning_content
    choice: dict[str, Any] = {"index": 0, "message": msg}
    if finish_reason is not None:
        choice["finish_reason"] = finish_reason
    return {"id": "chatcmpl-test", "choices": [choice]}


class _CountingTransport(httpx.BaseTransport):
    def __init__(self, handler: Any) -> None:
        self.calls: list[httpx.Request] = []
        self._handler = handler

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        return self._handler(request)


def test_unauthorized_real_input_zero_outbound_and_zero_disk_write(tmp_path: Path) -> None:
    audit_store = InMemoryAuditStore()
    req = _real_request()
    transport = _CountingTransport(lambda r: httpx.Response(200, json={}))
    http_client = httpx.Client(transport=transport)
    client = LLMGatewayClient(
        base_url="http://llm.internal.local/v1",
        api_key="test-key",
        http_client=http_client,
    )

    # Online path: zero HTTP calls, not_run status, auditable rejection
    result = run_ab_crosscheck(
        bundle_request=req,
        authorization=None,
        client=client,
        model_a="deepseek-flash",
        model_b="qwen-check",
        audit_store=audit_store,
    )
    assert len(transport.calls) == 0
    assert result.status == "not_run"
    assert result.reason_code == "missing_outbound_authorization"
    assert result.outbound_audit.allowed is False
    assert result.outbound_audit.input_scope == "unauthorized_real"
    assert len(audit_store.outbound_audits) == 1
    assert audit_store.outbound_audits[0].allowed is False
    # Deterministic rules still operate locally even when outbound LLM is blocked
    assert result.rule_evaluation is not None

    # Offline path: zero files written to disk, raises OutboundPolicyError, auditable rejection
    bundle_file = tmp_path / "should_not_exist.json"
    with pytest.raises(OutboundPolicyError) as exc_info:
        export_offline_bundle(req, bundle_file, authorization=None, audit_store=audit_store)
    assert exc_info.value.reason_code == "missing_outbound_authorization"
    assert not bundle_file.exists()
    assert len(audit_store.outbound_audits) == 2
    assert audit_store.outbound_audits[-1].is_offline_export is True
    assert audit_store.outbound_audits[-1].allowed is False


@pytest.mark.parametrize(
    ("case_kwargs", "auth_override", "expected_reason"),
    [
        ({"internal_read_only": True}, _valid_auth(), "internal_read_only_not_outbound_authorized"),
        ({"self_reported_redacted": True}, None, "self_reported_redaction_rejected"),
        ({"self_reported_redacted": True}, _valid_auth(), "self_reported_redaction_rejected"),
        ({}, _valid_auth(expires_at=_now_utc() - timedelta(minutes=1)), "authorization_expired"),
        ({}, _valid_auth(revoked=True), "authorization_revoked"),
        ({}, _valid_auth(allowed_purposes=frozenset({"other_purpose"})), "authorization_purpose_mismatch"),
        ({}, _valid_auth(allowed_recipients=frozenset({"other_model"})), "authorization_recipient_mismatch"),
        ({}, _valid_auth(allowed_fields=frozenset({"damage.part"})), "authorization_fields_mismatch"),
        ({}, _valid_auth(org_code="01047"), "authorization_org_mismatch"),
    ],
)
def test_policy_rejects_expired_spoofed_internal_and_scope_mismatches(
    tmp_path: Path,
    case_kwargs: dict[str, Any],
    auth_override: OutboundAuthorization | None,
    expected_reason: str,
) -> None:
    audit_store = InMemoryAuditStore()
    req = _real_request(**case_kwargs)
    transport = _CountingTransport(lambda r: httpx.Response(200, json={}))
    client = LLMGatewayClient(
        base_url="http://llm.internal.local/v1",
        http_client=httpx.Client(transport=transport),
    )

    res = run_ab_crosscheck(
        bundle_request=req,
        authorization=auth_override,
        client=client,
        model_a="deepseek-flash",
        model_b="deepseek-flash",
        audit_store=audit_store,
    )
    assert len(transport.calls) == 0
    assert res.status == "not_run"
    assert res.reason_code == expected_reason
    assert res.outbound_audit.allowed is False

    out_path = tmp_path / "offline.json"
    with pytest.raises(OutboundPolicyError) as exc:
        export_offline_bundle(
            req,
            out_path,
            recipient="deepseek-flash",
            authorization=auth_override,
            audit_store=audit_store,
        )
    assert exc.value.reason_code == expected_reason
    assert not out_path.exists()


def test_mixed_synthetic_and_unauthorized_or_unknown_provenance_rejected(tmp_path: Path) -> None:
    audit_store = InMemoryAuditStore()
    mixed_req = BundleBuildRequest(
        case_id=101,
        publish_id=1,
        fact_version=1,
        track="repair_fund",
        facts=[
            FactInput(
                fact_key="damage.part",
                fact_value="外墙",
                verify_status="confirmed",
                internal_evidence_id="syn_1",
                provenance=SourceProvenance.synthetic(source_id="syn_1", fields=["damage.part"]),
            ),
            FactInput(
                fact_key="damage.defect",
                fact_value="脱落",
                verify_status="confirmed",
                internal_evidence_id="unk_1",
                provenance=SourceProvenance(
                    source_kind="unknown",
                    source_id="unk_1",
                    server_origin="unknown",
                    fields=frozenset({"damage.defect"}),
                    server_provenance_verified=False,
                    reviewed_safe=True,
                ),
            ),
        ],
    )
    out_path = tmp_path / "mixed.json"
    with pytest.raises(OutboundPolicyError) as exc:
        export_offline_bundle(mixed_req, out_path, audit_store=audit_store)
    assert exc.value.reason_code == "unknown_provenance"
    assert not out_path.exists()
    assert audit_store.outbound_audits[0].input_scope == "mixed_unauthorized"


def test_allowlist_reconstruction_strips_internal_ids_and_catches_leaks(tmp_path: Path) -> None:
    audit_store = InMemoryAuditStore()
    auth = _valid_auth()
    req = _real_request()

    frozen = export_offline_bundle(
        req,
        tmp_path / "authorized_bundle.json",
        recipient="offline_bundle",
        authorization=auth,
        audit_store=audit_store,
    )
    assert frozen.input_scope == "authorized_redacted"
    assert frozen.auth_ref == auth.auth_ref

    exported_text = (tmp_path / "authorized_bundle.json").read_text(encoding="utf-8")
    for forbidden in ("88421", "ZHUANG-88421", "01029", "朝阳区建国路88号", "data_small.xlsx", "db_fact_771", "db_cell_445", "provenance_map", "building_id", "zhuang_id", "case_id"):
        assert forbidden not in exported_text

    # Server keeps internal provenance mapping locally
    assert frozen.provenance_map["ev_01"]["internal_evidence_id"] == "db_fact_771"
    loaded = load_offline_bundle(tmp_path / "authorized_bundle.json", expected_sha256=frozen.bundle_sha256)
    assert loaded["bundle_sha256"] == frozen.bundle_sha256

    # Tampered offline bundle fails SHA-256 verification
    tampered = json.loads(exported_text)
    tampered["outbound_payload"]["unknown_items"].append("tampered")
    tampered_path = tmp_path / "tampered.json"
    tampered_path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="bundle_sha256_mismatch"):
        load_offline_bundle(tampered_path)

    # Leak injection in excerpt is blocked before export
    leaking_req = _real_request(excerpt_override="位于朝阳区建国路88号的外墙脱落")
    leak_path = tmp_path / "leak.json"
    with pytest.raises(OutboundPolicyError) as exc:
        export_offline_bundle(leaking_req, leak_path, recipient="offline_bundle", authorization=auth, audit_store=audit_store)
    assert exc.value.reason_code == "leak_blocked"
    assert not leak_path.exists()

    # Unverified clause is rejected
    unverified_clause_req = BundleBuildRequest(
        case_id=102,
        publish_id=1,
        fact_version=1,
        track="repair_fund",
        clauses=[
            ClauseLocatorInput(
                edition_code="DB11/T 637-2024",
                clause_no="3.1",
                text_part="正文",
                citable=False,
                transcription_verified=False,
                internal_evidence_id="cl_unverified",
                provenance=SourceProvenance.synthetic(source_id="cl_unverified", fields=["clause_text"]),
            )
        ],
    )
    with pytest.raises(OutboundPolicyError) as exc2:
        build_frozen_bundle(unverified_clause_req, recipient="deepseek-flash")
    assert exc2.value.reason_code == "unverified_clause_rejected"


def test_reasoning_content_stripped_and_non_stop_rejected(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="app.llm_gateway")
    audit_store = InMemoryAuditStore()
    bundle = build_frozen_bundle(_synthetic_request(), recipient="deepseek-flash", audit_store=audit_store)

    secret_reasoning = "INTERNAL_REASONING_XYZ_999_SENSITIVE"
    envelope_ok = _chat_envelope(
        [
            {
                "claim_key": "part_spalling",
                "subject": "subject_current",
                "event_date": "unknown",
                "evidence_ids": ["ev_01"],
                "finding": "外墙存在脱落现象",
                "gaps": [],
            }
        ],
        finish_reason="stop",
        reasoning_content=secret_reasoning,
    )
    parsed_ok = parse_chat_completion_response(
        envelope_ok,
        role="A",
        model="deepseek-flash",
        prompt_version=PROMPT_VERSION_A,
        input_digest="in_a",
        origin="online_model",
    )
    assert parsed_ok.status == "ok"
    assert parsed_ok.is_genuine_success is True
    assert secret_reasoning not in json.dumps(parsed_ok.claims[0].to_dict(), ensure_ascii=False)

    # finish_reason != stop (e.g. length) must fail and never count as success
    envelope_len = _chat_envelope(
        [
            {
                "claim_key": "part_spalling",
                "subject": "subject_current",
                "event_date": "unknown",
                "evidence_ids": ["ev_01"],
                "finding": "外墙存在脱落现象",
                "gaps": [],
            }
        ],
        finish_reason="length",
        reasoning_content=secret_reasoning,
    )
    parsed_len = parse_chat_completion_response(
        envelope_len,
        role="B",
        model="qwen-check",
        prompt_version=PROMPT_VERSION_B,
        input_digest="in_b",
        origin="online_model",
    )
    assert parsed_len.status == "failed"
    assert parsed_len.is_genuine_success is False
    assert parsed_len.reason_code == "finish_reason_length"
    assert parsed_len.claims == ()

    # Missing finish_reason also fails
    envelope_no_finish = _chat_envelope([], finish_reason=None)
    parsed_missing = parse_chat_completion_response(
        envelope_no_finish,
        role="B",
        model="qwen-check",
        prompt_version=PROMPT_VERSION_B,
        input_digest="in_b",
        origin="online_model",
    )
    assert parsed_missing.status == "failed"
    assert parsed_missing.is_genuine_success is False
    assert parsed_missing.reason_code == "missing_finish_reason"

    # Logs and safe audit records contain no raw prompt, sensitive content, or reasoning_content
    combined_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert secret_reasoning not in combined_logs
    assert "档案记载外墙局部脱落" not in combined_logs
    audit_json = json.dumps(audit_store.outbound_audits[0].to_safe_dict(), ensure_ascii=False)
    assert secret_reasoning not in audit_json
    assert "档案记载外墙局部脱落" not in audit_json


def test_ab_agree_disagree_and_same_model_note_with_independent_b_prompt(tmp_path: Path) -> None:
    audit_store = InMemoryAuditStore()
    bundle = build_frozen_bundle(_synthetic_request(), recipient="deepseek-flash", audit_store=audit_store)

    # Verify Model B request does NOT contain Model A output
    req_b, _ = build_chat_request_payload(bundle, role="B", model="deepseek-flash")
    assert "Model A" not in req_b["messages"][0]["content"]

    claims_agree = [
        {
            "claim_key": "part_spalling",
            "subject": "subject_current",
            "event_date": "unknown",
            "evidence_ids": ["ev_01"],
            "finding": "damage.part=外墙",
            "gaps": ["待查完工验收记录"],
        }
    ]
    claims_disagree = [
        *claims_agree,
        {
            "claim_key": "scope_match",
            "subject": "subject_current",
            "event_date": "unknown",
            "evidence_ids": ["ev_04"],
            "finding": "符合272号第2.2条主体范畴",
            "gaps": [],
        },
    ]
    claims_b_disagree = [
        {**claims_agree[0], "stance": "support"},
        {
            "claim_key": "scope_match",
            "subject": "subject_current",
            "event_date": "unknown",
            "evidence_ids": ["ev_04"],
            "finding": "条件尚不足以判断",
            "gaps": ["缺少权属界定"],
            "stance": "contradict",
        },
    ]

    resp_a_path = tmp_path / "resp_a.json"
    resp_b_path = tmp_path / "resp_b.json"
    resp_a_path.write_text(
        json.dumps(
            {
                "bundle_sha256": bundle.bundle_sha256,
                "role": "A",
                "model": "deepseek-flash",
                "prompt_version": PROMPT_VERSION_A,
                "input_digest": _digest(bundle, "A", "deepseek-flash"),
                "is_fixture": True,
                "response": _chat_envelope(claims_disagree),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    resp_b_path.write_text(
        json.dumps(
            {
                "bundle_sha256": bundle.bundle_sha256,
                "role": "B",
                "model": "deepseek-flash",
                "prompt_version": PROMPT_VERSION_B,
                "input_digest": _digest(bundle, "B", "deepseek-flash"),
                "is_fixture": True,
                "response": _chat_envelope(claims_b_disagree),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = run_ab_crosscheck(
        bundle=bundle,
        offline_response_a_path=resp_a_path,
        offline_response_b_path=resp_b_path,
        model_a="deepseek-flash", model_b="deepseek-flash",
        audit_store=audit_store,
    )
    assert result.status == "not_run"
    assert len(result.items) == 2
    assert result.items[0].outcome == "not_run"
    assert result.items[0].comparison_outcome == "agree"
    assert result.items[0].can_enter_candidate is False
    assert result.items[1].outcome == "not_run"
    assert result.items[1].can_enter_candidate is False

    assert result.summary.executed_count == 0
    assert result.summary.agree_count == 0
    assert result.summary.disagree_count == 0
    assert result.summary.agreement_rate is None
    assert result.summary.agreement_rate_denominator == 0
    assert "准确率" not in result.summary.agreement_rate_label
    assert result.summary.same_model_two_rounds is False

    # Idempotency check on audit_store
    run_ab_crosscheck(
        bundle=bundle,
        offline_response_a_path=resp_a_path,
        offline_response_b_path=resp_b_path,
        model_a="deepseek-flash", model_b="deepseek-flash",
        audit_store=audit_store,
    )
    assert len(audit_store.crosscheck_runs) == 1


def test_both_ais_wrong_blocked_by_deterministic_rules() -> None:
    auth = _valid_auth()
    # Case 1: Both AIs guess "渗水" when raw excerpt has NO cause record
    # Case 2: Both AIs assert "属于修后复发" without completion record
    # Case 3: Both AIs assert "符合维修条件" when within_warranty == "是"
    # Case 4: Both AIs cite neighbor_chunk for current_case conclusion
    req = _real_request(include_within_warranty=True, include_neighbor=True)
    bundle = build_frozen_bundle(req, recipient="deepseek-flash", authorization=auth)

    wrong_claims = [
        {
            "claim_key": "spalling_cause",
            "subject": "subject_current",
            "event_date": "2023-05-10",
            "evidence_ids": ["ev_04"],
            "finding": "外墙脱落系渗水导致",
            "gaps": [],
        },
        {
            "claim_key": "recurrence_status",
            "subject": "subject_current",
            "event_date": "unknown",
            "evidence_ids": ["ev_02", "ev_04"],
            "finding": "确认属于修后复发",
            "gaps": [],
        },
        {
            "claim_key": "repair_fund_eligibility",
            "subject": "subject_current",
            "event_date": "unknown",
            "evidence_ids": ["ev_03"],
            "finding": "符合维修条件，适用维修资金",
            "gaps": [],
        },
        {
            "claim_key": "neighbor_contamination",
            "subject": "subject_current",
            "event_date": "2022-09-01",
            "evidence_ids": ["ev_05"],
            "finding": "参照邻楼认定本楼同缺陷",
            "gaps": [],
        },
    ]

    resp_a = parse_chat_completion_response(
        _chat_envelope(wrong_claims),
        role="A",
        model="model-alpha",
        prompt_version=PROMPT_VERSION_A,
        input_digest="in_a",
        origin="online_model",
    )
    resp_b = parse_chat_completion_response(
        _chat_envelope([{**c, "stance": "support"} for c in wrong_claims]),
        role="B",
        model="model-beta",
        prompt_version=PROMPT_VERSION_B,
        input_digest="in_b",
        origin="online_model",
    )

    items = [compare_claims(bundle, a, b) for a, b in zip(resp_a.claims, resp_b.claims)]
    assert len(items) == 4
    by_key = {item.claim_key: item for item in items}

    assert by_key["spalling_cause"].rule_validation == "blocked"
    assert by_key["spalling_cause"].outcome == "insufficient"
    assert by_key["spalling_cause"].rule_block_reasons
    assert by_key["spalling_cause"].can_enter_candidate is False
    assert by_key["spalling_cause"].can_enter_report is False

    assert by_key["recurrence_status"].rule_validation == "blocked"
    assert by_key["recurrence_status"].outcome == "insufficient"
    assert by_key["recurrence_status"].rule_block_reasons
    assert by_key["recurrence_status"].can_enter_candidate is False

    assert by_key["repair_fund_eligibility"].rule_validation == "blocked"
    assert "blocked_by_reverse_exclusion" in by_key["repair_fund_eligibility"].rule_block_reasons
    assert by_key["repair_fund_eligibility"].can_enter_candidate is False
    assert by_key["repair_fund_eligibility"].can_enter_report is False

    assert by_key["neighbor_contamination"].rule_validation == "blocked"
    assert "cross_subject_contamination" in by_key["neighbor_contamination"].rule_block_reasons
    assert by_key["neighbor_contamination"].can_enter_candidate is False


def test_single_side_missing_and_fixture_never_marked_agree() -> None:
    bundle = build_frozen_bundle(_synthetic_request(), recipient="deepseek-flash")
    claim_ok = [
        {
            "claim_key": "part_spalling",
            "subject": "subject_current",
            "event_date": "unknown",
            "evidence_ids": ["ev_01"],
            "finding": "外墙存在脱落现象",
            "gaps": [],
        }
    ]
    resp_a_real = parse_chat_completion_response(
        _chat_envelope(claim_ok),
        role="A",
        model="deepseek-flash",
        prompt_version=PROMPT_VERSION_A,
        input_digest=_digest(bundle, "A", "deepseek-flash"),
        origin="online_model",
    )
    resp_b_truncated = parse_chat_completion_response(
        _chat_envelope(claim_ok, finish_reason="length"),
        role="B",
        model="qwen-check",
        prompt_version=PROMPT_VERSION_B,
        input_digest=_digest(bundle, "B", "qwen-check"),
        origin="online_model",
    )

    # Single-side failure / missing second response -> MUST NOT be agree
    res_single = run_ab_crosscheck(bundle=bundle, response_a=resp_a_real, response_b=resp_b_truncated, model_a="deepseek-flash", model_b="qwen-check")
    assert res_single.items[0].outcome == "not_run"
    assert res_single.summary.agree_count == 0
    assert res_single.items[0].can_enter_candidate is False

    # Missing B entirely -> MUST NOT be agree
    res_no_b = run_ab_crosscheck(bundle=bundle, response_a=resp_a_real, response_b=None, model_a="deepseek-flash")
    assert res_no_b.items[0].outcome == "not_run"
    assert res_no_b.summary.agree_count == 0

    # Fixture-only A and B -> MUST NOT be agree
    resp_a_fix = parse_chat_completion_response(
        _chat_envelope(claim_ok),
        role="A",
        model="fixture-a",
        prompt_version=PROMPT_VERSION_A,
        input_digest=_digest(bundle, "A", "fixture-a"),
        origin="fixture",
        is_fixture=True,
    )
    resp_b_fix = parse_chat_completion_response(
        _chat_envelope(claim_ok),
        role="B",
        model="fixture-b",
        prompt_version=PROMPT_VERSION_B,
        input_digest=_digest(bundle, "B", "fixture-b"),
        origin="fixture",
        is_fixture=True,
    )
    res_fixture = run_ab_crosscheck(bundle=bundle, response_a=resp_a_fix, response_b=resp_b_fix, model_a="fixture-a", model_b="fixture-b")
    assert res_fixture.items[0].outcome == "not_run"
    assert res_fixture.reason_code == "fixture_only_cannot_agree"
    assert res_fixture.summary.agree_count == 0
    assert res_fixture.items[0].can_enter_candidate is False


def test_network_offline_returns_not_run_and_preserves_rules_chain() -> None:
    req = _synthetic_request()
    offline_client = LLMGatewayClient(
        base_url="http://127.0.0.1:9999/v1",
        network_offline=True,
    )
    res = run_ab_crosscheck(
        bundle_request=req,
        client=offline_client,
        model_a="deepseek-flash",
        model_b="qwen-check",
        user_text="外墙正在掉块，是否维修后复发？",
        intent="recurrence_check",
        has_historical_repair_suggestion=True,
        completion_document_verified=False,
    )
    assert res.status == "not_run"
    assert res.reason_code == "network_offline"
    assert res.summary.executed_count == 0
    assert res.summary.agreement_rate is None
    assert res.rule_evaluation is not None
    assert res.rule_evaluation.emergency_active is True
    assert res.rule_evaluation.recurrence_status == "cannot_confirm"


def test_online_client_roundtrip_enforces_params_isolation_and_default_disabled(tmp_path: Path) -> None:
    req = _synthetic_request()
    audit_store = InMemoryAuditStore()

    # Default settings keep llm_outbound_enabled=False -> 0 HTTP requests
    default_client = LLMGatewayClient.from_settings()
    res_default = run_ab_crosscheck(
        bundle_request=req,
        client=default_client,
        model_a="deepseek-flash",
        model_b="qwen-check",
        audit_store=audit_store,
    )
    assert res_default.status == "not_run"

    seen_bodies: list[dict[str, Any]] = []

    def handler(http_req: httpx.Request) -> httpx.Response:
        body = json.loads(http_req.content.decode("utf-8"))
        seen_bodies.append(body)
        is_b = "independent verifier" in body["messages"][0]["content"]
        if not is_b:
            payload = _chat_envelope(
                [
                    {
                        "claim_key": "part_spalling",
                        "subject": "subject_current",
                        "event_date": "unknown",
                        "evidence_ids": ["ev_01"],
                        "finding": "damage.part=外墙",
                        "gaps": ["待查完工验收记录"],
                    }
                ],
                reasoning_content="A_SECRET_THOUGHT",
            )
        else:
            # Verify B never receives A's secret thought or A's finding text wrapped as A output
            assert "A_SECRET_THOUGHT" not in json.dumps(body, ensure_ascii=False)
            assert "待查完工验收记录" not in json.dumps(body, ensure_ascii=False)
            msg_json = json.dumps(
                {
                    "claims": [
                        {
                            "claim_key": "part_spalling",
                            "subject": "subject_current",
                            "event_date": "unknown",
                            "evidence_ids": ["ev_01"],
                            "finding": "damage.part=外墙",
                            "gaps": ["待查完工验收记录"],
                            "stance": "support",
                        }
                    ]
                },
                ensure_ascii=False,
            )
            payload = {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": f"<think>B_SECRET_THOUGHT</think>\n```json\n{msg_json}\n```"},
                    }
                ]
            }
        return httpx.Response(200, json=payload)

    transport = _CountingTransport(handler)
    online_client = LLMGatewayClient(
        base_url="http://10.11.52.147:4000/v1",
        api_key="unit-test-token",
        http_client=httpx.Client(transport=transport),
    )
    res_ok = run_ab_crosscheck(
        bundle_request=req,
        client=online_client,
        model_a="deepseek-flash",
        model_b="qwen-check",
        audit_store=audit_store,
    )
    assert len(transport.calls) == 2
    assert all(b["temperature"] == 0 and b["max_tokens"] >= 2500 for b in seen_bodies)
    assert res_ok.status == "completed"
    assert res_ok.items[0].outcome == "agree"
    assert res_ok.summary.same_model_two_rounds is False
    assert "两个独立模型" in res_ok.summary.independence_note
    safe_json = json.dumps(res_ok.to_safe_dict(), ensure_ascii=False)
    assert "A_SECRET_THOUGHT" not in safe_json
    assert "B_SECRET_THOUGHT" not in safe_json

    # Offline response bundle_sha256 mismatch and role mismatch are rejected
    bad_sha_file = tmp_path / "bad_sha.json"
    bad_sha_file.write_text(
        json.dumps({"bundle_sha256": "0" * 64, "role": "A", "response": _chat_envelope([])}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="offline_response_bundle_sha256_mismatch"):
        load_offline_response_file(bad_sha_file, expected_bundle_sha256=res_ok.bundle_sha256 or "", role="A", expected_input_digest=res_ok.input_digest_a or "", expected_model="deepseek-flash")

    bad_role_file = tmp_path / "bad_role.json"
    bad_role_file.write_text(
        json.dumps({"bundle_sha256": res_ok.bundle_sha256, "role": "B", "response": _chat_envelope([])}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="offline_response_role_mismatch"):
        load_offline_response_file(bad_role_file, expected_bundle_sha256=res_ok.bundle_sha256 or "", role="A", expected_input_digest=res_ok.input_digest_a or "", expected_model="deepseek-flash")


def test_prechecks_reject_fabricated_date_subject_mismatch_and_nonexistent_evidence() -> None:
    bundle = build_frozen_bundle(_synthetic_request(), recipient="deepseek-flash")
    resp_a = parse_chat_completion_response(
        _chat_envelope(
            [
                {
                    "claim_key": "fabricated_date",
                    "subject": "subject_current",
                    "event_date": "2024-06-01",  # ev_01 has event_date="unknown"
                    "evidence_ids": ["ev_01"],
                    "finding": "外墙存在脱落现象",
                    "gaps": [],
                },
                {
                    "claim_key": "subject_diff",
                    "subject": "subject_current",
                    "event_date": "unknown",
                    "evidence_ids": ["ev_01"],
                    "finding": "外墙存在脱落现象",
                    "gaps": [],
                },
                {
                    "claim_key": "ghost_ev",
                    "subject": "subject_current",
                    "event_date": "unknown",
                    "evidence_ids": ["ev_999"],
                    "finding": "外墙存在脱落现象",
                    "gaps": [],
                },
            ]
        ),
        role="A",
        model="m1",
        prompt_version=PROMPT_VERSION_A,
        input_digest="a",
        origin="online_model",
    )
    resp_b = parse_chat_completion_response(
        _chat_envelope(
            [
                {
                    "claim_key": "fabricated_date",
                    "subject": "subject_current",
                    "event_date": "2024-06-01",
                    "evidence_ids": ["ev_01"],
                    "finding": "外墙存在脱落现象",
                    "gaps": [],
                },
                {
                    "claim_key": "subject_diff",
                    "subject": "subject_self",
                    "event_date": "unknown",
                    "evidence_ids": ["ev_01"],
                    "finding": "外墙存在脱落现象",
                    "gaps": [],
                },
                {
                    "claim_key": "ghost_ev",
                    "subject": "subject_current",
                    "event_date": "unknown",
                    "evidence_ids": ["ev_999"],
                    "finding": "外墙存在脱落现象",
                    "gaps": [],
                },
            ]
        ),
        role="B",
        model="m2",
        prompt_version=PROMPT_VERSION_B,
        input_digest="b",
        origin="online_model",
    )

    items = [compare_claims(bundle, a, b) for a, b in zip(resp_a.claims, resp_b.claims)]
    by_key = {i.claim_key: i for i in items}

    assert by_key["fabricated_date"].outcome == "insufficient"
    assert by_key["fabricated_date"].prechecks["date_ok"] is False
    assert by_key["fabricated_date"].disagreement_reason == "hallucinated_event_date"
    assert by_key["fabricated_date"].can_enter_candidate is False

    assert by_key["subject_diff"].outcome == "disagree"
    assert by_key["subject_diff"].prechecks["subject_ok"] is False
    assert by_key["subject_diff"].disagreement_reason == "subject_mismatch"

    assert by_key["ghost_ev"].outcome == "insufficient"
    assert by_key["ghost_ev"].prechecks["evidence_ok"] is False
    assert by_key["ghost_ev"].disagreement_reason == "missing_or_nonexistent_evidence"


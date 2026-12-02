"""R04-02/10/11/12: deterministic fixtures and MockTransport only, no DB/network."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
import json
from types import SimpleNamespace

import httpx
import pytest

from app.llm_gateway import (
    BundleBuildRequest, CellExcerptInput, FactInput, InMemoryAuditStore,
    LLMGatewayClient, OutboundPolicyError, ParsedClaim, PROMPT_VERSION_A,
    PROMPT_VERSION_B, SourceProvenance, SupportedAssertion, UnknownItemInput,
    build_chat_request_payload, build_frozen_bundle, chat_request_digest,
    compare_claims, export_offline_bundle, load_offline_response_file,
    parse_chat_completion_response, run_ab_crosscheck,
)
from app.llm_gateway import client as client_module, policy
from app.services import crosscheck_service as service
from tests.wave04.test_llm_gateway import (
    _chat_envelope, _real_request, _synthetic_request, _valid_auth, no_external_io,
)


def _claim(**changes):
    defaults = dict(claim_key="observation", subject="subject_current", event_date="unknown",
                    evidence_ids=("ev_01",), finding="damage.part=外墙", gaps=())
    defaults.update(changes)
    return ParsedClaim(**defaults)


def _response(bundle, role, claims=None, **changes):
    model = f"model-{role}"
    response = parse_chat_completion_response(
        _chat_envelope([c.to_dict() for c in (claims or [_claim()])]),
        role=role, model=model,
        prompt_version=PROMPT_VERSION_A if role == "A" else PROMPT_VERSION_B,
        input_digest=chat_request_digest(bundle, role=role, model=model),
        origin="fixture", is_fixture=True,
    )
    return replace(response, **changes)


def _run(bundle, a, b):
    return run_ab_crosscheck(bundle=bundle, model_a="model-A", model_b="model-B", response_a=a, response_b=b)


@pytest.mark.parametrize("leg", ["A", "B"])
@pytest.mark.parametrize("mismatch", ["version", "bundle_digest", "role", "model", "prompt", "body", "output", "finish", "origin"])
def test_every_direct_response_must_match_the_actual_request(leg, mismatch):
    request = _synthetic_request()
    bundle = build_frozen_bundle(request, recipient="test")
    responses = {role: _response(bundle, role) for role in ("A", "B")}
    if mismatch == "version":
        old = build_frozen_bundle(replace(request, fact_version=2), recipient="test")
        responses[leg] = _response(old, leg)
    else:
        changes = {
            "bundle_digest": dict(input_digest=bundle.bundle_sha256),
            "role": dict(role="B" if leg == "A" else "A"),
            "model": dict(model="another-model"),
            "prompt": dict(prompt_version="old-prompt"),
            "body": dict(input_digest=chat_request_digest(bundle, role=leg, model=f"model-{leg}", max_tokens=3000)),
            "output": dict(output_digest="tampered"),
            "finish": dict(finish_reason="length"),
            "origin": dict(origin="not_run"),
        }[mismatch]
        responses[leg] = replace(responses[leg], **changes)
    result = _run(bundle, responses["A"], responses["B"])
    assert result.status == "rejected"
    assert result.reason_code.startswith("response_")
    assert result.summary.executed_count == 0
    assert not any(item.can_enter_candidate for item in result.items)
    assert result.run_record.fact_version == request.fact_version


@pytest.mark.parametrize("field,value", [("case_id", 9002), ("publish_id", 13), ("fact_version", 4)])
def test_bundle_binding_distinguishes_case_publish_and_fact_snapshot(field, value):
    request = _synthetic_request()
    a = build_frozen_bundle(request, recipient="test")
    b = build_frozen_bundle(replace(request, **{field: value}), recipient="test")
    assert a.bundle_sha256 != b.bundle_sha256
    result = _run(b, _response(a, "A"), _response(a, "B"))
    assert result.status == "rejected"


def test_fixture_logic_does_not_enter_model_run_denominator():
    bundle = build_frozen_bundle(_synthetic_request(), recipient="test")
    a, b = _response(bundle, "A"), _response(bundle, "B")
    logic = compare_claims(bundle, a.claims[0], b.claims[0])
    assert logic.outcome == "agree" and logic.can_enter_candidate
    result = _run(bundle, a, b)
    assert result.status == "not_run"
    assert result.items[0].outcome == "not_run"
    assert result.items[0].comparison_outcome == "agree"
    assert not result.items[0].can_enter_candidate
    assert result.summary.executed_count == result.summary.agreement_rate_denominator == 0
    assert result.summary.not_run_count == 1
    assert result.summary.agreement_rate is None
    assert result.run_record.summary["response_bindings"]["A"]["is_fixture"] is True


@pytest.mark.parametrize("field,value,error", [
    ("input_digest", "bundle", "input_digest"),
    ("input_digest", None, "input_digest"),
    ("role", "B", "role"),
    ("model", "other", "model"),
    ("prompt_version", "old", "prompt_version"),
])
def test_offline_import_uses_recorded_request_binding(tmp_path, field, value, error):
    bundle = build_frozen_bundle(_synthetic_request(), recipient="offline_bundle")
    digest = chat_request_digest(bundle, role="A", model="model-A")
    data = dict(bundle_sha256=bundle.bundle_sha256, role="A", model="model-A",
                prompt_version=PROMPT_VERSION_A, input_digest=digest, is_fixture=True,
                response=_chat_envelope([_claim().to_dict()]))
    data[field] = bundle.bundle_sha256 if value == "bundle" else value
    path = tmp_path / "response.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match=f"offline_response_{error}_mismatch"):
        load_offline_response_file(path, expected_bundle_sha256=bundle.bundle_sha256,
                                   role="A", expected_input_digest=digest,
                                   expected_model="model-A", expected_prompt_version=PROMPT_VERSION_A)


@pytest.mark.parametrize("leg", ["A", "B"])
@pytest.mark.parametrize("bad_kind", ["neighbor", "other_current", "history", "date", "mixed_dates", "unknown_date"])
def test_each_leg_checks_every_evidence_object_and_date(leg, bad_kind):
    facts = [
        FactInput("damage.part", "外墙", "confirmed", "one",
                  SourceProvenance.synthetic(source_id="one", fields=["damage.part"]), event_date="2023-05-10"),
        FactInput("damage.part", "外墙", "confirmed", "two",
                  SourceProvenance.synthetic(source_id="two", fields=["damage.part"]),
                  event_date="2023-05-10" if bad_kind == "other_current" else "2022-09-01",
                  subject_ref="other_current" if bad_kind == "other_current" else "subject_current"),
        FactInput("damage.part", "外墙", "confirmed", "three",
                  SourceProvenance.synthetic(source_id="three", fields=["damage.part"])),
    ]
    ex = CellExcerptInput("neighbor_reference" if bad_kind == "neighbor" else "self_history",
                          "neighbor_1" if bad_kind == "neighbor" else "subject_self", "记录", "外墙",
                          "historical", SourceProvenance.synthetic(source_id="history", fields=["excerpt"]),
                          event_date="2023-05-10")
    bundle = build_frozen_bundle(BundleBuildRequest(1, 1, 1, "repair_fund", facts=facts, cell_excerpts=[ex]), recipient="test")
    good = _claim(event_date="2023-05-10")
    ids = {"neighbor": ("ev_04",), "history": ("ev_04",), "other_current": ("ev_02",),
           "date": ("ev_02",), "mixed_dates": ("ev_01", "ev_02"), "unknown_date": ("ev_03",)}[bad_kind]
    bad = replace(good, evidence_ids=ids)
    result = compare_claims(bundle, bad if leg == "A" else good, bad if leg == "B" else good)
    assert not result.can_enter_candidate
    assert result.rule_validation == "blocked"
    assert result.outcome == "insufficient"
    if bad_kind in {"neighbor", "other_current", "history"}:
        assert result.disagreement_reason == "cross_subject_contamination"
    else:
        assert result.disagreement_reason in {"event_date_not_grounded", "hallucinated_event_date"}


@pytest.mark.parametrize("finding", [
    "外墙脱落系老化导致", "外墙脱落系温差应力导致", "维修已经完成，本次是维修后再次脱落",
    "工程已交付使用，面层随后再度剥落", "Weathering caused the damage", "The works are finished",
])
def test_same_wrong_paraphrases_cannot_supply_their_own_semantic_support(finding):
    bundle = build_frozen_bundle(_synthetic_request(), recipient="test")
    claim = _claim(claim_key="generic", finding=finding)
    result = compare_claims(bundle, claim, claim)
    assert not result.can_enter_candidate
    assert result.rule_validation == "blocked"


@pytest.mark.parametrize("assertion_type,finding", [
    ("cause_inference", "外墙脱落系温差应力导致"),
    ("completion_confirmed", "维修已经完成"),
])
def test_reviewed_semantic_support_is_required_in_each_legs_own_evidence(assertion_type, finding):
    provenance = SourceProvenance.synthetic(source_id="verified", fields=["excerpt", "supported_assertions"])
    excerpt = CellExcerptInput("self_history", "subject_self", "核验记录", "记录内容",
                              "verified", provenance, "2023-05-10",
                              (SupportedAssertion(finding, assertion_type),))
    request = BundleBuildRequest(1, 1, 1, "repair_fund", cell_excerpts=[excerpt, replace(excerpt, internal_evidence_id="unsupported", supported_assertions=())])
    bundle = build_frozen_bundle(request, recipient="test")
    claim = _claim(subject="subject_self", event_date="2023-05-10", finding=finding)
    assert compare_claims(bundle, claim, claim).can_enter_candidate
    unsupported = replace(claim, evidence_ids=("ev_02",))
    assert not compare_claims(bundle, claim, unsupported).can_enter_candidate
    assert not compare_claims(bundle, unsupported, claim).can_enter_candidate


def test_unknown_items_require_controlled_slot_or_reviewed_authorized_source(tmp_path):
    request, auth = _real_request(), _valid_auth()
    out = tmp_path / "blocked" / "bundle.json"
    with pytest.raises(OutboundPolicyError, match="unknown_item_not_authorized"):
        export_offline_bundle(replace(request, unknown_items=["请联系王小明核查；工单TEST-88221"]), out, authorization=auth)
    assert not out.parent.exists()
    unknown = UnknownItemInput("待核验补充记录", SourceProvenance.real_record(
        source_kind="inspection_record", source_id="unknown-source", org_code="01029", fields=["unknown_items"],
    ))
    for restricted in [auth, replace(auth, allowed_sources=auth.allowed_sources | {"unknown-source"})]:
        with pytest.raises(OutboundPolicyError):
            export_offline_bundle(replace(request, unknown_items=[unknown]), out, authorization=restricted)
        assert not out.parent.exists()
    authorized = replace(auth, allowed_sources=auth.allowed_sources | {"unknown-source"},
                         allowed_fields=auth.allowed_fields | {"unknown_items"})
    frozen = export_offline_bundle(replace(request, unknown_items=[unknown]), out, authorization=authorized)
    assert frozen.outbound_payload["unknown_items"] == [unknown.text]
    assert out.is_file()


@pytest.mark.parametrize("mutation", ["expired", "revoked", "recipient", "model", "purpose", "fields", "missing_resolver"])
def test_live_authorization_checked_at_send_and_zero_calls_on_failure(mutation, monkeypatch):
    calls = []
    transport = httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(200, json=_chat_envelope([])))
    recipient = "https://model-a.invalid/v1/chat/completions#model=model-A"
    auth = _valid_auth(allowed_recipients=frozenset({recipient}))
    bundle = build_frozen_bundle(_real_request(), recipient=recipient, authorization=auth)
    assert bundle.audit_record.allowed
    current = auth
    base_url, model = "https://model-a.invalid/v1", "model-A"
    if mutation == "expired":
        monkeypatch.setattr(policy, "utc_now", lambda: auth.expires_at + timedelta(seconds=1))
    elif mutation == "revoked":
        current = replace(auth, revoked=True)
    elif mutation == "recipient":
        base_url = "https://model-b.invalid/v1"
    elif mutation == "model":
        model = "model-B"
    elif mutation == "purpose":
        current = replace(auth, allowed_purposes=frozenset({"other"}))
    elif mutation == "fields":
        current = replace(auth, allowed_fields=frozenset({"damage.part"}))
    audits = InMemoryAuditStore()
    client = LLMGatewayClient(base_url=base_url, http_client=httpx.Client(transport=transport),
                             authorization_resolver=None if mutation == "missing_resolver" else lambda ref: current,
                             audit_store=audits)
    response = client.invoke_bundle(bundle, role="A", model=model)
    assert response.status == "not_run"
    assert not calls
    assert audits.outbound_audits[-1].allowed is False
    assert audits.outbound_audits[-1].recipient == client.recipient_for_model(model)


@pytest.mark.parametrize("mutation", ["expired", "revoked", "recipient", "offline_disabled"])
def test_offline_revalidates_after_build_before_any_directory_or_file(mutation, tmp_path, monkeypatch):
    auth = _valid_auth()
    out = tmp_path / "never_created" / "bundle.json"
    def resolve(ref):
        assert ref == auth.auth_ref
        if mutation == "expired":
            monkeypatch.setattr(policy, "utc_now", lambda: auth.expires_at + timedelta(seconds=1))
            return auth
        return replace(auth, **{
            "revoked": {"revoked": True}, "recipient": {"allowed_recipients": frozenset({"different"})},
            "offline_disabled": {"allow_offline_export": False},
        }[mutation])
    with pytest.raises(OutboundPolicyError):
        export_offline_bundle(_real_request(), out, authorization=auth, authorization_resolver=resolve)
    assert not out.parent.exists()


def test_build_request_itself_rechecks_expiry(monkeypatch):
    auth = _valid_auth()
    bundle = build_frozen_bundle(_real_request(), recipient="deepseek-flash", authorization=auth)
    monkeypatch.setattr(policy, "utc_now", lambda: auth.expires_at)
    with pytest.raises(OutboundPolicyError, match="authorization_expired"):
        build_chat_request_payload(bundle, role="A", model="deepseek-flash", authorization=auth)


def test_authorization_expiring_during_request_construction_never_reaches_transport(monkeypatch):
    recipient = "https://models.invalid/v1/chat/completions#model=model-A"
    auth = _valid_auth(allowed_recipients=frozenset({recipient}))
    bundle = build_frozen_bundle(_real_request(), recipient=recipient, authorization=auth)
    original = client_module.build_chat_request_payload
    def build(*args, **kwargs):
        result = original(*args, **kwargs)
        monkeypatch.setattr(policy, "utc_now", lambda: auth.expires_at)
        return result
    monkeypatch.setattr(client_module, "build_chat_request_payload", build)
    client = LLMGatewayClient(
        base_url="https://models.invalid/v1", authorization_resolver=lambda ref: auth,
        http_client=httpx.Client(transport=httpx.MockTransport(lambda request: pytest.fail("expired request sent"))),
    )
    response = client.invoke_bundle(bundle, role="A", model="model-A")
    assert response.status == "not_run" and response.reason_code == "authorization_expired"


@pytest.mark.parametrize("revoke_after_a", [False, True])
def test_mock_roundtrip_binds_live_grants_and_records_each_leg(revoke_after_a):
    recipients = frozenset(f"https://models.invalid/v1/chat/completions#model=model-{role}" for role in ("A", "B"))
    auth = _valid_auth(allowed_recipients=recipients)
    current = auth
    calls = []
    def transport(request):
        nonlocal current
        calls.append(request)
        model = json.loads(request.content)["model"]
        if revoke_after_a:
            current = replace(auth, revoked=True)
        return httpx.Response(200, json={**_chat_envelope([_claim().to_dict()]), "model": model})
    client = LLMGatewayClient(base_url="https://models.invalid/v1", authorization_resolver=lambda ref: current,
                             http_client=httpx.Client(transport=httpx.MockTransport(transport)))
    result = run_ab_crosscheck(bundle_request=_real_request(), authorization=auth, client=client,
                               model_a="model-A", model_b="model-B")
    assert len(calls) == (1 if revoke_after_a else 2)
    assert result.input_digest_a != result.bundle_sha256
    checks = result.run_record.summary["outbound_checks"]
    assert {a["recipient"] for a in checks} == recipients
    assert all(a["fact_version"] == 2 for a in checks)
    if revoke_after_a:
        assert result.status == "partial" and not result.outbound_audit.allowed
        assert result.summary.executed_count == 0
    else:
        assert result.status == "completed" and result.items[0].can_enter_candidate
        assert result.summary.executed_count == 1


def test_authorized_mock_send_checks_each_model_and_never_follows_redirect():
    calls = []
    recipient = "https://models.invalid/v1/chat/completions#model=model-A"
    auth = _valid_auth(allowed_recipients=frozenset({recipient}))
    bundle = build_frozen_bundle(_real_request(), recipient=recipient, authorization=auth)
    def transport(request):
        calls.append(request)
        return httpx.Response(307, headers={"location": "https://other.invalid/v1/chat/completions"})
    client = LLMGatewayClient(base_url="https://models.invalid/v1", authorization_resolver=lambda ref: auth,
                             http_client=httpx.Client(transport=httpx.MockTransport(transport), follow_redirects=True))
    assert client.invoke_bundle(bundle, role="A", model="model-A").status == "not_run"
    assert len(calls) == 1
    assert client.invoke_bundle(bundle, role="B", model="model-B").status == "not_run"
    assert len(calls) == 1


def test_online_response_model_is_checked_on_mock_transport():
    bundle = build_frozen_bundle(_synthetic_request(), recipient="test")
    raw = {**_chat_envelope([_claim().to_dict()]), "model": "wrong-model"}
    client = LLMGatewayClient(base_url="https://models.invalid/v1",
                             http_client=httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=raw))))
    result = run_ab_crosscheck(bundle=bundle, client=client, model_a="model-A", model_b="model-B")
    assert result.status == "rejected"
    assert result.reason_code == "response_model_mismatch"
    assert result.summary.executed_count == 0


def _service_dependencies(monkeypatch, *, version=1, advance_after_read=False):
    state = dict(version=version, in_transaction=False, reads=0, snapshots=[], persisted=[], events=[])
    @contextmanager
    def transaction():
        assert not state["in_transaction"]
        state["in_transaction"] = True
        try:
            yield object()
        finally:
            state["in_transaction"] = False
            if advance_after_read and state["reads"] == 1:
                state["version"] = 2
    def get_case(conn, *, case_id, org_code, for_update=False):
        assert state["in_transaction"] and for_update
        state["reads"] += 1
        return dict(case_id=case_id, fact_version=state["version"], publish_id=1, building_id=1,
                    status="asking", tracks=["repair_fund"])
    def facts(conn, *, case_id):
        assert state["in_transaction"]
        return [dict(case_id=case_id, fact_id=1, fact_key="damage.part", fact_value={"value": "外墙"},
                     fact_version=state["version"], verify_status="confirmed")]
    original = service.run_ab_crosscheck
    def run(**kwargs):
        assert not state["in_transaction"]
        state["snapshots"].append(kwargs["bundle_request"])
        return original(**kwargs)
    monkeypatch.setattr(service, "db_begin", transaction)
    monkeypatch.setattr(service, "get_case_for_org", get_case)
    monkeypatch.setattr(service, "list_active_facts", facts)
    monkeypatch.setattr(service, "get_forbidden_identifiers_for_case", lambda *a, **kw: [])
    monkeypatch.setattr(service, "get_settings", lambda: SimpleNamespace(llm_model="model-A"))
    monkeypatch.setattr(service, "run_ab_crosscheck", run)
    monkeypatch.setattr(service, "persist_outbound_audit", lambda *a: 1)
    monkeypatch.setattr(service, "persist_crosscheck_run", lambda conn, record: state["persisted"].append(record) or 1)
    monkeypatch.setattr(service, "insert_case_event", lambda *a, **kw: state["events"].append(kw))
    return state


def _run_service():
    return service.run_case_crosscheck_outside_lock(
        case_id=1, org_code="test", expected_fact_version=1, evidence_items=[], actor="test",
        user_text="v1 text", client=LLMGatewayClient(network_offline=True),
    )


def test_service_rejects_version_changed_before_task_starts(monkeypatch):
    state = _service_dependencies(monkeypatch, version=2)
    monkeypatch.setattr(service, "list_active_facts", lambda *a, **kw: pytest.fail("must reject before facts read"))
    assert _run_service() == []
    assert not state["snapshots"] and not state["persisted"] and not state["events"]


def test_service_freezes_facts_and_version_under_same_lock_and_persists_late_original_version(monkeypatch):
    state = _service_dependencies(monkeypatch, advance_after_read=True)
    assert _run_service() == []
    assert state["version"] == 2
    assert state["snapshots"][0].fact_version == 1
    assert state["snapshots"][0].facts[0].fact_value == "外墙"
    assert [record.fact_version for record in state["persisted"]] == [1]
    assert not [record for record in state["persisted"] if record.fact_version == state["version"]]
    assert state["events"][0]["detail"]["event_type"] == "crosscheck_completed_stale_version"


def test_service_unchanged_snapshot_returns_current_run(monkeypatch):
    state = _service_dependencies(monkeypatch)
    result = _run_service()
    assert result[0]["fact_version"] == 1 and result[0]["is_current"]
    assert state["persisted"][0].fact_version == 1

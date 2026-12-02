"""Pure logic regressions for R04-03/04/05/06/07 and the R04-09 freeze boundary.

Run without database fixtures:
DATABASE_URL=postgresql+psycopg://disabled:disabled@127.0.0.1:1/disabled \
  .venv/bin/python -m pytest --noconftest tests/wave04/test_review_domain_fixes.py
"""

from dataclasses import replace
from datetime import date
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.ontology.emergency import assess_emergency_danger
from core.questions import detect_building_switch_intent, normalize_fact_answer, plan_questions
from core.questions.slots import QUESTION_BY_ID
from core.report import EvidenceRecord, ExportBlockedError, build_s7_multitrack_report_json, validate_claim
from core.report.grounding import render_evidence_claim
from core.report.validator import validate_selected_editions
from core.rules.engine import evaluate_recurrence_without_completion


REPAIR = "京建发〔2010〕272号"
SAFETY = "DB11/T 637-2024"


@pytest.fixture
def fact_evidence():
    return EvidenceRecord(
        evidence_id="ev_part", kind="case_fact", subject_type="current_case",
        subject_id="case:1", case_id=1, building_id=10, org_code="test_org",
        fact_version=2, fact_key="damage.part", allowed_summary="损坏部位：外墙",
        fact_label="损坏部位", fact_value="外墙", fact_verify_status="confirmed",
    )


@pytest.fixture
def clause_evidence():
    return EvidenceRecord(
        evidence_id="ev_clause", kind="clause", subject_type="standard_clause",
        subject_id=f"{REPAIR}#2.3", edition_code=REPAIR, clause_no="2.3",
        text_part="正文", page_no=2, verified=True,
        allowed_summary="发生危及房屋使用安全情况时可按程序应急维修。",
    )


@pytest.fixture
def freeze_harness(monkeypatch, fact_evidence, clause_evidence):
    """Exercise the real freezer with bounded, in-memory repository responses."""
    from app.services import report_freeze as freezer

    class NoDatabase:
        def execute(self, *args, **kwargs):
            raise AssertionError("pure-logic test attempted database access")

    registry = {ev.evidence_id: ev for ev in (fact_evidence, clause_evidence)}
    monkeypatch.setattr(freezer, "assert_publish_snapshot_exists", lambda *a, **k: 1)
    monkeypatch.setattr(freezer, "get_building_summary", lambda *a, **k: {
        "building_alias": "测试A楼", "short_alias": "A楼",
    })
    monkeypatch.setattr(freezer, "get_forbidden_identifiers_for_case", lambda *a, **k: [])
    monkeypatch.setattr(freezer, "list_active_facts", lambda *a, **k: [])
    monkeypatch.setattr(freezer, "get_verified_clauses_for_edition", lambda *a, **k: [])
    monkeypatch.setattr(freezer, "resolve_evidence_record_for_claim",
                        lambda *a, **k: registry.get(k["evidence_id"]))
    monkeypatch.setattr(freezer, "_collect_building_history_editions", lambda *a, **k: ([], False))
    monkeypatch.setattr(freezer, "_load_track_inference_snapshots", lambda *a, **k: ({}, {}))
    monkeypatch.setattr(freezer, "determine_case_template_version", lambda row:
                        "s3_repair_fund_v1" if row["workflow_version"] == "s3" else "s7_multitrack_v1")

    def freeze(claims=None, *, workflow="s7", case_updates=None, snapshot=None):
        case = {
            "case_id": 1, "building_id": 10, "org_code": "test_org", "publish_id": 1,
            "fact_version": 2, "workflow_version": workflow, "tracks": ["repair_fund"],
            "selected_editions": [{"edition_id": REPAIR, "track": "repair_fund", "status": "现行"}],
        }
        case.update(case_updates or {})
        response = snapshot or {"_report_sections": {}, "_facts_summary": [], "_claims": []}
        return freezer.build_frozen_report_json(
            NoDatabase(), case_row=case, turn_snapshot={"response_json": response},
            revision_no=1, explicit_claims=claims,
        )

    return freeze, freezer, registry


@pytest.mark.parametrize("workflow", ["s3", "s7"])
@pytest.mark.parametrize("assertion", ["general", "current_fact", "current_conclusion", "cause_inference", "made_up_type"])
@pytest.mark.parametrize("body", [
    "本楼安全等级为Dsu，裂缝宽度99毫米，工程已完工。",
    "外墙脱落系渗水导致", "外墙脱落系温差应力导致", "维修已经完成，本次是维修后再次脱落",
])
def test_client_text_never_gains_authority_from_assertion_type(
    freeze_harness, fact_evidence, workflow, assertion, body,
):
    freeze, _, _ = freeze_harness
    claim = render_evidence_claim(fact_evidence).to_internal_dict()
    claim.update(text=body, assertion_type=assertion)
    with pytest.raises(ExportBlockedError, match="hallucinated_fact"):
        freeze([claim], workflow=workflow)


def test_server_replaces_client_assertion_and_section(fact_evidence):
    claim = render_evidence_claim(fact_evidence).model_copy(update={
        "text": fact_evidence.allowed_summary,
        "assertion_type": "safety_grade", "target_section": "current_conclusion",
    })
    validated = validate_claim(claim, evidence_registry={fact_evidence.evidence_id: fact_evidence},
                               current_case_id=1, current_fact_version=2)
    assert validated == render_evidence_claim(fact_evidence)
    assert validated.assertion_type == "current_fact"
    assert validated.target_section == "current_facts"


@pytest.mark.parametrize("assertion", ["general", "clause_citation", "current_fact"])
def test_standard_body_tampering_rejected(freeze_harness, clause_evidence, assertion):
    freeze, _, _ = freeze_harness
    claim = render_evidence_claim(clause_evidence).to_internal_dict()
    claim.update(text=f"{REPAIR} 第 2.3 条：任何房屋均可直接批准资金。", assertion_type=assertion)
    with pytest.raises(ExportBlockedError, match="hallucinated_fact"):
        freeze([claim])


@pytest.mark.parametrize("violation", ["body", "unselected_edition"])
def test_report_endpoint_maps_rejection_to_422_before_any_revision_or_job_write(
    freeze_harness, monkeypatch, fact_evidence, clause_evidence, violation,
):
    from fastapi import HTTPException
    from app.api import reports
    from app.schemas.reports import CreateReportRevisionRequest

    _, _, registry = freeze_harness
    case = {
        "case_id": 1, "building_id": 10, "org_code": "test_org", "publish_id": 1,
        "fact_version": 2, "workflow_version": "s7", "tracks": ["repair_fund"],
        "selected_editions": [REPAIR], "status": "asking",
    }
    monkeypatch.setattr(reports, "db_begin", lambda: nullcontext(None))
    monkeypatch.setattr(reports, "get_case_for_org", lambda *a, **k: case)
    monkeypatch.setattr(reports, "get_revision_by_idempotency_key", lambda *a, **k: None)
    monkeypatch.setattr(reports, "get_next_revision_no", lambda *a, **k: 1)
    monkeypatch.setattr(reports, "get_turn_snapshot_for_case", lambda *a, **k: {
        "publish_id": 1, "fact_version": 2, "response_json": {},
    })
    write = Mock(side_effect=AssertionError("revision/job write must not run"))
    status_write = Mock(side_effect=AssertionError("status write must not run"))
    monkeypatch.setattr(reports, "insert_report_revision_and_job", write)
    monkeypatch.setattr(reports, "update_case_status", status_write)
    if violation == "body":
        claim = render_evidence_claim(fact_evidence).to_internal_dict()
        claim.update(text="本楼Dsu级，裂缝99毫米，工程已完工。", assertion_type="general")
        expected_code = "hallucinated_fact"
    else:
        ev = replace(clause_evidence, edition_code="DB11/ 637-2015", subject_id="DB11/ 637-2015#2.3")
        registry[ev.evidence_id] = ev
        claim = render_evidence_claim(ev).to_internal_dict()
        expected_code = "edition_mismatch"
    payload = CreateReportRevisionRequest(turn_id=1, expected_fact_version=2,
                                          idempotency_key="pure-regression", claims=[claim])
    with pytest.raises(HTTPException) as exc:
        reports.create_report_revision(1, payload, SimpleNamespace(org_code="test_org", username="synthetic"))
    assert exc.value.status_code == 422
    assert exc.value.detail["error_code"] == expected_code
    write.assert_not_called()
    status_write.assert_not_called()


@pytest.mark.parametrize("workflow", ["s3", "s7"])
def test_existing_automatic_templates_are_rebuilt_from_evidence(
    freeze_harness, clause_evidence, workflow,
):
    freeze, _, registry = freeze_harness
    history = EvidenceRecord(
        evidence_id="ev_history", kind="excel_cell", subject_type="self_history",
        subject_id="A楼", case_id=1, building_id=10, org_code="test_org",
        event_date="2023-11-16", allowed_summary="5", cell_ref="AO9", field_label="质量保修期限",
    )
    registry[history.evidence_id] = history
    long_clause = replace(clause_evidence, allowed_summary=("按程序核查维修材料。\n" * 20))
    registry[long_clause.evidence_id] = long_clause
    # The prior automatic history card expands 5 to 5 年 and adds a historical label.
    legacy = render_evidence_claim(history).to_internal_dict()
    legacy["text"] = "[2023-11-16｜AO9] 质量保修期限（仅历史记录）：5 年"
    clause = render_evidence_claim(long_clause).to_internal_dict()
    clause["text"] = f"{REPAIR} 第 2.3 条：" + long_clause.allowed_summary.replace("\n", " ")[:140]
    snapshot = {"_report_sections": {"history_playback": {"items": []}}, "_facts_summary": [],
                "_claims": [legacy, clause]}
    result = freeze(workflow=workflow, snapshot=snapshot)
    assert result["claims"][0]["text"] == render_evidence_claim(history).text
    assert result["claims"][1]["text"] == render_evidence_claim(long_clause).text
    assert result["template_version"] == ("s3_repair_fund_v1" if workflow == "s3" else "s7_multitrack_v1")
    assert snapshot["_claims"][0]["text"] == legacy["text"]


def test_legacy_fact_resolver_label_value_is_supported(fact_evidence):
    from core.questions.slots import SLOT_BY_KEY

    label = SLOT_BY_KEY["damage.part"].label
    ev = replace(fact_evidence, allowed_summary=f"{label}：外墙", fact_label=None,
                 fact_value=None, fact_verify_status=None)
    assert render_evidence_claim(ev).text == f"本次确认事实（{label}）：外墙（状态：confirmed）"


def test_confirmed_historical_completion_remains_history_only():
    ev = EvidenceRecord(
        evidence_id="ev_hist", kind="excel_cell", subject_type="self_history", subject_id="A楼",
        allowed_summary="已完工验收，未记载此次损坏。", event_date="2023-11-16",
        field_label="历史记录", cell_ref="W9",
    )
    canonical = render_evidence_claim(ev)
    assert validate_claim(canonical, evidence_registry={ev.evidence_id: ev}) == canonical
    with pytest.raises(ExportBlockedError):
        validate_claim(canonical.model_copy(update={"target_section": "current_conclusion"}),
                       evidence_registry={ev.evidence_id: ev})


@pytest.mark.parametrize("edition,tracks,selected", [
    ("DB11/ 637-2015", ["safety"], [SAFETY]),
    ("GB 55021-2021", ["repair_fund"], [REPAIR]),
    ("GB 55021-2021", ["safety"], [SAFETY]),
    ("DB11/ 637-2015", ["safety"], ["DB11/ 637-2015"]),
])
def test_verified_clause_cannot_escape_pinned_editions(freeze_harness, clause_evidence, edition, tracks, selected):
    freeze, _, registry = freeze_harness
    ev = replace(clause_evidence, edition_code=edition, subject_id=f"{edition}#2.3")
    registry[ev.evidence_id] = ev
    with pytest.raises(ExportBlockedError, match="edition_mismatch"):
        freeze([render_evidence_claim(ev).to_internal_dict()],
               case_updates={"tracks": tracks, "selected_editions": selected})


@pytest.mark.parametrize("tracks,editions", [
    ([], [REPAIR]), (["unknown"], [REPAIR]), (["safety", "safety"], [SAFETY]),
    (["safety"], []), (["safety"], [SAFETY, SAFETY]), (["safety"], [REPAIR]),
    (["repair_fund"], ["GB 55021-2021"]), (["safety"], ["DB11/ 637-2015"]),
    (["safety"], ["unregistered-standard"]), (["repair_fund", "safety"], [REPAIR]),
])
def test_invalid_selection_fails_even_without_claims(tracks, editions):
    with pytest.raises(ExportBlockedError):
        build_s7_multitrack_report_json(
            case_id=1, revision_no=1, fact_version=1, building_alias="A楼",
            tracks=tracks, selected_editions=editions, evidence_registry={}, claims=[],
        )


def test_freezer_does_not_expand_pinned_selection_or_accept_overrides(freeze_harness):
    freeze, _, _ = freeze_harness
    assert freeze(case_updates={"tracks": ["safety"], "selected_editions": [SAFETY]})["selected_editions"] == [SAFETY]
    for update in [
        {"edition_overrides": ["DB11/ 637-2015"]},
        {"selected_editions": [{"edition_id": REPAIR, "track": "safety"}]},
        {"selected_editions": [{"edition_id": REPAIR, "track": "repair_fund", "status": "废止"}]},
        {"selected_editions": []},
    ]:
        with pytest.raises(ExportBlockedError, match="edition_mismatch"):
            freeze(case_updates=update)


def test_historical_abolished_editions_remain_reference_only():
    validate_selected_editions(["safety"], [SAFETY])
    report = build_s7_multitrack_report_json(
        case_id=1, revision_no=1, fact_version=1, building_alias="A楼",
        tracks=["safety"], selected_editions=[SAFETY], evidence_registry={}, claims=[],
        historical_editions=["DB11/ 637-2015"],
    )
    assert report["abolished_edition_warnings"][0]["current_edition_id"] == SAFETY
    assert report["sections"]["clause_references"]["items"] == []


@pytest.mark.parametrize("completion", ["去年只是报修", "没有", "没有记录", "无", "不知道", "没有完工验收", "材料可能有", "未核验"])
@pytest.mark.parametrize("verified", [False, True])
def test_negative_or_unrecognized_completion_cannot_become_recurrence(completion, verified):
    result = evaluate_recurrence_without_completion(
        {"repair.completion_or_review_record": completion, "repair.same_part_confirmed": "是"},
        completion_document_verified=verified,
    )
    assert result[0] == "cannot_confirm"
    assert any("完工" in m for m in result[3])
    assert any("复查" in m for m in result[3])


@pytest.mark.parametrize("completion", ["有", "有记录", "已完工", "有（用户自述，未核验原件）"])
@pytest.mark.parametrize("same_part", ["是", "否", "不知道", "没有", "可能是", "有"])
@pytest.mark.parametrize("verified", [False, True])
def test_recurrence_requires_verified_original_and_positive_same_part(completion, same_part, verified):
    result = evaluate_recurrence_without_completion(
        {"repair.completion_or_review_record": completion, "repair.same_part_confirmed": same_part},
        completion_document_verified=verified,
    )
    assert (result[0] == "verified_recurrence") == (verified and same_part == "是")
    if not verified:
        assert result[1] is True
        assert any("原件" in note for note in result[4])


@pytest.mark.parametrize("qid,value", [
    ("q_damage_part", "是"), ("q_build_year_era", "是"), ("q_damage_part", True),
    ("q_same_part_confirmed", "外墙"), ("q_completion_or_review_record", "材料也许有吧"),
    ("missing_question", "不知道"), ("q_damage_part", {"value": "外墙"}),
])
def test_slot_rejects_invalid_enumeration(qid, value):
    with pytest.raises(ValueError):
        normalize_fact_answer(qid, value)


def test_every_designed_option_and_unknown_is_preserved():
    for qid, question in QUESTION_BY_ID.items():
        for option in question["options"]:
            value, status = normalize_fact_answer(qid, option["value"])
            assert value and status in {"confirmed", "unknown"}
        for unknown in ("不知道", "无法现场测得", "不适用"):
            assert normalize_fact_answer(qid, unknown) == (unknown, "unknown")
    assert normalize_fact_answer("q_completion_or_review_record", "去年只是报修") == ("无", "confirmed")
    assert normalize_fact_answer("q_completion_or_review_record", "没有") == ("无", "confirmed")
    for value in (True, "有", "有记录", "已完工"):
        assert normalize_fact_answer("q_completion_or_review_record", value) == (
            "有（用户自述，系统未核验原件）", "confirmed",
        )


@pytest.mark.parametrize("text,expected", [
    ("2026年12月2日现场外墙正在掉块", True),
    ("2026年12月2日现场承重构件断裂", True),
    ("2026-12-02现场外墙正在掉块", True),
    ("2026/12/02现场楼体明显倾斜", True),
    ("2026年现场承重墙断裂", True),
    ("2026年12月2日旧报告写着：‘外墙正在掉块’", False),
    ("旧报告中2023年现场外墙正在掉块", False),
    ("2023年外墙正在掉块", False),
    ("去年外墙正在掉块", False),
    ("旧报告写着：外墙正在掉块", False),
    ("旧报告写着‘外墙正在掉块’，但现在现场承重墙断裂", True),
    ("2026年12月2日现场未见承重构件断裂", False),
])
def test_dated_current_danger_and_historical_citations(text, expected):
    assessment = assess_emergency_danger(text, as_of=date(2026, 12, 2))
    assert assessment.active is expected
    if expected:
        plan = plan_questions(tracks=["repair_fund", "safety"], facts={}, emergency_active=True)
        assert not plan.questions
        assert "严禁人员靠近" in assessment.warning_text


@pytest.mark.parametrize("text", [
    "隔壁 B 楼正在掉块，不要新建评估事项",
    "隔壁 B 楼正在掉块，不是作为对比参考",
    "隔壁 B 楼正在掉块，不想新建评估事项",
    "隔壁 B 楼正在掉块，不能新建评估事项",
    "隔壁 B 楼正在掉块，不作对比参考",
    "隔壁 B 楼正在掉块，物业说‘新建评估事项’",
    '隔壁 B 楼正在掉块，记录写着"作为对比参考"',
    "隔壁 B 楼是新建的房屋，外墙正在掉块",
    "隔壁 B 楼新建评估事项是否合适",
    "不是作为对比参考",
])
def test_neighbor_negation_quotes_and_descriptions_keep_clarification(text):
    result = detect_building_switch_intent(text, current_building_label="A楼")
    assert result.detected
    assert result.needs_clarification
    assert result.suggested_mode == "ambiguous"


@pytest.mark.parametrize("text,mode", [
    ("把隔壁 B 楼作为对比参考", "compare_reference"),
    ("为 B 楼新建评估事项", "new_case"),
    ("新建独立评估事项", "new_case"),
    ("作为对比参考", "compare_reference"),
])
def test_positive_neighbor_choices_remain_supported(text, mode):
    result = detect_building_switch_intent(text, current_building_label="A楼")
    assert result.suggested_mode == mode
    assert not result.needs_clarification


def test_inference_loader_never_reads_old_formal_rows():
    from app.services.report_freeze import _load_track_inference_snapshots

    class DiagnosticConnection:
        def execute(self, statement, params):
            sql = str(statement)
            assert "inference_result" not in sql
            assert "backtest_run" not in sql
            assert "case_inference_diagnostic" in sql
            assert params == {"case_id": 1, "fact_version": 2}
            return self

        def mappings(self):
            return self

        def all(self):
            return [{"track": "repair_fund", "mode": "rule_only",
                     "reason_code": "online_retrieval_not_bound", "payload": {}}]

    diagnostics, formal = _load_track_inference_snapshots(DiagnosticConnection(), case_id=1, fact_version=2)
    assert diagnostics["repair_fund"]["reason_code"] == "online_retrieval_not_bound"
    assert formal == {}


def test_freezer_never_presents_legacy_formal_inference_as_verified(freeze_harness, monkeypatch):
    freeze, freezer, _ = freeze_harness
    monkeypatch.setattr(freezer, "_load_track_inference_snapshots", lambda *a, **k: ({}, {
        "repair_fund": {"outcome": "tendency", "backtest_status": "published",
                        "distribution": {"eligible": 1.0}, "n_eff": 30},
    }))
    section = freeze()["track_sections"][0]
    assert section["backtest_status"] == "unverified"
    assert section["distribution"] is None
    assert section["n_eff"] is None
    assert section["reason_code"] == "online_retrieval_not_bound"


def test_catalog_distribution_keeps_historical_label_and_no_effective_sample_size(freeze_harness, monkeypatch):
    freeze, freezer, _ = freeze_harness
    monkeypatch.setattr(freezer, "_load_track_inference_snapshots", lambda *a, **k: ({
        "repair_fund": {"mode": "rejected_unverified", "reason_code": "online_retrieval_not_bound",
                        "payload": {"distribution": {"eligible": 1.0}, "sample_count": 30, "n_eff": 30}},
    }, {}))
    section = freeze()["track_sections"][0]
    assert section["distribution"] == {"eligible": 1.0}
    assert section["n_eff"] is None
    assert section["backtest_status"] == "unverified"
    assert any("历史目录样本统计" in note for note in section["boundary_notes"])

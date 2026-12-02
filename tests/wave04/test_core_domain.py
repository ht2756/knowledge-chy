"""Pure-Python unit tests for Wave-04 core domain packages (ontology, questions, rules, report)."""

from __future__ import annotations

import math
import subprocess
import sys

import pytest

from core.ontology import (
    EMERGENCY_WARNING_TEXT,
    assess_emergency_danger,
    detect_active_emergency,
    is_common_part_name,
    is_load_bearing_part_name,
    is_unknown_value,
    normalize_answer_value,
    normalize_defect,
    normalize_grade_label,
    normalize_part,
    normalize_severity,
    normalize_unknown_kind,
)
from core.questions import (
    TIER1_QUESTIONS_DEF,
    TIER2_SLOTS,
    Tier2Candidate,
    compute_slot_information_gain,
    detect_building_switch_intent,
    is_old_standard_request,
    normalize_fact_answer,
    pending_s3_questions,
    plan_questions,
    resolve_intent,
)
from core.report import (
    ClaimTuple,
    EvidenceRecord,
    ExportBlockedError,
    TrackReportSection,
    assert_no_forbidden_tokens,
    build_s3_report_json,
    build_s7_multitrack_report_json,
    render_neighbor_reference_line,
    render_self_history_line,
    resolve_abolished_edition_notices,
    validate_claim,
    validate_template_version,
)
from core.rules import (
    AICandidateClaim,
    EvidenceDescriptor,
    evaluate_case_rules,
    validate_ai_claims_against_rules,
)


# ---------------------------------------------------------------------------
# 0. Zero web/DB dependency isolation
# ---------------------------------------------------------------------------


def test_core_packages_have_zero_web_or_db_dependencies() -> None:
    code = (
        "import sys; "
        "import core.ontology, core.questions, core.rules, core.report; "
        "bad = [m for m in sys.modules if m.startswith(('fastapi', 'sqlalchemy', 'starlette', 'app', 'psycopg'))]; "
        "assert not bad, f'Forbidden imports found: {bad}'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout


# ---------------------------------------------------------------------------
# 1. core/ontology tests
# ---------------------------------------------------------------------------


def test_ontology_normalization_and_unknowns() -> None:
    assert normalize_part("外立面") == "外墙"
    assert normalize_part("墙皮") == "抹灰层"
    assert normalize_part("挑梁") == "悬挑梁"
    assert normalize_part("不知道") is None
    assert normalize_part("无法现场测得") is None

    assert normalize_defect("掉块") == "脱落"
    assert normalize_defect("开裂") == "裂缝"
    assert normalize_defect("渗水") == "渗漏"
    assert normalize_defect("起鼓") == "空鼓"
    assert normalize_defect("不适用") is None

    assert normalize_severity("剧烈") == "严重"
    assert normalize_severity("显著") == "明显"
    assert normalize_grade_label("Bsu级", track="safety") == "Bsu"
    assert normalize_grade_label("符合维修条件", track="repair_fund") == "eligible"
    assert normalize_grade_label("不知道", track="safety") is None

    assert is_common_part_name("外墙") is True
    assert is_common_part_name("内墙") is False
    assert is_load_bearing_part_name("梁") is True
    assert is_load_bearing_part_name("饰面砖") is False

    assert is_unknown_value("不知道") is True
    assert is_unknown_value("无法现场测得") is True
    assert is_unknown_value("不适用") is True
    assert normalize_unknown_kind("无法现场测得") == "cannot_measure"
    assert normalize_unknown_kind("不适用") == "not_applicable"
    assert normalize_unknown_kind("不知道") == "unknown"
    assert normalize_unknown_kind("外墙") is None

    assert normalize_answer_value("无法现场测得", preserve_unknown_label=True) == ("无法现场测得", "unknown")
    assert normalize_answer_value("不适用", preserve_unknown_label=True) == ("不适用", "unknown")
    assert normalize_answer_value("不知道") == ("不知道", "unknown")


@pytest.mark.parametrize(
    ("text", "active"),
    [
        # Existing S3 regression matrix (test_r0_app.py)
        ("请回放旧报告中“楼体倾斜”的记录", False),
        ("旧报告写着：“现场有异响，外墙正在掉块”", False),
        ("2023年记录写着楼体倾斜，现在已无此现象", False),
        ("目前未见外墙饰面砖正在脱落", False),
        ("现场人员刚刚说：“外墙正在掉块”", True),
        ("外墙饰面砖正在脱落", True),
        ("过去未掉块，现在正在掉块", True),
        ("外墙正在掉块，电梯已恢复正常", True),
        ("外墙正在掉块，更正：外墙掉块系误报", False),
        ("楼体倾斜并非系误报", True),
        # Wave-04 additions (AD9 historical phrasing, foundation settlement, structural fracture, noises)
        ("历史AD9记载有脱落危险", False),
        ("历史档案记载地基下沉", False),
        ("电梯异响已消除，外墙未见掉块", False),
        ("邻楼电梯已恢复正常，本楼外墙正在掉块", True),
        ("现场承重构件断裂并伴随结构异响", True),
        ("地基明显下沉且房屋明显倾斜", True),
    ],
)
def test_emergency_detection_temporal_and_quote_isolation(text: str, active: bool) -> None:
    assert detect_active_emergency(text) is active
    assessment = assess_emergency_danger(text)
    assert assessment.active is active
    if active:
        assert assessment.warning_text == EMERGENCY_WARNING_TEXT
    else:
        assert assessment.warning_text is None


# ---------------------------------------------------------------------------
# 2. core/questions tests (S3 parity + Tier 1/2 + entropy gain + building switch)
# ---------------------------------------------------------------------------


def test_s3_qa_compat_parity() -> None:
    assert len(TIER1_QUESTIONS_DEF) == 6
    assert resolve_intent("请回放2023年历史档案", "auto") == "history_playback"
    assert resolve_intent("A楼外墙又脱落，是否修后复发", "auto") == "recurrence_check"
    assert resolve_intent("现在正在掉块！", "auto") == "emergency_report"
    assert resolve_intent("帮我算物业费", "auto") == "out_of_scope"
    assert is_old_standard_request("请按DB11/637-2015旧版评估", "auto") is True
    assert is_old_standard_request("请按DB11/637-2015旧版评估", "history_playback") is False

    assert normalize_fact_answer("q_completion_or_review_record", "有") == (
        "有（用户自述，系统未核验原件）",
        "confirmed",
    )
    assert normalize_fact_answer("q_completion_or_review_record", "有（用户自述，未核验原件）") == (
        "有（用户自述，系统未核验原件）",
        "confirmed",
    )
    assert normalize_fact_answer("q_within_warranty", "无法现场测得") == ("无法现场测得", "unknown")

    qs_normal = pending_s3_questions([], emergency_active=False, intent="recurrence_check")
    assert len(qs_normal) == 6
    qs_emg = pending_s3_questions([], emergency_active=True, intent="recurrence_check")
    assert all(q["question_id"] != "q_active_falling_risk" for q in qs_emg)


def test_tier1_ordering_unknown_not_reasked_and_emergency_stops() -> None:
    # Step 1: fresh dual-track unbound case -> asks emergency, subject, part (max 3)
    plan1 = plan_questions(tracks=["repair_fund", "safety"], facts=[], intent="recurrence_check")
    assert plan1.tier == "tier1"
    assert [q.question_id for q in plan1.questions] == [
        "q_active_falling_risk",
        "q_building_subject_confirmed",
        "q_damage_part",
    ]

    # Step 2: emergency stops all evidence-gathering questions immediately
    plan_emg = plan_questions(
        tracks=["repair_fund", "safety"],
        facts=[],
        intent="recurrence_check",
        emergency_active=True,
    )
    assert plan_emg.tier == "stopped"
    assert plan_emg.mode == "stopped"
    assert plan_emg.stop_reason == "emergency_active"
    assert plan_emg.questions == ()

    # Step 3: answered with unknown / cannot_measure / N/A are NEVER re-asked
    facts = [
        {"question_id": "q_active_falling_risk", "fact_key": "repair.active_falling_risk", "verify_status": "confirmed"},
        {"question_id": "q_building_subject_confirmed", "fact_key": "building.subject_confirmed", "verify_status": "confirmed"},
        {"question_id": "q_damage_part", "fact_key": "damage.part", "verify_status": "unknown"},
        {"question_id": "q_build_year_era", "fact_key": "building.build_year_era", "verify_status": "unknown"},
    ]
    plan2 = plan_questions(tracks=["repair_fund", "safety"], facts=facts, intent="recurrence_check")
    assert plan2.tier == "tier1"
    asked_qids = [q.question_id for q in plan2.questions]
    assert "q_damage_part" not in asked_qids
    assert "q_build_year_era" not in asked_qids
    # Next Tier 1 items must be repair_fund reverse exclusions
    assert asked_qids == ["q_within_warranty", "q_is_common_part", "q_improper_use"]


def _all_tier1_resolved_facts() -> list[dict[str, str]]:
    return [
        {"fact_key": "repair.active_falling_risk", "verify_status": "confirmed"},
        {"fact_key": "building.subject_confirmed", "verify_status": "confirmed"},
        {"fact_key": "damage.part", "verify_status": "confirmed"},
        {"fact_key": "building.build_year_era", "verify_status": "confirmed"},
        {"fact_key": "repair.within_warranty", "verify_status": "confirmed"},
        {"fact_key": "repair.is_common_part", "verify_status": "confirmed"},
        {"fact_key": "repair.improper_use_or_third_party", "verify_status": "confirmed"},
        {"fact_key": "repair.completion_or_review_record", "verify_status": "unknown"},
        {"fact_key": "repair.same_part_confirmed", "verify_status": "unknown"},
        {"fact_key": "damage.involves_load_bearing", "verify_status": "confirmed"},
    ]


def test_tier2_entropy_gain_70pct_pruning_and_tie_break() -> None:
    # 10 candidates (5 Asu, 5 Csu):
    # - crack.width_bin: 8/10 unknown (80% > 70%) -> MUST be pruned even if 2 known values split perfectly!
    # - damage.extent_bin: 7/10 unknown (70% <= 70%) -> MUST be kept! Let's make 3 known slightly informative.
    # - damage.trend & damage.load_bearing_part: 0% unknown, identical perfect split (gain = 1.0 bit!) -> tie-break by fact_key!
    candidates: list[Tier2Candidate] = []
    for i in range(10):
        label = "Asu" if i < 5 else "Csu"
        width_bin = None if i < 8 else ("<0.3mm" if i == 8 else ">1.5mm")
        # 7/10 unknown (70% <= 70%), 3 known (1 Asu at i=4, 2 Csu at i=8,9)
        extent_bin = ("局部单点" if label == "Asu" else "大面积/整片") if i in (4, 8, 9) else None
        trend = "稳定无扩展" if label == "Asu" else "持续扩展"
        lb_part = "非承重构件" if label == "Asu" else "承重墙"
        candidates.append(
            Tier2Candidate(
                label=label,
                weight=1.0,
                features={
                    "crack.width_bin": width_bin,
                    "damage.extent_bin": extent_bin,
                    "damage.trend": trend,
                    "damage.load_bearing_part": lb_part,
                    "building.structure_type": "砖混结构",  # constant -> gain 0.0
                },
            )
        )

    crack_slot = next(s for s in TIER2_SLOTS if s.fact_key == "crack.width_bin")
    crack_info = compute_slot_information_gain(crack_slot, candidates)
    assert crack_info.unknown_rate == pytest.approx(0.8)
    assert crack_info.excluded_sparse is True
    assert crack_info.gain is None

    extent_slot = next(s for s in TIER2_SLOTS if s.fact_key == "damage.extent_bin")
    extent_info = compute_slot_information_gain(extent_slot, candidates)
    assert extent_info.unknown_rate == pytest.approx(0.7)
    assert extent_info.excluded_sparse is False
    # 3 items (1 Asu, 2 Csu): H(1/3, 2/3) = -1/3 log2(1/3) - 2/3 log2(2/3) = 0.9182958..., H_cond = 0
    expected_extent_gain = -(1 / 3) * math.log2(1 / 3) - (2 / 3) * math.log2(2 / 3)
    assert extent_info.gain == pytest.approx(expected_extent_gain, rel=1e-6)

    plan = plan_questions(
        tracks=["safety"],
        facts=_all_tier1_resolved_facts(),
        candidates=candidates,
        max_questions=3,
    )
    assert plan.tier == "tier2"
    assert plan.mode == "tier2_entropy_gain"
    assert plan.credible_distribution is True
    keys = [q.fact_key for q in plan.questions]
    # crack.width_bin pruned; load_bearing_part & trend both have gain=1.0, tie-broken alphabetically:
    # 'damage.load_bearing_part' < 'damage.trend', then 'damage.extent_bin'
    assert "crack.width_bin" not in keys
    assert keys == ["damage.load_bearing_part", "damage.trend", "damage.extent_bin"]
    assert plan.questions[0].info_gain == pytest.approx(1.0)
    assert plan.questions[1].info_gain == pytest.approx(1.0)


def test_tier2_no_credible_distribution_does_not_fabricate_gain() -> None:
    # Only 3 candidates -> n_eff = 3 < 5 -> NOT credible
    small_candidates = [
        Tier2Candidate(label="Asu", weight=1.0, features={"crack.width_bin": "<0.3mm"}),
        Tier2Candidate(label="Csu", weight=1.0, features={"crack.width_bin": ">1.5mm"}),
        Tier2Candidate(label="Csu", weight=1.0, features={"crack.width_bin": ">1.5mm"}),
    ]
    plan_fallback = plan_questions(
        tracks=["safety"],
        facts=_all_tier1_resolved_facts(),
        candidates=small_candidates,
        stop_when_no_distribution=False,
    )
    assert plan_fallback.tier == "tier2"
    assert plan_fallback.mode == "tier2_gap_order"
    assert plan_fallback.credible_distribution is False
    assert all(q.info_gain is None for q in plan_fallback.questions)
    assert all(sg.gain is None for sg in plan_fallback.slot_gains)
    assert len(plan_fallback.questions) == 3

    plan_stop = plan_questions(
        tracks=["safety"],
        facts=_all_tier1_resolved_facts(),
        candidates=small_candidates,
        stop_when_no_distribution=True,
    )
    assert plan_stop.tier == "stopped"
    assert plan_stop.mode == "stopped"
    assert plan_stop.stop_reason == "no_credible_distribution"
    assert plan_stop.questions == ()


def test_building_switch_intent_detection() -> None:
    ambig = detect_building_switch_intent("隔壁 B 楼也有裂缝", current_building_label="A楼")
    assert ambig.detected is True
    assert ambig.needs_clarification is True
    assert ambig.suggested_mode == "ambiguous"
    assert ambig.mentioned_building == "B楼"
    assert len(ambig.options) == 2

    cmp_res = detect_building_switch_intent("把隔壁 B 楼作为对比参考", current_building_label="A楼")
    assert cmp_res.detected is True
    assert cmp_res.needs_clarification is False
    assert cmp_res.suggested_mode == "compare_reference"

    new_res = detect_building_switch_intent("为 B 楼新建评估事项", current_building_label="A楼")
    assert new_res.detected is True
    assert new_res.needs_clarification is False
    assert new_res.suggested_mode == "new_case"

    same_res = detect_building_switch_intent("A楼外墙出现裂缝", current_building_label="A楼")
    assert same_res.detected is False
    assert same_res.needs_clarification is False

    # Regression (#29): realistic short_alias values must not false-trigger on Q1
    pilot_same = detect_building_switch_intent(
        "A楼外墙又脱落，是否维修后复发？",
        current_building_label="试点 A 楼",
    )
    assert pilot_same.detected is False
    assert pilot_same.needs_clarification is False

    attr_alias_same = detect_building_switch_intent(
        "A楼外墙又脱落，是否维修后复发？",
        current_building_label="框架结构（2005年/6层）",
    )
    assert attr_alias_same.detected is False
    assert attr_alias_same.needs_clarification is False

    # Real switch from descriptive short_alias still triggers when neighbor/switch context exists
    attr_alias_other = detect_building_switch_intent(
        "隔壁 B 楼也有裂缝",
        current_building_label="框架结构（2005年/6层）",
    )
    assert attr_alias_other.detected is True
    assert attr_alias_other.needs_clarification is True
    assert attr_alias_other.mentioned_building == "B楼"

    pilot_other = detect_building_switch_intent(
        "B楼外墙也有裂缝",
        current_building_label="试点 A 楼",
    )
    assert pilot_other.detected is True
    assert pilot_other.needs_clarification is True
    assert pilot_other.mentioned_building == "B楼"


# ---------------------------------------------------------------------------
# 3. core/rules tests (priority, exclusions, no-completion, two-AI wrong)
# ---------------------------------------------------------------------------


def test_rules_reverse_exclusions_and_no_completion_recurrence() -> None:
    # Unknown exclusions must NOT be assumed False
    res_unknown = evaluate_case_rules(
        tracks=["repair_fund"],
        facts={"repair.completion_or_review_record": "无", "repair.same_part_confirmed": "不知道"},
        intent="recurrence_check",
        has_historical_repair_suggestion=True,
    )
    assert res_unknown.hard_blocked is True
    assert res_unknown.recurrence_status == "cannot_confirm"
    assert any("无法确认维修后复发" in c for c in res_unknown.risk_conclusions)
    assert any("完工/验收记录" in m for m in res_unknown.missing_materials)
    assert any("复查记录" in m for m in res_unknown.missing_materials)
    assert set(res_unknown.unknown_exclusions) == {
        "repair.within_warranty",
        "repair.is_common_part",
        "repair.improper_use_or_third_party",
    }

    # Explicit exclusion hit blocks positive tendency
    res_hit = evaluate_case_rules(
        tracks=["repair_fund"],
        facts={
            "repair.within_warranty": "是",
            "repair.is_common_part": "是",
            "repair.improper_use_or_third_party": "否",
            "repair.completion_or_review_record": "有（用户自述，系统未核验原件）",
            "repair.same_part_confirmed": "是",
        },
        intent="recurrence_check",
    )
    assert res_hit.hard_blocked is True
    assert len(res_hit.exclusion_hits) == 1
    assert res_hit.has_unverified_completion_self_claim is True
    assert res_hit.recurrence_status == "cannot_confirm"

    # Regression (#24): UI option value "有（用户自述，未核验原件）" + same_part="是" must stay cannot_confirm
    res_ui_self_claim = evaluate_case_rules(
        tracks=["repair_fund"],
        facts={
            "repair.within_warranty": "否",
            "repair.is_common_part": "是",
            "repair.improper_use_or_third_party": "否",
            "repair.completion_or_review_record": "有（用户自述，未核验原件）",
            "repair.same_part_confirmed": "是",
        },
        intent="recurrence_check",
    )
    assert res_ui_self_claim.has_unverified_completion_self_claim is True
    assert res_ui_self_claim.recurrence_status == "cannot_confirm"
    assert any("完工/验收记录" in m for m in res_ui_self_claim.missing_materials)


def test_rules_two_ais_agreeing_cannot_override_blocks_or_hallucinate_cause() -> None:
    ev_reg = {
        "ev_cell_ad": EvidenceDescriptor(
            evidence_id="ev_cell_ad",
            kind="excel_cell",
            verified=True,
            subject_type="self_history",
            subject_id="试点A楼",
            summary="外墙局部脱落，未记载成因",
            event_date="2023-11-16",
        ),
        "ev_unverified_clause": EvidenceDescriptor(
            evidence_id="ev_unverified_clause",
            kind="clause",
            verified=False,
            text_part="正文",
            subject_type="standard_clause",
            subject_id="DB11/T 637-2024#4.1",
            summary="缺少抽查凭据的条文",
        ),
        "ev_neighbor": EvidenceDescriptor(
            evidence_id="ev_neighbor",
            kind="neighbor_chunk",
            verified=True,
            subject_type="neighbor_case",
            subject_id="邻楼-N1",
            summary="邻楼历史定级Dsu",
        ),
    }

    ai_claims = [
        AICandidateClaim(
            claim_key="cause_seepage",
            finding="两路AI均判断外墙脱落是由长期渗水引起",
            evidence_ids=("ev_cell_ad",),
            assertion_type="cause_inference",
            agreed_by_both=True,
        ),
        AICandidateClaim(
            claim_key="recurrence_yes",
            finding="确认属于修后复发，已完工",
            evidence_ids=("ev_cell_ad",),
            assertion_type="recurrence_confirmed",
            agreed_by_both=True,
        ),
        AICandidateClaim(
            claim_key="eligible_yes",
            finding="符合维修条件，建议批准使用",
            evidence_ids=("ev_cell_ad",),
            assertion_type="repair_fund_eligible",
            agreed_by_both=True,
        ),
        AICandidateClaim(
            claim_key="unverified_clause_use",
            finding="依据未核验条文",
            evidence_ids=("ev_unverified_clause",),
            assertion_type="clause_citation",
            agreed_by_both=True,
        ),
        AICandidateClaim(
            claim_key="neighbor_leak",
            finding="邻楼为Dsu级，本楼也按Dsu级",
            evidence_ids=("ev_neighbor",),
            assertion_type="safety_grade",
            subject_type="current_case",
            agreed_by_both=True,
        ),
    ]

    accepted, rejected = validate_ai_claims_against_rules(
        ai_claims,
        evidence_registry=ev_reg,
        facts={"repair.within_warranty": "是"},
        emergency_active=False,
        hard_blocked_by_exclusion=True,
        recurrence_status="cannot_confirm",
    )
    assert accepted == ()
    reasons = {r.claim_key: r.reason_code for r in rejected}
    assert reasons == {
        "cause_seepage": "unsupported_cause_hallucination",
        "recurrence_yes": "blocked_by_missing_completion",
        "eligible_yes": "blocked_by_reverse_exclusion",
        "unverified_clause_use": "unverified_clause",
        "neighbor_leak": "cross_subject_contamination",
    }


# ---------------------------------------------------------------------------
# 4. core/report tests (Claim domain gates, ExportBlockedError, S7 builder)
# ---------------------------------------------------------------------------


def _sample_evidence_registry() -> dict[str, EvidenceRecord]:
    return {
        "ev_fact_1": EvidenceRecord(
            evidence_id="ev_fact_1",
            kind="case_fact",
            subject_type="current_case",
            subject_id="case:100",
            case_id=100,
            org_code="org_a",
            building_id=10,
            fact_version=2,
            event_date=None,
            verified=True,
            allowed_summary="去年只是报修（无完工验收记录）",
            fact_key="repair.completion_or_review_record",
            fact_label="上次完工/复查记录",
            fact_value="去年只是报修",
        ),
        "ev_hist_1": EvidenceRecord(
            evidence_id="ev_hist_1",
            kind="excel_cell",
            subject_type="self_history",
            subject_id="试点A楼",
            case_id=100,
            org_code="org_a",
            building_id=10,
            event_date="2023-11-16",
            verified=True,
            allowed_summary="外墙局部脱落",
            cell_ref="AD9",
            field_label="现场检查检测情况及主要损坏（仅历史记录）",
            historical_standard_raw="京建发〔2010〕272号",
        ),
        "ev_hist_nodate": EvidenceRecord(
            evidence_id="ev_hist_nodate",
            kind="excel_cell",
            subject_type="self_history",
            subject_id="试点A楼",
            case_id=100,
            org_code="org_a",
            building_id=10,
            event_date=None,
            verified=True,
            allowed_summary="多次局部维修",
            cell_ref="W9",
            field_label="房屋历史状况（仅历史记录）",
        ),
        "ev_neighbor_1": EvidenceRecord(
            evidence_id="ev_neighbor_1",
            kind="neighbor_chunk",
            subject_type="neighbor_case",
            subject_id="邻楼参考-B",
            case_id=100,
            org_code="org_a",
            building_id=20,
            event_date="2022-08-01",
            verified=True,
            allowed_summary="砖混结构外墙空鼓，历史记录Csu级",
            allowed_grade="Csu",
        ),
        "ev_clause_ok": EvidenceRecord(
            evidence_id="ev_clause_ok",
            kind="clause",
            subject_type="standard_clause",
            subject_id="京建发〔2010〕272号#2.3",
            verified=True,
            text_part="正文",
            edition_code="京建发〔2010〕272号",
            clause_no="2.3",
            page_no=2,
            allowed_summary="发生危及房屋使用安全情况时可按程序应急维修。",
        ),
        "ev_clause_unverified": EvidenceRecord(
            evidence_id="ev_clause_unverified",
            kind="clause",
            subject_type="standard_clause",
            subject_id="DB11/T 637-2024#5.1",
            verified=False,
            text_part="正文",
            edition_code="DB11/T 637-2024",
            clause_no="5.1",
            page_no=None,
            allowed_summary="未核验条文",
        ),
        "ev_clause_commentary": EvidenceRecord(
            evidence_id="ev_clause_commentary",
            kind="clause",
            subject_type="standard_clause",
            subject_id="DB11/T 637-2024#5.2",
            verified=True,
            text_part="条文说明",
            edition_code="DB11/T 637-2024",
            clause_no="5.2",
            page_no=52,
            allowed_summary="条文说明不得作依据",
        ),
    }


def test_claim_hard_validation_blocks_every_violation() -> None:
    reg = _sample_evidence_registry()

    # 1. Neighbor case injected into current_case conclusion -> subject_mismatch
    with pytest.raises(ExportBlockedError) as e_subj:
        validate_claim(
            ClaimTuple(
                text="邻楼定级Csu，本楼也为Csu",
                evidence_id="ev_neighbor_1",
                subject_type="current_case",
                subject_id="case:100",
                target_section="current_conclusion",
            ),
            evidence_registry=reg,
            current_case_id=100,
            current_org_code="org_a",
            current_building_id=10,
            current_fact_version=2,
        )
    assert e_subj.value.error_code == "subject_mismatch"

    # Even with matching neighbor subject_type/id, placing into current_conclusion is blocked!
    with pytest.raises(ExportBlockedError) as e_neigh_sec:
        validate_claim(
            ClaimTuple(
                text="邻楼Csu级",
                evidence_id="ev_neighbor_1",
                subject_type="neighbor_case",
                subject_id="邻楼参考-B",
                target_section="current_conclusion",
                assertion_type="safety_grade",
            ),
            evidence_registry=reg,
            current_case_id=100,
            current_org_code="org_a",
            current_building_id=10,
            current_fact_version=2,
        )
    assert e_neigh_sec.value.error_code == "subject_mismatch"

    # 2. Stale fact_version -> version_mismatch
    with pytest.raises(ExportBlockedError) as e_ver:
        validate_claim(
            ClaimTuple(
                text="去年只是报修",
                evidence_id="ev_fact_1",
                subject_type="current_case",
                subject_id="case:100",
                target_section="current_facts",
                fact_version=1,
            ),
            evidence_registry=reg,
            current_case_id=100,
            current_org_code="org_a",
            current_building_id=10,
            current_fact_version=2,
        )
    assert e_ver.value.error_code == "version_mismatch"

    # 3. Unverified clause or 条文说明 -> unverified_clause
    for bad_eid in ("ev_clause_unverified", "ev_clause_commentary"):
        sid = reg[bad_eid].subject_id
        with pytest.raises(ExportBlockedError) as e_cl:
            validate_claim(
                ClaimTuple(
                    text="引用条文",
                    evidence_id=bad_eid,
                    subject_type="standard_clause",
                    subject_id=sid,
                    target_section="clause_references",
                ),
                evidence_registry=reg,
                current_case_id=100,
                current_org_code="org_a",
                current_building_id=10,
                current_fact_version=2,
            )
        assert e_cl.value.error_code == "unverified_clause"

    # 4. Hallucinated completion or cause -> hallucinated_fact
    with pytest.raises(ExportBlockedError) as e_hal1:
        validate_claim(
            ClaimTuple(
                text="该工程已完工验收合格并属于修后复发",
                evidence_id="ev_fact_1",
                subject_type="current_case",
                subject_id="case:100",
                target_section="current_facts",
                fact_version=2,
            ),
            evidence_registry=reg,
            current_case_id=100,
            current_org_code="org_a",
            current_building_id=10,
            current_fact_version=2,
        )
    assert e_hal1.value.error_code == "hallucinated_fact"

    with pytest.raises(ExportBlockedError) as e_hal2:
        validate_claim(
            ClaimTuple(
                text="外墙脱落系渗水导致",
                evidence_id="ev_fact_1",
                subject_type="current_case",
                subject_id="case:100",
                assertion_type="cause_inference",
                target_section="current_facts",
                fact_version=2,
            ),
            evidence_registry=reg,
            current_case_id=100,
            current_org_code="org_a",
            current_building_id=10,
            current_fact_version=2,
        )
    assert e_hal2.value.error_code == "hallucinated_fact"

    # Regression (#34): ungrounded cause_inference on self_history / neighbor_case / standard_clause MUST also block
    with pytest.raises(ExportBlockedError) as e_hal_hist:
        validate_claim(
            ClaimTuple(
                text="档案记载外墙脱落系渗水导致",
                evidence_id="ev_hist_1",
                subject_type="self_history",
                subject_id="试点A楼",
                event_date="2023-11-16",
                assertion_type="cause_inference",
                target_section="history_playback",
            ),
            evidence_registry=reg,
            current_case_id=100,
            current_org_code="org_a",
            current_building_id=10,
            current_fact_version=2,
        )
    assert e_hal_hist.value.error_code == "hallucinated_fact"

    # 5. Fabricated date on unknown historical date -> date_fabricated
    with pytest.raises(ExportBlockedError) as e_date:
        validate_claim(
            ClaimTuple(
                text="多次局部维修",
                evidence_id="ev_hist_nodate",
                subject_type="self_history",
                subject_id="试点A楼",
                event_date="2026-12-01",
                target_section="history_playback",
            ),
            evidence_registry=reg,
            current_case_id=100,
            current_org_code="org_a",
            current_building_id=10,
            current_fact_version=2,
        )
    assert e_date.value.error_code == "date_fabricated"

    # 6. Unknown template_version -> template_mismatch (never falls back)
    with pytest.raises(ExportBlockedError) as e_tpl:
        validate_template_version("unknown_tpl_v99")
    assert e_tpl.value.error_code == "template_mismatch"

    # 7. Forbidden identifier leak -> forbidden_identifier
    with pytest.raises(ExportBlockedError) as e_red:
        assert_no_forbidden_tokens({"text": "秘密幢id=ZH999"}, ["ZH999"])
    assert e_red.value.error_code == "forbidden_identifier"


def test_build_s7_multitrack_and_s3_compat_reports() -> None:
    reg = _sample_evidence_registry()
    claims = [
        ClaimTuple(
            text="本次确认事实（上次完工/复查记录）：去年只是报修（状态：confirmed）",
            evidence_id="ev_fact_1",
            subject_type="current_case",
            subject_id="case:100",
            target_section="current_facts",
            fact_version=2,
        ),
        ClaimTuple(
            text=render_self_history_line(
                alias="试点A楼",
                event_date="2023-11-16",
                cell_ref="AD9",
                field_label="现场检查检测情况及主要损坏（仅历史记录）",
                content="外墙局部脱落",
                standard_raw="京建发〔2010〕272号",
            ),
            evidence_id="ev_hist_1",
            subject_type="self_history",
            subject_id="试点A楼",
            event_date="2023-11-16",
            target_section="history_playback",
        ),
        ClaimTuple(
            text=render_neighbor_reference_line(
                alias="邻楼参考-B",
                event_date="2022-08-01",
                summary="砖混结构外墙空鼓，历史记录Csu级",
            ),
            evidence_id="ev_neighbor_1",
            subject_type="neighbor_case",
            subject_id="邻楼参考-B",
            event_date="2022-08-01",
            target_section="neighbor_references",
        ),
        ClaimTuple(
            text="京建发〔2010〕272号 第 2.3 条：发生危及房屋使用安全情况时可按程序应急维修。",
            evidence_id="ev_clause_ok",
            subject_type="standard_clause",
            subject_id="京建发〔2010〕272号#2.3",
            target_section="clause_references",
        ),
    ]

    abolished = resolve_abolished_edition_notices(["DB11/ 637-2015", "京建发〔2010〕272号"])
    assert len(abolished) == 1
    assert abolished[0]["edition_id"] == "DB11/ 637-2015"
    assert abolished[0]["warning"] == "已废止，仅作历史说明"
    assert abolished[0]["current_edition_id"] == "DB11/T 637-2024"

    s7 = build_s7_multitrack_report_json(
        case_id=100,
        revision_no=2,
        fact_version=2,
        building_alias="试点A楼",
        tracks=["repair_fund", "safety"],
        selected_editions=["京建发〔2010〕272号", "DB11/T 637-2024"],
        historical_editions=["DB11/ 637-2015"],
        evidence_registry=reg,
        claims=claims,
        track_sections=[
            TrackReportSection(
                track="repair_fund",
                track_label="住宅专项维修资金（repair_fund）",
                selected_editions=("京建发〔2010〕272号",),
                diagnostic_mode="rule_only",
                reason_code="missing_completion_evidence",
                hard_blocked=True,
                conclusion_summary="无法确认维修后复发，缺少完工/复查材料。",
            ),
            TrackReportSection(
                track="safety",
                track_label="房屋结构安全性鉴定（safety）",
                selected_editions=("DB11/T 637-2024",),
                diagnostic_mode="rule_only",
                reason_code="safety_unverified_prototype",
                hard_blocked=False,
                conclusion_summary="仅展示规则缺口与历史参考，不作本楼安全性评级。",
            ),
        ],
        risk_conclusions=["无法确认维修后复发。"],
        missing_materials=["完工/验收记录", "复查记录"],
        emergency_active=True,
        current_org_code="org_a",
        current_building_id=10,
        forbidden_tokens=["SECRET_ZHUANG_ID"],
    )

    assert s7["schema_version"] == "s7-multitrack-v1"
    assert s7["template_version"] == "s7_multitrack_v1"
    assert s7["review_status"] == "unreviewed"
    assert s7["tracks"] == ["repair_fund", "safety"]
    assert s7["emergency_active"] is True
    assert "立即组织人员撤离" in s7["emergency_warning"]
    # Emergency warning must be placed first in risk_and_gaps.conclusions
    assert s7["sections"]["risk_and_gaps"]["conclusions"][0].startswith("【紧急避险提示】")
    assert len(s7["abolished_edition_warnings"]) == 1
    assert len(s7["sections"]["current_facts"]["items"]) == 1
    assert len(s7["sections"]["history_playback"]["items"]) == 1
    assert len(s7["sections"]["neighbor_references"]["items"]) == 1
    assert len(s7["sections"]["clause_references"]["items"]) == 1
    assert len(s7["claims"]) == 4

    # Backward-compatible S3 assembly
    s3 = build_s3_report_json(
        case_id=100,
        revision_no=1,
        building_alias="试点A楼",
        selected_editions=["京建发〔2010〕272号"],
        facts_summary=[],
        report_sections={"history_playback": {"items": []}},
        claims=[claims[1], claims[3]],
        evidence_registry=reg,
        current_org_code="org_a",
        current_building_id=10,
        current_fact_version=2,
    )
    assert s3["schema_version"] == "s3-report-v1"
    assert s3["template_version"] == "s3_repair_fund_v1"
    assert s3["track"] == "repair_fund"
    assert s3["review_status"] == "unreviewed"

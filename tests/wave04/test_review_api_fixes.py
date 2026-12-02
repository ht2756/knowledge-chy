"""Review regressions against disposable PostgreSQL or pure service seams."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.repo.case_repo import insert_case_event
from app.repo.evidence_repo import ensure_case_fact_evidence_token
from app.services import inference_service
from tests.wave04.conftest import (
    create_case_turn_with_facts,
    login_test_client,
    seed_s7_environment,
)


@pytest.mark.parametrize("token", ["ev_from_other_case", "ev_missing"])
def test_confirmation_rejects_client_token_without_bumping(isolated_pg, reset_runtime_caches, token):
    eng, url = isolated_pg
    reset_runtime_caches(DATABASE_URL=url, WAVE04_PROTOTYPE_ENABLED="true", LLM_OUTBOUND_ENABLED="false")
    with eng.begin() as conn:
        seed = seed_s7_environment(conn)
        case = create_case_turn_with_facts(conn, publish_id=seed["publish_id"],
            building_id=seed["building_a_id"], tracks=["repair_fund"])
    with login_test_client(seed["user_a"], seed["pass_a"]) as client:
        response = client.post(f"/api/v1/cases/{case['case_id']}/facts/confirm", json={
            "question_id": "q_completion_or_review_record", "value": "无",
            "expected_fact_version": 1, "evidence_id": token,
        })
        assert response.status_code == 422
        detail = client.get(f"/api/v1/cases/{case['case_id']}").json()
        assert detail["fact_version"] == 1
        assert not any(f["evidence_id"] == token for f in detail["facts"])
        definitions = {q["question_id"]: q for q in detail["fact_question_definitions"]}
        assert "屋面" in [o["value"] for o in definitions["q_damage_part"]["options"]]


def test_same_case_event_allocation_waits_for_prior_commit(isolated_pg):
    eng, _ = isolated_pg
    with eng.begin() as conn:
        seed = seed_s7_environment(conn)
        case = create_case_turn_with_facts(conn, publish_id=seed["publish_id"],
            building_id=seed["building_a_id"], tracks=["repair_fund"])
    args = dict(case_id=case["case_id"], from_status="asking", to_status="asking", actor="test")
    first = eng.connect()
    tx = first.begin()
    started, allocated = Event(), Event()

    def second_event():
        with eng.begin() as conn:
            started.set()
            eid = insert_case_event(conn, **args)
            allocated.set()
            return eid

    try:
        eid1 = insert_case_event(first, **args)
        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(second_event)
            try:
                assert started.wait(3)
                assert not allocated.wait(0.15), "later transaction allocated an event before the first committed"
            finally:
                tx.commit()
            eid2 = task.result(timeout=5)
        assert eid2 > eid1
        with eng.connect() as conn:
            assert conn.execute(text("SELECT event_id FROM case_event WHERE case_id=:c AND event_id>=:e ORDER BY event_id"),
                {"c": case["case_id"], "e": eid1}).scalars().all() == [eid1, eid2]
    finally:
        if tx.is_active:
            tx.rollback()
        first.close()


@pytest.mark.parametrize("threshold", [0.60, 0.90, None])
def test_published_offline_backtest_cannot_enable_unbound_online_voting(monkeypatch, threshold):
    writes = []
    monkeypatch.setattr(inference_service, "get_published_backtest_for_track", lambda *a, **k: {
        "backtest_run_id": 9, "params": {"calibration": {"threshold": threshold}, "evaluation_threshold": threshold},
    })
    monkeypatch.setattr(inference_service, "_collect_sanitized_neighbor_stats", lambda *a, **k: ({"Csu": .7, "Bsu": .3}, 10, []))
    monkeypatch.setattr(inference_service, "upsert_case_inference_diagnostic", lambda *a, **k: writes.append(k))
    monkeypatch.setattr(inference_service, "read_case_inference", lambda *a, **k: {"tracks": []})
    class NoDB:
        def execute(self, *args, **kwargs):
            raise AssertionError("formal inference must not be written")
    inference_service.compute_case_inference(NoDB(), case_row={
        "case_id": 1, "fact_version": 2, "publish_id": 3, "building_id": 4, "tracks": ["safety"],
    }, org_code="test", facts=[], rule_evaluation=SimpleNamespace(track_verdicts={}, rule_version="test"))
    assert len(writes) == 1
    assert writes[0]["reason_code"] == "online_retrieval_not_bound"
    assert writes[0]["mode"] == "rejected_unverified"
    assert writes[0]["payload"]["n_eff"] == 0
    assert writes[0]["payload"]["sample_count"] == 10


@pytest.mark.parametrize("assertion_type", ["general", "current_fact", "safety_grade"])
def test_http_unrelated_claim_never_creates_revision_or_job(isolated_pg, reset_runtime_caches, assertion_type):
    eng, url = isolated_pg
    reset_runtime_caches(DATABASE_URL=url, WAVE04_PROTOTYPE_ENABLED="true", LLM_OUTBOUND_ENABLED="false")
    with eng.begin() as conn:
        seed = seed_s7_environment(conn)
        case = create_case_turn_with_facts(conn, publish_id=seed["publish_id"],
            building_id=seed["building_a_id"], tracks=["repair_fund", "safety"],
            facts_spec=[("q_damage_part", "damage.part", "外墙", "confirmed")])
        token = ensure_case_fact_evidence_token(conn, org_code="01029", case_id=case["case_id"],
            building_id=seed["building_a_id"], fact_id=case["fact_ids"]["damage.part"], fact_key="damage.part", fact_version=1)
    with login_test_client(seed["user_a"], seed["pass_a"]) as client:
        response = client.post(f"/api/v1/cases/{case['case_id']}/report-revisions", json={
            "turn_id": case["turn_id"], "expected_fact_version": 1, "idempotency_key": uuid4().hex,
            "claims": [{"text": "本楼安全等级为Dsu，裂缝宽度99毫米，工程已完工。", "evidence_id": token,
                        "subject_type": "current_case", "subject_id": f"case:{case['case_id']}",
                        "assertion_type": assertion_type, "target_section": "current_facts", "fact_version": 1}],
        })
        assert response.status_code == 422
        assert response.json()["detail"]["error_code"] == "hallucinated_fact"
    with eng.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM report_revision WHERE case_id=:c"), {"c": case["case_id"]}) == 0
        assert conn.scalar(text("SELECT count(*) FROM report_render_job j JOIN report_revision r USING(revision_id) WHERE r.case_id=:c"), {"c": case["case_id"]}) == 0


@pytest.mark.parametrize(("message", "expected_fact", "expected_version"), [
    ("2026年12月2日现场外墙正在掉块", "是", 2),
    ("隔壁 B 楼正在掉块，不要新建评估事项", "否", 1),
])
def test_http_current_danger_and_neighbor_subject_boundary(isolated_pg, reset_runtime_caches, message, expected_fact, expected_version):
    eng, url = isolated_pg
    reset_runtime_caches(DATABASE_URL=url, WAVE04_PROTOTYPE_ENABLED="true", LLM_OUTBOUND_ENABLED="false")
    with eng.begin() as conn:
        seed = seed_s7_environment(conn)
        case = create_case_turn_with_facts(conn, publish_id=seed["publish_id"],
            building_id=seed["building_a_id"], tracks=["repair_fund", "safety"])
    with login_test_client(seed["user_a"], seed["pass_a"]) as client:
        response = client.post(f"/api/v1/conversations/{case['conv_id']}/messages", json={
            "client_msg_id": uuid4().hex, "text": message, "expected_fact_version": 1})
        assert response.status_code == 200
        body = response.json()
        assert body["fact_version"] == expected_version
        if expected_fact == "是":
            assert body["emergency_active"] is True
            assert not body["questions"]
        else:
            assert body["status"] == "needs_clarification"
    with eng.connect() as conn:
        value = conn.scalar(text("SELECT fact_value->>'value' FROM case_fact WHERE case_id=:c AND fact_key='repair.active_falling_risk' AND verify_status<>'superseded'"), {"c": case["case_id"]})
        assert value == expected_fact

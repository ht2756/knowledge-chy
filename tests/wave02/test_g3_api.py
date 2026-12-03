"""Independent Gate G3 API, Worker, Redaction, and Degradation integration tests (G3-01 .. G3-05)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

import openpyxl
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter
from sqlalchemy import text

import app.config as app_config
from app.config import get_settings
from app.db import get_engine
from app.main import app
from app.repo.evidence_repo import ensure_clause_evidence_token, extract_272_cited_clauses
from app.services.report_renderer import ReportRenderError
from app.workers import report_worker
from pipeline.ingest.governor import govern_batch
from pipeline.ingest.loader import load_excel
from pipeline.ingest.reconciler import reconcile_batch
from tests.wave01.release_fixture import release_options

REPO_ROOT = Path(__file__).resolve().parents[2]
S0_FIXTURE_PATH = REPO_ROOT / "tests" / "wave01" / "golden" / "s0_fixture.json"
WORKER_CONTAINER = os.environ.get("HOUSE_WORKER_CONTAINER", "house-safety-report-worker")
EXPECTED_272_SHA256 = "02349cefbf094389cf5d754d000402c3df730c5c572d40170445d54edd6051dc"


def _login_client(username: str, password: str) -> TestClient:
    client = TestClient(app)
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return client


def _get_s0_building_id(client: TestClient) -> int:
    resp = client.get("/api/v1/buildings", params={"q": "A"})
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    s0_items = [b for b in items if b.get("is_s0_pilot")]
    assert len(s0_items) == 1, f"Expected 1 S0 pilot building, got {items}"
    return int(s0_items[0]["building_id"])


def _wait_for_revision_ready(
    client: TestClient,
    revision_id: int,
    *,
    timeout_s: float = 45.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_payload: dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = client.get(f"/api/v1/report-revisions/{revision_id}")
        assert resp.status_code == 200, resp.text
        last_payload = resp.json()
        if last_payload.get("job_status") == "ready":
            return last_payload
        if last_payload.get("job_status") == "failed":
            raise AssertionError(f"Render job failed unexpectedly: {last_payload}")
        time.sleep(0.5)
    raise AssertionError(
        f"Timed out waiting for revision {revision_id} ready: {last_payload}"
    )


def _create_case_and_conv(
    client: TestClient,
    building_id: int,
    *,
    case_mode: str = "new_case",
    desc: str = "G3 自动化测试",
) -> tuple[int, int, int]:
    resp = client.post(
        "/api/v1/cases",
        json={
            "building_id": building_id,
            "tracks": ["repair_fund"],
            "case_mode": case_mode,
            "initial_description": desc,
            "edition_overrides": [],
        },
    )
    assert resp.status_code == 201, resp.text
    case_data = resp.json()
    case_id = int(case_data["case_id"])
    fact_version = int(case_data["fact_version"])
    conv_resp = client.post(f"/api/v1/cases/{case_id}/conversations")
    assert conv_resp.status_code == 201, conv_resp.text
    conv_id = int(conv_resp.json()["conversation_id"])
    return case_id, conv_id, fact_version


def _collect_forbidden_tokens_for_01029(s0_building_id: int) -> list[str]:
    """Read real raw PII/IDs for org 01029 S0 building from DB to assert zero leakage."""
    eng = get_engine()
    tokens: set[str] = {"01029", "01047"}
    with eng.connect() as conn:
        b = conn.execute(
            text(
                "SELECT zhuang_id, unique_code, org_code FROM buildings WHERE building_id = :bid"
            ),
            {"bid": s0_building_id},
        ).mappings().first()
        assert b is not None
        for k in ("zhuang_id", "unique_code", "org_code"):
            if b[k]:
                tokens.add(str(b[k]).strip())

        rows = conn.execute(
            text(
                """
                SELECT i.raw_id, i.org_code, r.payload
                FROM inspections i
                JOIN raw_rows r ON r.raw_id = i.raw_id
                WHERE i.building_id = :bid
                """
            ),
            {"bid": s0_building_id},
        ).mappings().all()
        for rr in rows:
            if rr["raw_id"]:
                tokens.add(str(rr["raw_id"]).strip())
            for cell in rr["payload"] or []:
                col = str(cell.get("col_letter", "")).upper()
                hdr = str(cell.get("header", ""))
                if col in {"A", "B", "AM", "AT", "BG"} or any(
                    kw in hdr for kw in ("地址", "坐落", "姓名", "电话", "建委", "唯一标记", "幢id")
                ):
                    val = cell.get("value")
                    if val is not None and len(str(val).strip()) >= 3:
                        tokens.add(str(val).strip())
    return sorted((t for t in tokens if t), key=len, reverse=True)


def _assert_no_forbidden(payload: Any, forbidden: list[str], context: str) -> None:
    text_blob = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    for tok in forbidden:
        assert tok not in text_blob, f"Forbidden token '{tok}' leaked in {context}"


def _extract_pdf_text(pdf_bytes: bytes) -> tuple[list[str], str]:
    import io

    reader = PdfReader(io.BytesIO(pdf_bytes))
    pages = [(p.extract_text() or "").strip() for p in reader.pages]
    return pages, "\n".join(pages)


def test_g3_01_history_playback_and_272_page_citations() -> None:
    """G3-01: 01029 S0-A history playback, real K9/AD9/W9/AO9/H9/AH9/AF9/C9 & 272 p1/2/4 PDF."""
    fixture = json.loads(S0_FIXTURE_PATH.read_text(encoding="utf-8"))
    client = _login_client("org01029", "Pilot01029!")

    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    me_json = me.json()
    assert me_json["username"] == "org01029"
    assert "org_code" not in me_json
    assert "01029" not in str(me_json.get("org_scope_label", ""))

    s0_bid = _get_s0_building_id(client)
    tl_resp = client.get(f"/api/v1/buildings/{s0_bid}/timeline", params={"track": "repair_fund"})
    assert tl_resp.status_code == 200, tl_resp.text
    tl = tl_resp.json()
    assert len(tl["known_date_events"]) == 1
    ev0 = tl["known_date_events"][0]
    assert ev0["detection_date"] == "2023-11-16"

    cells_by_coord = {c["cell"]: c for c in ev0["cell_citations"]}
    for required_cell in ("K9", "AD9", "W9", "AO9", "H9", "AH9", "AF9", "C9"):
        assert required_cell in cells_by_coord, f"Missing cell {required_cell} in timeline"
        ev_detail = client.get(f"/api/v1/evidence/{cells_by_coord[required_cell]['evidence_id']}")
        assert ev_detail.status_code == 200, ev_detail.text
        ed = ev_detail.json()
        assert ed["kind"] == "excel_cell"
        assert ed["cell"] == required_cell
        expected_val = fixture["verified_cells"][required_cell]["value"]
        assert expected_val.strip() in str(ed["value"]).strip()

    # Ensure forbidden columns A/B/AM/AT/BG are NEVER in timeline cell_citations
    for forbidden_col in ("A9", "B9", "AM9", "AT9", "BG9"):
        assert forbidden_col not in cells_by_coord

    case_id, conv_id, fv = _create_case_and_conv(
        client, s0_bid, case_mode="history_playback", desc="G3-01 S0-A 历史回放"
    )
    msg_resp = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "history_playback",
            "text": "请回放 A 楼 2023 年的历史检测与维修资金审核记录",
            "expected_fact_version": fv,
        },
    )
    assert msg_resp.status_code == 200, msg_resp.text
    turn = msg_resp.json()

    # AD9 has "有脱落危险" — must NOT false-trigger emergency_active
    assert turn["emergency_active"] is False
    assert turn["warning"] is None
    for must in ("2023-11-16", "多次局部维修", "符合维修条件", "仅历史记录", "4.5.1", "4.5.3"):
        assert must in turn["answer"], f"Missing '{must}' in S0-A answer"

    # Verify 272 clauses 1.2, 2.1, 2.2, 2.3, 4.5.1, 4.5.3 -> pages 1, 2, 4 & PDF stream
    clause_evs = {
        e["clause_no"]: e for e in turn["evidence"] if e.get("kind") == "clause"
    }
    expected_pages = {
        "1.2": 1,
        "2.1": 1,
        "2.2": 1,
        "2.3": 2,
        "4.5.1": 4,
        "4.5.3": 4,
    }
    for cno, exp_page in expected_pages.items():
        assert cno in clause_evs, f"Missing 272 clause {cno} in turn evidence"
        ce = clause_evs[cno]
        assert ce["page_from"] == exp_page
        assert ce["pdf_available"] is True

        detail_resp = client.get(f"/api/v1/evidence/{ce['evidence_id']}")
        assert detail_resp.status_code == 200, detail_resp.text
        detail = detail_resp.json()
        assert detail["transcription_verified"] is True
        assert detail["page_from"] == exp_page
        assert detail["doc_sha256"] == EXPECTED_272_SHA256
        if cno in ("4.5.1", "4.5.3"):
            assert detail["citation_label"] == "当年引用"
            assert "本案已适用" not in detail["citation_label"]

    # Stream 272 PDF from one of the clause tokens
    pdf_stream = client.get(f"/api/v1/evidence/{clause_evs['4.5.1']['evidence_id']}/pdf")
    assert pdf_stream.status_code == 200
    assert pdf_stream.headers["content-type"].startswith("application/pdf")
    assert pdf_stream.content.startswith(b"%PDF-")
    assert hashlib.sha256(pdf_stream.content).hexdigest() == EXPECTED_272_SHA256
    pages_272, _ = _extract_pdf_text(pdf_stream.content)
    assert len(pages_272) == 6
    assert "4.5.1" in pages_272[3] and "4.5.3" in pages_272[3]

    # Freeze S0-A report and wait for Docker report-worker to render Chinese PDF
    freeze_resp = client.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": turn["turn_id"],
            "expected_fact_version": turn["fact_version"],
            "idempotency_key": f"g3-01-{uuid4()}",
        },
    )
    assert freeze_resp.status_code == 202, freeze_resp.text
    rev_id = int(freeze_resp.json()["revision_id"])
    ready_rev = _wait_for_revision_ready(client, rev_id)
    assert ready_rev["review_status"] == "unreviewed"

    dl_resp = client.get(f"/api/v1/report-revisions/{rev_id}/download", params={"format": "pdf"})
    assert dl_resp.status_code == 200, dl_resp.text
    assert dl_resp.content.startswith(b"%PDF-")
    assert hashlib.sha256(dl_resp.content).hexdigest() == ready_rev["pdf_sha256"]

    _, pdf_text = _extract_pdf_text(dl_resp.content)
    for required_text in (
        "辅助分析，未经专业鉴定，需现场复核",
        "unreviewed",
        "一、历史事实回放",
        "二、风险与缺证判断",
        "三、依据条文定位",
        "四、建议与免责边界",
        "K9",
        "AD9",
        "W9",
        "AO9",
        "H9",
        "AH9",
        "AF9",
        "C9",
        "2023-11-16",
        "多次局部维修",
        "符合维修条件",
        "4.5.1",
        "4.5.3",
    ):
        assert required_text in pdf_text, f"Missing '{required_text}' in S0-A PDF text"


def test_g3_02_missing_evidence_unknown_answers_and_emergency_isolation() -> None:
    """G3-02: S0-B '不知道' exports without claiming eligibility/recurrence; AD9 no false alert; '现在正在掉块' triggers top warning."""
    client = _login_client("org01029", "Pilot01029!")
    s0_bid = _get_s0_building_id(client)
    case_id, conv_id, fv = _create_case_and_conv(
        client, s0_bid, case_mode="recurrence_check", desc="G3-02 S0-B 缺证与应急隔离"
    )

    # 1. S0-B recurrence inquiry — AD9 ("有脱落危险") must NOT trigger current emergency
    t1 = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "recurrence_check",
            "text": "A 楼外墙现在又脱落，是修后复发吗？现在是否符合维修条件？",
            "expected_fact_version": fv,
        },
    )
    assert t1.status_code == 200, t1.text
    turn1 = t1.json()
    assert turn1["emergency_active"] is False
    assert turn1["warning"] is None
    assert "无法判断是否修后复发" in turn1["answer"] or "无法确认" in turn1["answer"]
    assert "不能证明维修已完成" in turn1["answer"] or "无法确认上次维修是否已完工" in turn1["answer"]

    # 2. Negated danger statement must NOT trigger emergency
    t_neg = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "auto",
            "text": "补充说明：目前外墙没有正在掉块，也未发现楼体倾斜。",
            "expected_fact_version": turn1["fact_version"],
        },
    )
    assert t_neg.status_code == 200, t_neg.text
    assert t_neg.json()["emergency_active"] is False

    # 3. Answer Tier 1 questions with "不知道"
    cur_fv = t_neg.json()["fact_version"]
    last_turn = t_neg.json()
    for qid in ("q_completion_or_review_record", "q_same_part_confirmed", "q_within_warranty"):
        cf = client.post(
            f"/api/v1/cases/{case_id}/facts/confirm",
            json={
                "question_id": qid,
                "value": "不知道",
                "expected_fact_version": cur_fv,
                "conversation_id": conv_id,
            },
        )
        assert cf.status_code == 200, cf.text
        last_turn = cf.json()
        cur_fv = last_turn["fact_version"]

    # Freeze S0-B unknown-evidence report & check PDF boundaries
    fr_b = client.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": last_turn["turn_id"],
            "expected_fact_version": cur_fv,
            "idempotency_key": f"g3-02-b-{uuid4()}",
        },
    )
    assert fr_b.status_code == 202, fr_b.text
    rev_b = _wait_for_revision_ready(client, int(fr_b.json()["revision_id"]))
    pdf_b = client.get(
        f"/api/v1/report-revisions/{rev_b['revision_id']}/download", params={"format": "pdf"}
    )
    assert pdf_b.status_code == 200
    _, txt_b = _extract_pdf_text(pdf_b.content)
    assert "不得" in txt_b or "不能" in txt_b or "无法" in txt_b
    assert "本次已符合维修条件" not in txt_b
    assert "确认属于修后复发" not in txt_b
    assert "紧急避险警示" not in txt_b  # No false emergency in S0-B PDF

    # 4. Old standard request & out-of-scope check
    t_old = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "auto",
            "text": "请按 DB11/ 637-2015 旧版标准评估",
            "expected_fact_version": cur_fv,
        },
    )
    assert t_old.status_code == 200
    assert "S3 在线评估仅采用当前最新现行标准" in t_old.json()["answer"]

    t_oos = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "auto",
            "text": "请帮我计算明年的物业费折扣",
            "expected_fact_version": cur_fv,
        },
    )
    assert t_oos.status_code == 200
    assert "不支持此项研判" in t_oos.json()["answer"]
    assert len(t_oos.json()["allowed_intents"]) >= 3

    # 5. Active emergency input ("现在正在掉块") triggers immediate top warning without asking user to measure/photo
    t_emg = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "auto",
            "text": "现在正在掉块，外墙饰面砖持续往下掉！",
            "expected_fact_version": cur_fv,
        },
    )
    assert t_emg.status_code == 200, t_emg.text
    emg_turn = t_emg.json()
    assert emg_turn["emergency_active"] is True
    assert emg_turn["fact_version"] == cur_fv + 1
    assert emg_turn["warning"] is not None
    assert "撤离" in emg_turn["warning"]
    assert emg_turn["answer"].startswith("【紧急避险提示】")
    assert all(q["question_id"] != "q_active_falling_risk" for q in emg_turn["questions"])
    assert "请拍照" not in emg_turn["answer"] and "请测量" not in emg_turn["answer"]

    fr_e = client.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": emg_turn["turn_id"],
            "expected_fact_version": emg_turn["fact_version"],
            "idempotency_key": f"g3-02-e-{uuid4()}",
        },
    )
    assert fr_e.status_code == 202
    rev_e = _wait_for_revision_ready(client, int(fr_e.json()["revision_id"]))
    pdf_e = client.get(
        f"/api/v1/report-revisions/{rev_e['revision_id']}/download", params={"format": "pdf"}
    )
    assert pdf_e.status_code == 200
    pages_e, _ = _extract_pdf_text(pdf_e.content)
    assert "紧急避险" in pages_e[0]
    assert "撤离" in pages_e[0]


def test_g3_03_recovery_idempotency_optimistic_lock_and_frozen_revisions() -> None:
    """G3-03: GET /cases/{id} recovery, client_msg_id idempotency/409, stale fact_version 409, frozen rev SHA invariance."""
    client = _login_client("org01029", "Pilot01029!")
    s0_bid = _get_s0_building_id(client)
    case_id, conv_id, fv = _create_case_and_conv(
        client, s0_bid, case_mode="recurrence_check", desc="G3-03 恢复幂等乐观锁测试"
    )

    msg_key = f"idem-{uuid4()}"
    payload_same = {
        "client_msg_id": msg_key,
        "intent": "recurrence_check",
        "text": "外墙又脱落，去年修过还是报修？",
        "expected_fact_version": fv,
    }
    r1 = client.post(f"/api/v1/conversations/{conv_id}/messages", json=payload_same)
    assert r1.status_code == 200, r1.text
    t1 = r1.json()

    # Exact duplicate client_msg_id + same payload -> same turn_id & message_id
    r1_dup = client.post(f"/api/v1/conversations/{conv_id}/messages", json=payload_same)
    assert r1_dup.status_code == 200, r1_dup.text
    assert r1_dup.json()["turn_id"] == t1["turn_id"]
    assert r1_dup.json()["message_id"] == t1["message_id"]

    # Duplicate client_msg_id + DIFFERENT payload -> 409
    r1_conflict = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={**payload_same, "text": "不同的消息内容"},
    )
    assert r1_conflict.status_code == 409

    # Answer q_completion_or_review_record = "有" -> bumps fact_version to fv + 1
    c1 = client.post(
        f"/api/v1/cases/{case_id}/facts/confirm",
        json={
            "question_id": "q_completion_or_review_record",
            "value": "有",
            "expected_fact_version": fv,
            "conversation_id": conv_id,
        },
    )
    assert c1.status_code == 200, c1.text
    t_c1 = c1.json()
    assert t_c1["fact_version"] == fv + 1

    # Stale expected_fact_version on facts/confirm -> 409
    stale_cf = client.post(
        f"/api/v1/cases/{case_id}/facts/confirm",
        json={
            "question_id": "q_same_part_confirmed",
            "value": "是",
            "expected_fact_version": fv,  # stale!
            "conversation_id": conv_id,
        },
    )
    assert stale_cf.status_code == 409

    # Freeze Revision #1 (with idempotency check)
    idem_rev1 = f"rev1-{uuid4()}"
    fr1 = client.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": t_c1["turn_id"],
            "expected_fact_version": t_c1["fact_version"],
            "idempotency_key": idem_rev1,
        },
    )
    assert fr1.status_code == 202
    rev1_id = int(fr1.json()["revision_id"])

    # Same idempotency_key + same payload -> same revision_id
    fr1_dup = client.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": t_c1["turn_id"],
            "expected_fact_version": t_c1["fact_version"],
            "idempotency_key": idem_rev1,
        },
    )
    assert fr1_dup.status_code == 202
    assert fr1_dup.json()["revision_id"] == rev1_id

    # Same idempotency_key + different payload -> 409
    fr1_diff = client.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": t1["turn_id"],
            "expected_fact_version": t_c1["fact_version"],
            "idempotency_key": idem_rev1,
        },
    )
    assert fr1_diff.status_code == 409

    rev1_ready = _wait_for_revision_ready(client, rev1_id)
    rev1_pdf_bytes_before = client.get(
        f"/api/v1/report-revisions/{rev1_id}/download", params={"format": "pdf"}
    ).content
    rev1_sha_before = hashlib.sha256(rev1_pdf_bytes_before).hexdigest()
    assert rev1_sha_before == rev1_ready["pdf_sha256"]

    # Correct fact from "有" -> "无" (simulating "去年只是报修")
    c2 = client.post(
        f"/api/v1/cases/{case_id}/facts/confirm",
        json={
            "question_id": "q_completion_or_review_record",
            "value": "无",
            "expected_fact_version": t_c1["fact_version"],
            "conversation_id": conv_id,
        },
    )
    assert c2.status_code == 200, c2.text
    t_c2 = c2.json()
    assert t_c2["fact_version"] == t_c1["fact_version"] + 1

    # Verify superseded_by link in DB
    eng = get_engine()
    with eng.connect() as conn:
        sup_rows = conn.execute(
            text(
                """
                SELECT verify_status, superseded_by
                FROM case_fact
                WHERE case_id = :cid AND question_id = 'q_completion_or_review_record'
                ORDER BY fact_id ASC
                """
            ),
            {"cid": case_id},
        ).mappings().all()
        assert len(sup_rows) >= 2
        assert sup_rows[-2]["verify_status"] == "superseded"
        assert sup_rows[-2]["superseded_by"] is not None
        assert sup_rows[-1]["verify_status"] == "confirmed"

    # Freeze Revision #2
    fr2 = client.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": t_c2["turn_id"],
            "expected_fact_version": t_c2["fact_version"],
            "idempotency_key": f"rev2-{uuid4()}",
        },
    )
    assert fr2.status_code == 202
    rev2_id = int(fr2.json()["revision_id"])
    assert rev2_id != rev1_id
    rev2_ready = _wait_for_revision_ready(client, rev2_id)
    assert rev2_ready["pdf_sha256"] != rev1_sha_before

    # Verify old Revision #1 PDF bytes & SHA-256 are strictly unchanged!
    rev1_pdf_bytes_after = client.get(
        f"/api/v1/report-revisions/{rev1_id}/download", params={"format": "pdf"}
    ).content
    assert rev1_pdf_bytes_after == rev1_pdf_bytes_before
    assert hashlib.sha256(rev1_pdf_bytes_after).hexdigest() == rev1_sha_before

    # Verify GET /cases/{case_id} recovers full state
    recovered = client.get(f"/api/v1/cases/{case_id}")
    assert recovered.status_code == 200, recovered.text
    rec_json = recovered.json()
    assert rec_json["fact_version"] == t_c2["fact_version"]
    assert rec_json["conversation_id"] == conv_id
    assert rec_json["latest_turn"]["turn_id"] == t_c2["turn_id"]
    assert len(rec_json["report_revisions"]) == 2
    assert len(rec_json["messages"]) >= 4


def test_g3_04_cross_org_isolation_redaction_and_unverified_evidence() -> None:
    """G3-04: 401 unauth, 404 cross-org 01047->01029, zero leaked PII/IDs in JSON & PDF, unverified evidence 4.3.2."""
    # 1. Unauthenticated returns 401
    anon = TestClient(app)
    for path in ("/api/v1/auth/me", "/api/v1/buildings", "/api/v1/buildings/8/timeline"):
        assert anon.get(path).status_code == 401

    # Create 01029 state
    c029 = _login_client("org01029", "Pilot01029!")
    s0_bid = _get_s0_building_id(c029)
    forbidden = _collect_forbidden_tokens_for_01029(s0_bid)

    tl_029 = c029.get(f"/api/v1/buildings/{s0_bid}/timeline", params={"track": "repair_fund"}).json()
    _assert_no_forbidden(tl_029, forbidden, "timeline JSON")
    cell_ev_id = tl_029["known_date_events"][0]["cell_citations"][0]["evidence_id"]

    case_id, conv_id, fv = _create_case_and_conv(c029, s0_bid, case_mode="history_playback")
    turn_resp = c029.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "history_playback",
            "text": "查询 2023 年历史记录",
            "expected_fact_version": fv,
        },
    ).json()
    _assert_no_forbidden(turn_resp, forbidden, "history_playback turn JSON")
    clause_ev_id = next(e["evidence_id"] for e in turn_resp["evidence"] if e["kind"] == "clause")

    rev_create = c029.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": turn_resp["turn_id"],
            "expected_fact_version": turn_resp["fact_version"],
            "idempotency_key": f"g3-04-{uuid4()}",
        },
    ).json()
    rev_id = int(rev_create["revision_id"])
    rev_detail = _wait_for_revision_ready(c029, rev_id)
    _assert_no_forbidden(rev_detail, forbidden, "report revision JSON")

    pdf_bytes = c029.get(f"/api/v1/report-revisions/{rev_id}/download", params={"format": "pdf"}).content
    _, pdf_text = _extract_pdf_text(pdf_bytes)
    _assert_no_forbidden(pdf_text, forbidden, "exported PDF text")

    # 2. Cross-org isolation: 01047 accessing ANY 01029 resource must return 404
    c047 = _login_client("org01047", "Pilot01047!")
    b047 = c047.get("/api/v1/buildings").json()["items"]
    assert all(int(b["building_id"]) != s0_bid for b in b047)

    assert c047.get(f"/api/v1/buildings/{s0_bid}/timeline").status_code == 404
    assert c047.post("/api/v1/cases", json={"building_id": s0_bid, "tracks": ["repair_fund"]}).status_code == 404
    assert c047.get(f"/api/v1/cases/{case_id}").status_code == 404
    assert c047.post(f"/api/v1/cases/{case_id}/conversations").status_code == 404
    assert (
        c047.post(
            f"/api/v1/conversations/{conv_id}/messages",
            json={"client_msg_id": str(uuid4()), "intent": "auto", "text": "越权测试"},
        ).status_code
        == 404
    )
    assert (
        c047.post(
            f"/api/v1/cases/{case_id}/facts/confirm",
            json={"question_id": "q_within_warranty", "value": "否", "expected_fact_version": 1},
        ).status_code
        == 404
    )
    assert c047.get(f"/api/v1/evidence/{cell_ev_id}").status_code == 404
    assert c047.get(f"/api/v1/evidence/{clause_ev_id}").status_code == 404
    assert c047.get(f"/api/v1/evidence/{clause_ev_id}/pdf").status_code == 404
    assert c047.get(f"/api/v1/report-revisions/{rev_id}").status_code == 404
    assert c047.post(f"/api/v1/report-revisions/{rev_id}/retry").status_code == 404
    assert c047.get(f"/api/v1/report-revisions/{rev_id}/download", params={"format": "pdf"}).status_code == 404

    # 3. Unverified clause 4.3.2 (transcription_verified=false) must NOT expose fake page numbers or PDF
    eng = get_engine()
    unverified_ev_id: str | None = None
    try:
        with eng.begin() as conn:
            unverified_ev_id = ensure_clause_evidence_token(
                conn,
                org_code="01029",
                building_id=s0_bid,
                case_id=case_id,
                edition_id="京建发〔2010〕272号",
                clause_no="4.3.2",
                citation_label="未核验条文测试",
            )
        unv_detail = c029.get(f"/api/v1/evidence/{unverified_ev_id}")
        assert unv_detail.status_code == 200
        ud = unv_detail.json()
        assert ud["available"] is False
        assert ud["pdf_available"] is False
        assert ud["page_from"] is None
        assert ud["page_to"] is None
        assert ud["pdf_url"] is None
        assert c029.get(f"/api/v1/evidence/{unverified_ev_id}/pdf").status_code == 404
    finally:
        if unverified_ev_id:
            with eng.begin() as conn:
                conn.execute(
                    text("DELETE FROM evidence_token WHERE evidence_id = :eid"),
                    {"eid": unverified_ev_id},
                )


def test_g3_05_worker_failure_retry_and_zero_llm_tei_degradation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G3-05: Worker stop/failure -> 409 -> retry reuses revision_id without altering report_json -> ready; works with LLM/TEI unset/down."""
    # Force LLM/TEI unreachable/unset during the entire run
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:19999/v1")
    monkeypatch.setenv("TEI_BASE_URL", "http://127.0.0.1:19998")

    client = _login_client("org01029", "Pilot01029!")
    s0_bid = _get_s0_building_id(client)
    case_id, conv_id, fv = _create_case_and_conv(
        client, s0_bid, case_mode="history_playback", desc="G3-05 失败重试与无模型降级"
    )
    turn = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "history_playback",
            "text": "查询 2023 年历史记录",
            "expected_fact_version": fv,
        },
    ).json()

    # Stop Docker report-worker to test pending 409 & deterministic worker failure -> retry
    subprocess.run(["docker", "stop", WORKER_CONTAINER], check=True)
    try:
        fr = client.post(
            f"/api/v1/cases/{case_id}/report-revisions",
            json={
                "turn_id": turn["turn_id"],
                "expected_fact_version": turn["fact_version"],
                "idempotency_key": f"g3-05-{uuid4()}",
            },
        )
        assert fr.status_code == 202, fr.text
        rev_id = int(fr.json()["revision_id"])
        frozen_json_before = fr.json()["report_json"]

        # While pending, download MUST return 409
        dl_pending = client.get(
            f"/api/v1/report-revisions/{rev_id}/download", params={"format": "pdf"}
        )
        assert dl_pending.status_code == 409

        # Force deterministic worker render error via report_worker.process_next_job
        def _boom(*args: Any, **kwargs: Any) -> Any:
            raise ReportRenderError("Simulated LibreOffice failure for G3-05")

        monkeypatch.setattr(report_worker, "render_report_pdf", _boom)
        eng = get_engine()
        worked = report_worker.process_next_job(eng, get_settings().report_output_dir)
        assert worked is True
        monkeypatch.undo()

        # Verify failed state & 409 on download
        failed_detail = client.get(f"/api/v1/report-revisions/{rev_id}").json()
        assert failed_detail["job_status"] == "failed"
        assert "Simulated LibreOffice failure" in (failed_detail["error_message"] or "")
        assert (
            client.get(
                f"/api/v1/report-revisions/{rev_id}/download", params={"format": "pdf"}
            ).status_code
            == 409
        )

        # Retry: reuses SAME revision_id & preserves report_json identically
        retry_resp = client.post(f"/api/v1/report-revisions/{rev_id}/retry")
        assert retry_resp.status_code == 202, retry_resp.text
        retry_data = retry_resp.json()
        assert retry_data["revision_id"] == rev_id
        assert retry_data["status"] == "pending"
        assert retry_data["report_json"] == frozen_json_before
    finally:
        subprocess.run(["docker", "start", WORKER_CONTAINER], check=True)

    # Wait for real Docker worker to render retried job to ready
    ready_rev = _wait_for_revision_ready(client, rev_id, timeout_s=60.0)
    assert ready_rev["revision_id"] == rev_id
    assert ready_rev["attempt_count"] >= 2
    assert ready_rev["report_json"] == frozen_json_before

    dl_ready = client.get(
        f"/api/v1/report-revisions/{rev_id}/download", params={"format": "pdf"}
    )
    assert dl_ready.status_code == 200
    assert dl_ready.content.startswith(b"%PDF-")
    pages, _ = _extract_pdf_text(dl_ready.content)
    assert len(pages) >= 2
    # Check first and last page headers & Chinese content
    assert "辅助分析" in pages[0]
    assert "辅助分析" in pages[-1]
    assert "历史事实回放" in pages[0]
    assert "建议与免责边界" in pages[-1]


def test_p1_01_emergency_temporal_and_quote_isolation() -> None:
    """P1-01: Distinguish historical quotes, negations/repairs, current affirmations, and temporal contrasts."""
    client = _login_client("org01029", "Pilot01029!")
    s0_bid = _get_s0_building_id(client)
    eng = get_engine()

    # Case 1: Quote-only & repaired-contrast phrases must NOT trigger emergency or write case_fact
    case1, conv1, fv1 = _create_case_and_conv(
        client, s0_bid, case_mode="recurrence_check", desc="P1-01 引语与修好否定测试"
    )
    t_quote = client.post(
        f"/api/v1/conversations/{conv1}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "auto",
            "text": "请回放旧报告中‘楼体倾斜’的记录",
            "expected_fact_version": fv1,
        },
    )
    assert t_quote.status_code == 200, t_quote.text
    tq = t_quote.json()
    assert tq["emergency_active"] is False
    assert tq["fact_version"] == fv1

    t_repaired = client.post(
        f"/api/v1/conversations/{conv1}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "auto",
            "text": "旧报告说‘外墙饰面砖正在脱落’，但现在已经修好没有再脱落",
            "expected_fact_version": tq["fact_version"],
        },
    )
    assert t_repaired.status_code == 200, t_repaired.text
    tr = t_repaired.json()
    assert tr["emergency_active"] is False
    assert tr["fact_version"] == fv1

    with eng.connect() as conn:
        cnt = conn.execute(
            text("SELECT COUNT(*) FROM case_fact WHERE case_id = :cid AND question_id = 'q_active_falling_risk'"),
            {"cid": case1},
        ).scalar_one()
        assert cnt == 0

    fr1 = client.post(
        f"/api/v1/cases/{case1}/report-revisions",
        json={
            "turn_id": tr["turn_id"],
            "expected_fact_version": tr["fact_version"],
            "idempotency_key": f"p1-01-q-{uuid4()}",
        },
    )
    assert fr1.status_code == 202
    rev1 = _wait_for_revision_ready(client, int(fr1.json()["revision_id"]))
    pdf1 = client.get(
        f"/api/v1/report-revisions/{rev1['revision_id']}/download", params={"format": "pdf"}
    ).content
    pages1, _ = _extract_pdf_text(pdf1)
    assert "紧急避险" not in pages1[0]

    # Case 2: Current affirmation ("外墙饰面砖正在脱落") -> emergency_active=True & top PDF warning
    case2, conv2, fv2 = _create_case_and_conv(
        client, s0_bid, case_mode="new_case", desc="P1-01 当前肯定测试"
    )
    t_curr = client.post(
        f"/api/v1/conversations/{conv2}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "auto",
            "text": "外墙饰面砖正在脱落",
            "expected_fact_version": fv2,
        },
    )
    assert t_curr.status_code == 200, t_curr.text
    tc = t_curr.json()
    assert tc["emergency_active"] is True
    assert tc["fact_version"] == fv2 + 1

    fr2 = client.post(
        f"/api/v1/cases/{case2}/report-revisions",
        json={
            "turn_id": tc["turn_id"],
            "expected_fact_version": tc["fact_version"],
            "idempotency_key": f"p1-01-c-{uuid4()}",
        },
    )
    assert fr2.status_code == 202
    rev2 = _wait_for_revision_ready(client, int(fr2.json()["revision_id"]))
    pdf2 = client.get(
        f"/api/v1/report-revisions/{rev2['revision_id']}/download", params={"format": "pdf"}
    ).content
    pages2, _ = _extract_pdf_text(pdf2)
    assert "紧急避险" in pages2[0]

    # Case 3: Intra-sentence temporal contrast ("旧报告说无掉块，但现在正在掉块") -> emergency_active=True
    case3, conv3, fv3 = _create_case_and_conv(
        client, s0_bid, case_mode="recurrence_check", desc="P1-01 转折现在掉块测试"
    )
    t_contrast = client.post(
        f"/api/v1/conversations/{conv3}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "auto",
            "text": "旧报告说无掉块，但现在正在掉块",
            "expected_fact_version": fv3,
        },
    )
    assert t_contrast.status_code == 200, t_contrast.text
    tct = t_contrast.json()
    assert tct["emergency_active"] is True
    assert tct["fact_version"] == fv3 + 1


def test_p1_02_versioned_fact_bump_and_stale_snapshot_freeze_blocked() -> None:
    """P1-02: Dual-snapshot test — reporting emergency bumps fact_version; freezing stale turn_1 returns 409."""
    client = _login_client("org01029", "Pilot01029!")
    s0_bid = _get_s0_building_id(client)
    case_id, conv_id, fv = _create_case_and_conv(
        client, s0_bid, case_mode="recurrence_check", desc="P1-02 双窗口旧快照冻结阻断"
    )

    # Turn 1: Normal inquiry at fact_version=1, freeze Rev 1 on Turn 1
    t1_resp = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "recurrence_check",
            "text": "外墙去年修过局部，现在又发现脱落，是否复发？",
            "expected_fact_version": fv,
        },
    )
    assert t1_resp.status_code == 200, t1_resp.text
    turn1 = t1_resp.json()
    assert turn1["emergency_active"] is False
    assert turn1["fact_version"] == fv

    fr1 = client.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": turn1["turn_id"],
            "expected_fact_version": fv,
            "idempotency_key": f"p1-02-r1-{uuid4()}",
        },
    )
    assert fr1.status_code == 202
    rev1_id = int(fr1.json()["revision_id"])
    rev1_ready = _wait_for_revision_ready(client, rev1_id)
    rev1_bytes_before = client.get(
        f"/api/v1/report-revisions/{rev1_id}/download", params={"format": "pdf"}
    ).content
    rev1_sha_before = hashlib.sha256(rev1_bytes_before).hexdigest()
    assert rev1_sha_before == rev1_ready["pdf_sha256"]

    # Turn 2: Report active falling -> MUST bump fact_version to fv + 1
    emg_msg_key = str(uuid4())
    t2_payload = {
        "client_msg_id": emg_msg_key,
        "intent": "auto",
        "text": "现在正在掉块，外墙饰面砖往下掉！",
        "expected_fact_version": fv,
    }
    t2_resp = client.post(f"/api/v1/conversations/{conv_id}/messages", json=t2_payload)
    assert t2_resp.status_code == 200, t2_resp.text
    turn2 = t2_resp.json()
    assert turn2["emergency_active"] is True
    assert turn2["fact_version"] == fv + 1

    # Idempotent replay of Turn 2 must NOT bump fact_version again
    t2_replay = client.post(f"/api/v1/conversations/{conv_id}/messages", json=t2_payload)
    assert t2_replay.status_code == 200
    assert t2_replay.json()["turn_id"] == turn2["turn_id"]
    assert t2_replay.json()["fact_version"] == fv + 1

    # Attempt to freeze STALE Turn 1 with a NEW idempotency_key -> 409 (both old and new expected_fact_version)
    stale_new_key_1 = client.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": turn1["turn_id"],
            "expected_fact_version": fv,
            "idempotency_key": f"p1-02-stale-a-{uuid4()}",
        },
    )
    assert stale_new_key_1.status_code == 409

    stale_new_key_2 = client.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": turn1["turn_id"],
            "expected_fact_version": turn2["fact_version"],
            "idempotency_key": f"p1-02-stale-b-{uuid4()}",
        },
    )
    assert stale_new_key_2.status_code == 409

    # Freeze Turn 2 -> emergency warning on Page 1; Rev 1 bytes & SHA-256 unchanged
    fr2 = client.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": turn2["turn_id"],
            "expected_fact_version": turn2["fact_version"],
            "idempotency_key": f"p1-02-r2-{uuid4()}",
        },
    )
    assert fr2.status_code == 202
    rev2_id = int(fr2.json()["revision_id"])
    _wait_for_revision_ready(client, rev2_id)
    rev2_bytes = client.get(
        f"/api/v1/report-revisions/{rev2_id}/download", params={"format": "pdf"}
    ).content
    rev2_pages, _ = _extract_pdf_text(rev2_bytes)
    assert "紧急避险" in rev2_pages[0]

    rev1_bytes_after = client.get(
        f"/api/v1/report-revisions/{rev1_id}/download", params={"format": "pdf"}
    ).content
    assert rev1_bytes_after == rev1_bytes_before
    assert hashlib.sha256(rev1_bytes_after).hexdigest() == rev1_sha_before


def test_p1_03_historical_clause_citations_strictly_from_cells() -> None:
    """P1-03: Never fabricate '当年引用' when H/AH lack exact clause numbers."""
    # Unit boundary check: 14.5.10 must NOT match 4.5.1
    assert extract_272_cited_clauses("京建发〔2010〕272号", "符合第14.5.10条") == []
    assert extract_272_cited_clauses("京建发〔2010〕272号", "符合第4.5.1条") == ["4.5.1"]

    client = _login_client("org01029", "Pilot01029!")
    eng = get_engine()
    ns = f"p103_{uuid4().hex[:8]}"
    created_bids: list[int] = []
    created_case_ids: list[int] = []

    scenarios = [
        ("none", "", "外墙饰面砖局部空鼓，未载明具体条号。", set()),
        ("one", "《北京市住宅专项维修资金使用审核标准》(京建发〔2010〕272号)", "符合第4.5.1条规定。", {"4.5.1"}),
        ("both", "京建发〔2010〕272号", "符合第4.5.1条及第4.5.3条维修规定。", {"4.5.1", "4.5.3"}),
    ]

    try:
        with eng.begin() as conn:
            for tag, h_val, ah_val, _exp in scenarios:
                bid = conn.execute(
                    text(
                        """
                        INSERT INTO buildings (source_namespace, zhuang_id, unique_code, org_code, structure_type, build_year, floors_count)
                        VALUES (:ns, :zid, :uc, '01029', '钢筋混凝土结构', 2005, 18)
                        RETURNING building_id
                        """
                    ),
                    {"ns": ns, "zid": f"{ns}_{tag}", "uc": f"{ns}_{tag}_uc"},
                ).scalar_one()
                bid = int(bid)
                created_bids.append(bid)

                payload = [
                    {"col_letter": "K", "header": "房屋检测日期", "value": "2023-10-01"},
                    {"col_letter": "H", "header": "房屋安全鉴定依据名称", "value": h_val},
                    {"col_letter": "AH", "header": "鉴定结论-验算评级结果", "value": ah_val},
                    {"col_letter": "AF", "header": "鉴定结论-鉴定结论名称", "value": "符合维修条件"},
                    {"col_letter": "AD", "header": "鉴定结论-现场检查检测情况及主要损坏", "value": "外墙饰面砖空鼓"},
                ]
                insp_id = f"{ns}_insp_{tag}"
                conn.execute(
                    text(
                        """
                        INSERT INTO published_timeline_snapshot (
                            publish_id, building_id, track, inspection_id, detection_date,
                            editions_raw, editions, edition_era, grade_code, grade_raw,
                            source_column, mapping_status, defect_tags, suggestion,
                            edition_matches_matrix, mapping_version, batch_id, org_code,
                            org_scope, raw_id, payload, source_file, source_sha256,
                            appraisal_name, appraisal_type, project_type, damage_desc,
                            conclusion_raw, sheet, row_no
                        )
                        VALUES (
                            1, :bid, 'repair_fund', :insp_id, '2023-10-01',
                            ARRAY['京建发〔2010〕272号'], ARRAY['京建发〔2010〕272号'], '272-2010',
                            'eligible', '符合维修条件', 'AF', 'mapped', '{}'::text[], '建议修复',
                            NULL, 'wave01-v1', 1, '01029', 'assigned', :raw_id,
                            CAST(:payload AS JSONB), 'synthetic_p103.xlsx', '0000',
                            '安全评估', '专项维修', '专项维修', '外墙饰面砖空鼓', '符合维修条件',
                            'Sheet1', 999
                        )
                        """
                    ),
                    {
                        "bid": bid,
                        "insp_id": insp_id,
                        "raw_id": f"{ns}_raw_{tag}",
                        "payload": json.dumps(payload, ensure_ascii=False),
                    },
                )

        for idx, (_tag, _h, _ah, expected_cited) in enumerate(scenarios):
            bid = created_bids[idx]
            tl = client.get(f"/api/v1/buildings/{bid}/timeline", params={"track": "repair_fund"})
            assert tl.status_code == 200, tl.text
            tl_cited = {
                c["clause_no"]
                for c in tl.json().get("standard_citations", [])
                if c.get("citation_label") == "当年引用"
            }
            assert tl_cited == expected_cited, f"Timeline cited mismatch for {_tag}: {tl_cited} vs {expected_cited}"

            case_id, conv_id, fv = _create_case_and_conv(client, bid, case_mode="history_playback")
            created_case_ids.append(case_id)
            turn = client.post(
                f"/api/v1/conversations/{conv_id}/messages",
                json={
                    "client_msg_id": str(uuid4()),
                    "intent": "history_playback",
                    "text": "请回放该楼 2023 年历史记录及引用条文",
                    "expected_fact_version": fv,
                },
            ).json()

            clause_evs = [e for e in turn["evidence"] if e.get("kind") == "clause"]
            ev_cited = {e["clause_no"] for e in clause_evs if e.get("citation_label") == "当年引用"}
            assert ev_cited == expected_cited, f"Turn evidence cited mismatch for {_tag}: {ev_cited}"
            for e in clause_evs:
                if e["clause_no"] not in expected_cited:
                    assert e["citation_label"].startswith("核查对照")
                    assert e["citation_label"] != "当年引用"

            fr = client.post(
                f"/api/v1/cases/{case_id}/report-revisions",
                json={
                    "turn_id": turn["turn_id"],
                    "expected_fact_version": turn["fact_version"],
                    "idempotency_key": f"p1-03-{_tag}-{uuid4()}",
                },
            ).json()
            report_items = fr["report_json"]["sections"]["clause_references"]["items"]
            rep_cited = {
                item["clause_no"]
                for item in report_items
                if str(item.get("citation_note", "")).startswith("当年引用")
            }
            assert rep_cited == expected_cited, f"Report JSON cited mismatch for {_tag}: {rep_cited}"
    finally:
        with eng.begin() as conn:
            if created_case_ids:
                conn.execute(
                    text("DELETE FROM assessment_case WHERE case_id = ANY(:cids)"),
                    {"cids": created_case_ids},
                )
            conn.execute(
                text("DELETE FROM published_timeline_snapshot WHERE inspection_id LIKE :pref"),
                {"pref": f"{ns}_%"},
            )
            if created_bids:
                conn.execute(
                    text("DELETE FROM buildings WHERE building_id = ANY(:bids)"),
                    {"bids": created_bids},
                )


def test_p1_04_pinned_publish_snapshot_isolation_and_missing_409() -> None:
    """P1-04: Old case reads pinned P1 snapshot, new case reads P2; missing snapshot returns 409 without fallback."""
    client = _login_client("org01029", "Pilot01029!")
    s0_bid = _get_s0_building_id(client)
    eng = get_engine()

    created_case_ids: list[int] = []
    created_pub_ids: list[int] = []
    created_batch_ids: list[int] = []

    try:
        # Case 1 created while P1 (publish_id=1) is active
        case1_id, conv1_id, fv1 = _create_case_and_conv(
            client, s0_bid, case_mode="history_playback", desc="P1-04 旧发布快照 Case1"
        )
        created_case_ids.append(case1_id)

        # Create P2 > 1 (on a synthetic import_batch) with modified W9 & C9 in published_timeline_snapshot
        with eng.begin() as conn:
            p1_row = conn.execute(
                text(
                    """
                    SELECT *
                    FROM published_timeline_snapshot
                    WHERE publish_id = 1 AND building_id = :bid AND track = 'repair_fund'
                    LIMIT 1
                    """
                ),
                {"bid": s0_bid},
            ).mappings().one()

            p2_batch_id = int(
                conn.execute(
                    text(
                        """
                        INSERT INTO import_batch (
                            source_namespace, source_file, source_sha256, row_count, status, error_count
                        )
                        VALUES (:ns, 'p104_synthetic.xlsx', :sha, 1, 'governed', 0)
                        RETURNING batch_id
                        """
                    ),
                    {"ns": f"p104_{uuid4().hex[:8]}", "sha": uuid4().hex + uuid4().hex},
                ).scalar_one()
            )
            created_batch_ids.append(p2_batch_id)

            p2_payload = []
            for cell in p1_row["payload"]:
                c_copy = dict(cell)
                if str(c_copy.get("col_letter", "")).upper() == "W":
                    c_copy["value"] = "P2_SNAPSHOT_ONLY_REPAIR_HISTORY"
                elif str(c_copy.get("col_letter", "")).upper() == "C":
                    c_copy["value"] = "P2_SNAPSHOT_ONLY_SUGGESTION"
                p2_payload.append(c_copy)

            p2_id = int(
                conn.execute(
                    text(
                        """
                        INSERT INTO governance_publish (batch_id, mapping_version, status, stats)
                        VALUES (:bid_batch, :mv, 'published', '{"test":"p1_04"}'::jsonb)
                        RETURNING publish_id
                        """
                    ),
                    {"bid_batch": p2_batch_id, "mv": f"p104-v2-{uuid4().hex[:6]}"},
                ).scalar_one()
            )
            created_pub_ids.append(p2_id)

            conn.execute(
                text(
                    """
                    INSERT INTO published_timeline_snapshot (
                        publish_id, building_id, track, inspection_id, detection_date,
                        editions_raw, editions, edition_era, grade_code, grade_raw,
                        source_column, mapping_status, defect_tags, suggestion,
                        edition_matches_matrix, mapping_version, batch_id, org_code,
                        org_scope, raw_id, payload, source_file, source_sha256,
                        appraisal_name, appraisal_type, project_type, damage_desc,
                        conclusion_raw, sheet, row_no
                    )
                    VALUES (
                        :p2_id, :building_id, :track, :inspection_id, :detection_date,
                        :editions_raw, :editions, :edition_era, :grade_code, :grade_raw,
                        :source_column, :mapping_status, :defect_tags, :suggestion,
                        :edition_matches_matrix, :mapping_version, :p2_batch_id, :org_code,
                        :org_scope, :raw_id, CAST(:payload AS JSONB), :source_file, :source_sha256,
                        :appraisal_name, :appraisal_type, :project_type, :damage_desc,
                        :conclusion_raw, :sheet, :row_no
                    )
                    """
                ),
                {
                    **dict(p1_row),
                    "p2_id": p2_id,
                    "p2_batch_id": p2_batch_id,
                    "suggestion": "P2_SNAPSHOT_ONLY_SUGGESTION",
                    "payload": json.dumps(p2_payload, ensure_ascii=False),
                },
            )

            # Create P3 with NO snapshot rows for Case 3 missing-snapshot 409 check
            p3_id = int(
                conn.execute(
                    text(
                        """
                        INSERT INTO governance_publish (batch_id, mapping_version, status, stats)
                        VALUES (:bid_batch, :mv, 'superseded', '{"test":"p1_04_missing"}'::jsonb)
                        RETURNING publish_id
                        """
                    ),
                    {"bid_batch": p2_batch_id, "mv": f"p104-missing-{uuid4().hex[:6]}"},
                ).scalar_one()
            )
            created_pub_ids.append(p3_id)

        # Case 2 created while P2 is newest published -> pins P2
        case2_id, conv2_id, fv2 = _create_case_and_conv(
            client, s0_bid, case_mode="history_playback", desc="P1-04 新发布快照 Case2"
        )
        created_case_ids.append(case2_id)

        # Case 1 MUST strictly read P1 ("多次局部维修"), NEVER P2 ("P2_SNAPSHOT_ONLY_REPAIR_HISTORY")
        t1 = client.post(
            f"/api/v1/conversations/{conv1_id}/messages",
            json={
                "client_msg_id": str(uuid4()),
                "intent": "history_playback",
                "text": "查询 2023 年历史记录",
                "expected_fact_version": fv1,
            },
        )
        assert t1.status_code == 200, t1.text
        t1j = t1.json()
        assert "多次局部维修" in t1j["answer"]
        assert "P2_SNAPSHOT_ONLY" not in json.dumps(t1j, ensure_ascii=False)
        ev1_w = next(e["evidence_id"] for e in t1j["evidence"] if e.get("cell") == "W9")
        assert "多次局部维修" in str(client.get(f"/api/v1/evidence/{ev1_w}").json()["value"])

        fr1 = client.post(
            f"/api/v1/cases/{case1_id}/report-revisions",
            json={
                "turn_id": t1j["turn_id"],
                "expected_fact_version": t1j["fact_version"],
                "idempotency_key": f"p1-04-c1-{uuid4()}",
            },
        )
        assert fr1.status_code == 202
        assert "多次局部维修" in json.dumps(fr1.json()["report_json"], ensure_ascii=False)
        assert "P2_SNAPSHOT_ONLY" not in json.dumps(fr1.json()["report_json"], ensure_ascii=False)

        # Case 2 MUST strictly read P2
        t2 = client.post(
            f"/api/v1/conversations/{conv2_id}/messages",
            json={
                "client_msg_id": str(uuid4()),
                "intent": "history_playback",
                "text": "查询 2023 年历史记录",
                "expected_fact_version": fv2,
            },
        )
        assert t2.status_code == 200, t2.text
        t2j = t2.json()
        assert "P2_SNAPSHOT_ONLY_REPAIR_HISTORY" in t2j["answer"]
        ev2_w = next(e["evidence_id"] for e in t2j["evidence"] if e.get("cell") == "W9")
        assert client.get(f"/api/v1/evidence/{ev2_w}").json()["value"] == "P2_SNAPSHOT_ONLY_REPAIR_HISTORY"

        # Case 3 pinned to unrecoverable P3 -> MUST fail explicitly with 409 (no fallback to P1/P2)
        case3_id, conv3_id, fv3 = _create_case_and_conv(
            client, s0_bid, case_mode="history_playback", desc="P1-04 缺失快照阻断 Case3"
        )
        created_case_ids.append(case3_id)
        with eng.begin() as conn:
            conn.execute(
                text("UPDATE assessment_case SET publish_id = :p3_id WHERE case_id = :cid"),
                {"p3_id": p3_id, "cid": case3_id},
            )
        assert client.get(f"/api/v1/cases/{case3_id}").status_code == 409
        assert (
            client.post(
                f"/api/v1/conversations/{conv3_id}/messages",
                json={
                    "client_msg_id": str(uuid4()),
                    "intent": "history_playback",
                    "text": "查询 2023 年历史记录",
                    "expected_fact_version": fv3,
                },
            ).status_code
            == 409
        )
    finally:
        with eng.begin() as conn:
            if created_case_ids:
                conn.execute(
                    text("DELETE FROM assessment_case WHERE case_id = ANY(:cids)"),
                    {"cids": created_case_ids},
                )
            if created_pub_ids:
                conn.execute(
                    text("DELETE FROM governance_publish WHERE publish_id = ANY(:pids)"),
                    {"pids": created_pub_ids},
                )
            if created_batch_ids:
                conn.execute(
                    text("DELETE FROM import_batch WHERE batch_id = ANY(:bids)"),
                    {"bids": created_batch_ids},
                )


def test_p1_05_live_pdf_sha256_mismatch_blocks_pages_and_download(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-05: Swapping PDF at bound path with different valid %PDF- blocks page_from, pdf_url, and /pdf."""
    orig_settings = get_settings()
    orig_pdf = (orig_settings.repo_root / "data/standards/pdfs/京建发〔2010〕272号_北京市住宅专项维修资金使用审核标准.pdf").resolve()
    orig_bytes = orig_pdf.read_bytes()

    iso_pdf_dir = tmp_path / "data" / "standards" / "pdfs"
    iso_pdf_dir.mkdir(parents=True, exist_ok=True)
    iso_pdf = iso_pdf_dir / orig_pdf.name
    iso_pdf.write_bytes(orig_bytes)

    iso_settings = replace(
        orig_settings,
        repo_root=tmp_path,
        standards_pdf_dir=iso_pdf_dir.resolve(),
    )
    monkeypatch.setattr(app_config, "get_settings", lambda: iso_settings)
    import app.repo.evidence_repo as ev_repo

    monkeypatch.setattr(ev_repo, "get_settings", lambda: iso_settings)

    client = _login_client("org01029", "Pilot01029!")
    s0_bid = _get_s0_building_id(client)
    case_id, conv_id, fv = _create_case_and_conv(
        client, s0_bid, case_mode="history_playback", desc="P1-05 指纹一致性检验"
    )
    t_ok = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "history_playback",
            "text": "查询 2023 年历史记录",
            "expected_fact_version": fv,
        },
    ).json()
    ev_451 = next(e for e in t_ok["evidence"] if e.get("clause_no") == "4.5.1")
    assert ev_451["pdf_available"] is True
    assert ev_451["page_from"] == 4
    assert client.get(f"/api/v1/evidence/{ev_451['evidence_id']}/pdf").status_code == 200

    # Swap file at same pdf_path with a DIFFERENT valid %PDF- file
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    with iso_pdf.open("wb") as fh:
        writer.write(fh)
    assert iso_pdf.read_bytes().startswith(b"%PDF-")

    # Detail & /pdf MUST block page numbers and streaming
    bad_detail = client.get(f"/api/v1/evidence/{ev_451['evidence_id']}")
    assert bad_detail.status_code == 200
    bd = bad_detail.json()
    assert bd["pdf_available"] is False
    assert bd["page_from"] is None
    assert bd["page_to"] is None
    assert bd["pdf_url"] is None
    assert client.get(f"/api/v1/evidence/{ev_451['evidence_id']}/pdf").status_code == 404

    # New turn & report preview MUST NOT claim physical page numbers
    t_bad = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "history_playback",
            "text": "再次查看历史条文定位",
            "expected_fact_version": fv,
        },
    ).json()
    # Invalid original bytes now revoke the citation, so new turns omit it
    # entirely. The existing token's 404 and redacted detail were checked above.
    assert not [e for e in t_bad["evidence"] if e.get("clause_no") == "4.5.1"]

    fr_bad = client.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": t_bad["turn_id"],
            "expected_fact_version": t_bad["fact_version"],
            "idempotency_key": f"p1-05-bad-{uuid4()}",
        },
    ).json()
    for item in fr_bad["report_json"]["sections"]["clause_references"]["items"]:
        assert item["page_no"] is None
        assert "原件PDF不可用" in item["citation_note"] or "指纹未核验" in item["citation_note"]

    # Restore matching original PDF -> page_from=4 and /pdf=200 recover
    iso_pdf.write_bytes(orig_bytes)
    restored = client.get(f"/api/v1/evidence/{ev_451['evidence_id']}").json()
    assert restored["pdf_available"] is True
    assert restored["page_from"] == 4
    assert restored["pdf_url"] is not None
    assert client.get(f"/api/v1/evidence/{ev_451['evidence_id']}/pdf").status_code == 200


_HEADERS_78 = [
    "id", "幢id", "处理建议结论", "处理建议", "处理建议名称", "创建时间戳",
    "房屋安全鉴定依据", "房屋安全鉴定依据名称", "房屋层数", "房屋鉴定面积",
    "房屋检测日期", "房屋鉴定类型", "房屋鉴定类型名称", "房屋结构类型",
    "房屋结构类型名称", "房屋建造年代", "房屋建筑类别", "房屋建筑类别名称",
    "房屋建筑面积", "房屋抗震鉴定依据", "房屋抗震设计设防类别",
    "房屋抗震设计设防类别名称", "房屋历史状况", "房屋设计使用年限",
    "房屋实际使用性质", "房屋实际使用性质名称", "房屋设计用途",
    "房屋抗震设计设防烈度", "房屋抗震设计设防烈度名称",
    "鉴定结论-现场检查检测情况及主要损坏", "鉴定结论-鉴定结论",
    "鉴定结论-鉴定结论名称", "鉴定结论-鉴定结论解释",
    "鉴定结论-验算评级结果", "鉴定类型", "项目类型", "项目类型名称",
    "使用状态", "唯一标记code", "房屋属性", "质量保修期限", "消防防雷系统",
    "外墙表层", "图纸资料现场测绘", "图纸资料委托方提供", "建委用户的id",
    "房屋抗震现行设防烈度名称", "房屋抗震现行设防烈度", "屋面形式",
    "房屋建筑设备种类", "房屋抗震现行设防类别名称", "房屋抗震现行设防类别",
    "抗震设计依据名称", "抗震设计依据", "房屋地质情况名称", "房屋地质情况",
    "工程项目范围", "备注", "机构编码", "房屋安全鉴定结论名称",
    "鉴定结论-鉴定结论解释1", "鉴定结论-鉴定结论解释2",
    "房屋综合安全鉴定名称", "房屋安全鉴定结论", "房屋综合安全鉴定名称",
    "评估范围和内容", "退回日期", "危房鉴定结论", "危房备注",
    "危房鉴定结论名称", "房屋检测日期结束日期", "危房产权类别",
    "危房产权类别名称", "危房使用性质", "危房使用性质名称", "gettime",
    "x_coordbj2", "y_coordbj2",
]


def _make_78_row(
    rec_id: str,
    zhuang_id: str,
    unique_code: str,
    *,
    basis_name: str,
    damage_desc: str = "外墙饰面砖局部脱落",
    suggestion: str = "建议修复。",
    build_year: str = "2006",
    floors: str = "18",
    structure_name: str = "钢筋混凝土结构",
    detection_date: date | None = date(2023, 10, 15),
) -> list[Any]:
    row: list[Any] = [None] * 78
    row[0] = rec_id
    row[1] = zhuang_id
    row[2] = suggestion
    row[7] = basis_name
    row[8] = floors
    row[10] = detection_date
    row[12] = "安全评估"
    row[14] = structure_name
    row[15] = build_year
    row[22] = "局部维修"
    row[29] = damage_desc
    row[30] = "114100100100"
    row[31] = "符合维修条件"
    row[33] = "符合第4.5.1条及第4.5.3条规定。"
    row[36] = "专项维修"
    row[38] = unique_code
    row[40] = "5"
    row[58] = "01029"
    return row


def _make_safety_78_row(rec_id: str, zhuang_id: str, unique_code: str) -> list[Any]:
    row: list[Any] = [None] * 78
    row[0] = rec_id
    row[1] = zhuang_id
    row[2] = "正常维护。"
    row[7] = "《房屋结构综合安全性鉴定标准》DB11/637-2024"
    row[8] = "6"
    row[10] = date(2023, 10, 15)
    row[12] = "安全性"
    row[14] = "砖混结构"
    row[15] = "1998"
    row[29] = "主体结构基本完好"
    row[30] = "108100101101"
    row[31] = "Bsu级"
    row[36] = "日常"
    row[38] = unique_code
    row[58] = "01047"
    row[59] = "Bsu级"
    row[63] = "10910163"
    return row


def _write_78_xlsx(path: Path, rows: list[list[Any]]) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.append(_HEADERS_78)
    for r in rows:
        ws.append(r)
    wb.save(path)
    wb.close()
    return path


def _cleanup_synthetic_batches(
    ns: str,
    *,
    case_ids: list[int],
    pub_ids: list[int],
    batch_ids: list[int],
) -> None:
    eng = get_engine()
    with eng.begin() as conn:
        if case_ids:
            conn.execute(
                text("DELETE FROM assessment_case WHERE case_id = ANY(:cids)"),
                {"cids": case_ids},
            )
        if pub_ids:
            conn.execute(
                text("DELETE FROM governance_publish WHERE publish_id = ANY(:pids)"),
                {"pids": pub_ids},
            )
        if batch_ids:
            conn.execute(
                text("DELETE FROM building_track_timeline WHERE batch_id = ANY(:bids)"),
                {"bids": batch_ids},
            )
            conn.execute(
                text(
                    """
                    DELETE FROM inspection_revision
                    WHERE raw_id IN (SELECT raw_id FROM raw_rows WHERE batch_id = ANY(:bids))
                    """
                ),
                {"bids": batch_ids},
            )
            conn.execute(
                text(
                    """
                    DELETE FROM inspection_standards
                    WHERE inspection_id IN (
                        SELECT inspection_id FROM inspections WHERE batch_id = ANY(:bids)
                    )
                    """
                ),
                {"bids": batch_ids},
            )
            conn.execute(
                text(
                    """
                    DELETE FROM inspection_source
                    WHERE raw_id IN (SELECT raw_id FROM raw_rows WHERE batch_id = ANY(:bids))
                    """
                ),
                {"bids": batch_ids},
            )
            conn.execute(text('DELETE FROM repair_suggestions WHERE inspection_id IN '
                              '(SELECT inspection_id FROM inspections WHERE batch_id=ANY(:bids))'), {'bids': batch_ids})
            conn.execute(text('DELETE FROM building_attribute_history WHERE building_id IN '
                              '(SELECT building_id FROM buildings WHERE source_namespace=:ns)'), {'ns': ns})
            conn.execute(
                text("DELETE FROM inspections WHERE batch_id = ANY(:bids)"),
                {"bids": batch_ids},
            )
            conn.execute(
                text("DELETE FROM raw_rows WHERE batch_id = ANY(:bids)"),
                {"bids": batch_ids},
            )
            conn.execute(
                text("DELETE FROM import_batch WHERE batch_id = ANY(:bids)"),
                {"bids": batch_ids},
            )
        conn.execute(
            text("DELETE FROM buildings WHERE source_namespace = :ns"),
            {"ns": ns},
        )


def test_p1_joint_emergency_eyewitness_quote_and_temporal_clear() -> None:
    """Joint review P1: eyewitness quote triggers emergency+fact+PDF; historical year+clear does not."""
    client = _login_client("org01029", "Pilot01029!")
    s0_bid = _get_s0_building_id(client)
    eng = get_engine()

    # 1. Eyewitness quote -> emergency_active=True, case_fact written, PDF page 1 warning
    case1, conv1, fv1 = _create_case_and_conv(
        client, s0_bid, case_mode="new_case", desc="Joint P1 目击引语触发"
    )
    t_live = client.post(
        f"/api/v1/conversations/{conv1}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "auto",
            "text": "现场人员刚刚说：“外墙正在掉块”，电梯已恢复正常",
            "expected_fact_version": fv1,
        },
    )
    assert t_live.status_code == 200, t_live.text
    tl = t_live.json()
    assert tl["emergency_active"] is True
    assert tl["fact_version"] == fv1 + 1
    assert tl["warning"] is not None

    with eng.connect() as conn:
        fact_val = conn.execute(
            text(
                """
                SELECT fact_value->>'value'
                FROM case_fact
                WHERE case_id = :cid AND question_id = 'q_active_falling_risk' AND verify_status = 'confirmed'
                """
            ),
            {"cid": case1},
        ).scalar_one_or_none()
        assert fact_val == "是"

    fr1 = client.post(
        f"/api/v1/cases/{case1}/report-revisions",
        json={
            "turn_id": tl["turn_id"],
            "expected_fact_version": tl["fact_version"],
            "idempotency_key": f"jp1-live-{uuid4()}",
        },
    )
    assert fr1.status_code == 202
    rev1 = _wait_for_revision_ready(client, int(fr1.json()["revision_id"]))
    pdf1 = client.get(
        f"/api/v1/report-revisions/{rev1['revision_id']}/download", params={"format": "pdf"}
    ).content
    pages1, _ = _extract_pdf_text(pdf1)
    assert "紧急避险" in pages1[0]

    # 2. Historical year + temporal clear ("2023年记录写着楼体倾斜，现在已无此现象") -> False, NO case_fact, NO PDF warning
    case2, conv2, fv2 = _create_case_and_conv(
        client, s0_bid, case_mode="recurrence_check", desc="Joint P1 历史年份后已消除"
    )
    t_hist_clear = client.post(
        f"/api/v1/conversations/{conv2}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "auto",
            "text": "2023年记录写着楼体倾斜，现在已无此现象",
            "expected_fact_version": fv2,
        },
    )
    assert t_hist_clear.status_code == 200, t_hist_clear.text
    thc = t_hist_clear.json()
    assert thc["emergency_active"] is False
    assert thc["fact_version"] == fv2
    assert thc["warning"] is None

    with eng.connect() as conn:
        cnt = conn.execute(
            text("SELECT COUNT(*) FROM case_fact WHERE case_id = :cid AND question_id = 'q_active_falling_risk'"),
            {"cid": case2},
        ).scalar_one()
        assert cnt == 0

    fr2 = client.post(
        f"/api/v1/cases/{case2}/report-revisions",
        json={
            "turn_id": thc["turn_id"],
            "expected_fact_version": thc["fact_version"],
            "idempotency_key": f"jp1-clear-{uuid4()}",
        },
    )
    assert fr2.status_code == 202
    rev2 = _wait_for_revision_ready(client, int(fr2.json()["revision_id"]))
    pdf2 = client.get(
        f"/api/v1/report-revisions/{rev2['revision_id']}/download", params={"format": "pdf"}
    ).content
    pages2, _ = _extract_pdf_text(pdf2)
    assert "紧急避险" not in pages2[0]

    # 3. Clause-local negation does NOT mask positive second clause
    case3, conv3, fv3 = _create_case_and_conv(
        client, s0_bid, case_mode="new_case", desc="Joint P1 局部否定+后句肯定"
    )
    t_mix = client.post(
        f"/api/v1/conversations/{conv3}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "auto",
            "text": "目前没有掉块，但楼体明显倾斜",
            "expected_fact_version": fv3,
        },
    )
    assert t_mix.status_code == 200, t_mix.text
    assert t_mix.json()["emergency_active"] is True


def test_p1_joint_column_h_only_change_creates_revision_and_isolates_p1(tmp_path: Path) -> None:
    """Joint review P1: Changing only column H creates a new inspection_revision, updates inspections.raw_id, and keeps P1 frozen."""
    ns = f"jp1h_{uuid4().hex[:8]}"
    rec_id = f"{ns}_rec"
    zid = f"{ns}_z"
    ucode = f"{ns}_u"
    h_v1 = "《北京市住宅专项维修资金使用审核标准》（京建发〔2010〕272号）"
    h_v2 = "《北京市住宅专项维修资金使用审核标准》(京建发〔2010〕272号) 依据修订版V2"

    f1 = _write_78_xlsx(tmp_path / "v1.xlsx", [_make_78_row(rec_id, zid, ucode, basis_name=h_v1)])
    f2 = _write_78_xlsx(tmp_path / "v2.xlsx", [_make_78_row(rec_id, zid, ucode, basis_name=h_v2)])

    eng = get_engine()
    client = _login_client("org01029", "Pilot01029!")
    created_cases: list[int] = []
    created_pubs: list[int] = []
    created_batches: list[int] = []

    try:
        l1 = load_excel(f1, source_namespace=ns, engine=eng)
        created_batches.append(l1.batch_id)
        reconcile_batch(l1.batch_id, engine=eng)
        g1 = govern_batch(l1.batch_id, mapping_version=f"{ns}-v1", engine=eng,
                          **release_options(eng, ns, 'full', [(f1, ['repair_fund'])]))
        assert g1.published and g1.publish_id is not None
        p1_id = g1.publish_id
        created_pubs.append(p1_id)

        with eng.connect() as conn:
            insp1 = conn.execute(
                text("SELECT inspection_id, building_id, raw_id FROM inspections WHERE batch_id = :bid"),
                {"bid": l1.batch_id},
            ).mappings().one()
            bid = int(insp1["building_id"])
            insp_id = str(insp1["inspection_id"])
            raw_v1 = str(insp1["raw_id"])

        # Case 1 pinned to P1
        c1_id, conv1_id, fv1 = _create_case_and_conv(client, bid, case_mode="history_playback")
        created_cases.append(c1_id)

        # Load & govern v2 where ONLY column H changed
        l2 = load_excel(f2, source_namespace=ns, engine=eng)
        created_batches.append(l2.batch_id)
        r2 = reconcile_batch(l2.batch_id, engine=eng)
        assert r2.inspections_updated == 1
        g2 = govern_batch(l2.batch_id, mapping_version=f"{ns}-v2", engine=eng,
                          **release_options(eng, ns, 'full', [(f2, ['repair_fund'])]))
        assert g2.published and g2.publish_id is not None
        p2_id = g2.publish_id
        created_pubs.append(p2_id)

        with eng.connect() as conn:
            insp2 = conn.execute(
                text("SELECT raw_id, batch_id FROM inspections WHERE inspection_id = :iid"),
                {"iid": insp_id},
            ).mappings().one()
            assert str(insp2["raw_id"]) != raw_v1
            assert int(insp2["batch_id"]) == l2.batch_id

            revs = conn.execute(
                text("SELECT revision_id, raw_id FROM inspection_revision WHERE inspection_id = :iid ORDER BY revision_id"),
                {"iid": insp_id},
            ).mappings().all()
            assert len(revs) == 2
            assert str(revs[0]["raw_id"]) == raw_v1
            assert str(revs[1]["raw_id"]) == str(insp2["raw_id"])

        # Case 2 pinned to P2
        c2_id, conv2_id, fv2 = _create_case_and_conv(client, bid, case_mode="history_playback")
        created_cases.append(c2_id)

        t1 = client.post(
            f"/api/v1/conversations/{conv1_id}/messages",
            json={
                "client_msg_id": str(uuid4()),
                "intent": "history_playback",
                "text": "查询历史记录",
                "expected_fact_version": fv1,
            },
        ).json()
        assert h_v1 in t1["answer"]
        assert "依据修订版V2" not in t1["answer"]

        t2 = client.post(
            f"/api/v1/conversations/{conv2_id}/messages",
            json={
                "client_msg_id": str(uuid4()),
                "intent": "history_playback",
                "text": "查询历史记录",
                "expected_fact_version": fv2,
            },
        ).json()
        assert "依据修订版V2" in t2["answer"]
    finally:
        _cleanup_synthetic_batches(
            ns, case_ids=created_cases, pub_ids=created_pubs, batch_ids=created_batches
        )


def test_p1_joint_disjoint_multi_batch_preserves_buildings_and_pins_p1(tmp_path: Path) -> None:
    """Joint review P1: Publishing disjoint Batch B preserves Batch A and Batch 1 buildings while isolating P1."""
    ns = f"jp1mb_{uuid4().hex[:8]}"
    fa = _write_78_xlsx(
        tmp_path / "batch_a.xlsx",
        [
            _make_78_row(
                f"{ns}_ra",
                f"{ns}_za",
                f"{ns}_ua",
                basis_name="京建发〔2010〕272号",
                damage_desc="BATCH_A_DAMAGE_X",
                build_year="2008",
            )
        ],
    )
    fb = _write_78_xlsx(
        tmp_path / "batch_b.xlsx",
        [
            _make_78_row(
                f"{ns}_rb",
                f"{ns}_zb",
                f"{ns}_ub",
                basis_name="京建发〔2010〕272号",
                damage_desc="BATCH_B_DAMAGE_Y",
                build_year="2012",
            )
        ],
    )

    eng = get_engine()
    client = _login_client("org01029", "Pilot01029!")
    created_cases: list[int] = []
    created_pubs: list[int] = []
    created_batches: list[int] = []

    try:
        la = load_excel(fa, source_namespace=ns, engine=eng)
        created_batches.append(la.batch_id)
        reconcile_batch(la.batch_id, engine=eng)
        ga = govern_batch(la.batch_id, mapping_version=f"{ns}-va", engine=eng,
                          **release_options(eng, ns, 'incremental', [(fa, ['repair_fund'])]))
        assert ga.published and ga.publish_id is not None
        p1_id = ga.publish_id
        created_pubs.append(p1_id)

        with eng.connect() as conn:
            bid_x = int(
                conn.execute(
                    text("SELECT building_id FROM inspections WHERE batch_id = :bid"),
                    {"bid": la.batch_id},
                ).scalar_one()
            )

        # Case A pinned to P1
        case_a_id, conv_a_id, fv_a = _create_case_and_conv(client, bid_x, case_mode="history_playback")
        created_cases.append(case_a_id)

        # Publish disjoint Batch B -> P2
        lb = load_excel(fb, source_namespace=ns, engine=eng)
        created_batches.append(lb.batch_id)
        reconcile_batch(lb.batch_id, engine=eng)
        gb = govern_batch(lb.batch_id, mapping_version=f"{ns}-vb", engine=eng,
                          **release_options(eng, ns, 'incremental', [(fa, ['repair_fund']), (fb, ['repair_fund'])]))
        assert gb.published and gb.publish_id is not None
        p2_id = gb.publish_id
        created_pubs.append(p2_id)

        with eng.connect() as conn:
            bid_y = int(
                conn.execute(
                    text("SELECT building_id FROM inspections WHERE batch_id = :bid"),
                    {"bid": lb.batch_id},
                ).scalar_one()
            )

        # GET /buildings must still see BOTH Building X and Building Y (and S0 A 楼)!
        bx_items = client.get("/api/v1/buildings", params={"q": "BATCH_A_DAMAGE_X"}).json()["items"]
        by_items = client.get("/api/v1/buildings", params={"q": "BATCH_B_DAMAGE_Y"}).json()["items"]
        s0_items = client.get("/api/v1/buildings", params={"q": "试点 A"}).json()["items"]
        assert any(int(b["building_id"]) == bid_x for b in bx_items)
        assert any(int(b["building_id"]) == bid_y for b in by_items)
        assert any(b.get("is_s0_pilot") for b in s0_items)

        # Case B on Building Y pins P2, while Case A stays pinned on P1
        case_b_id, conv_b_id, fv_b = _create_case_and_conv(client, bid_y, case_mode="history_playback")
        created_cases.append(case_b_id)
        assert client.get(f"/api/v1/cases/{case_a_id}").json()["publish_id"] == p1_id
        assert client.get(f"/api/v1/cases/{case_b_id}").json()["publish_id"] == p2_id

        ta = client.post(
            f"/api/v1/conversations/{conv_a_id}/messages",
            json={
                "client_msg_id": str(uuid4()),
                "intent": "history_playback",
                "text": "查询历史记录",
                "expected_fact_version": fv_a,
            },
        ).json()
        tb = client.post(
            f"/api/v1/conversations/{conv_b_id}/messages",
            json={
                "client_msg_id": str(uuid4()),
                "intent": "history_playback",
                "text": "查询历史记录",
                "expected_fact_version": fv_b,
            },
        ).json()
        assert "BATCH_A_DAMAGE_X" in ta["answer"]
        assert "BATCH_B_DAMAGE_Y" in tb["answer"]
    finally:
        _cleanup_synthetic_batches(
            ns, case_ids=created_cases, pub_ids=created_pubs, batch_ids=created_batches
        )


@pytest.mark.parametrize('old_fails', [True, False])
def test_p2_joint_stale_rendering_job_recovery(monkeypatch, old_fails) -> None:
    """Joint review P2: Stale 'rendering' job is reclaimed by worker & retry API without overwriting frozen PDFs."""
    client = _login_client("org01029", "Pilot01029!")
    s0_bid = _get_s0_building_id(client)
    case_id, conv_id, fv = _create_case_and_conv(
        client, s0_bid, case_mode="history_playback", desc="Joint P2 僵尸 rendering 恢复"
    )
    turn = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "history_playback",
            "text": "查询 2023 年历史记录",
            "expected_fact_version": fv,
        },
    ).json()

    eng = get_engine()
    out_dir = get_settings().report_output_dir

    subprocess.run(["docker", "stop", WORKER_CONTAINER], check=True)
    try:
        fr = client.post(
            f"/api/v1/cases/{case_id}/report-revisions",
            json={
                "turn_id": turn["turn_id"],
                "expected_fact_version": turn["fact_version"],
                "idempotency_key": f"jp2-stale-{uuid4()}",
            },
        )
        assert fr.status_code == 202
        rev_id = int(fr.json()["revision_id"])
        job_id = int(fr.json()["job_id"])

        # Simulate fresh rendering job -> neither worker stale reclaim nor /retry should reset it prematurely
        with eng.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE report_render_job
                    SET status = 'rendering', attempt_count = 1, updated_at = now()
                    WHERE job_id = :jid
                    """
                ),
                {"jid": job_id},
            )
        assert report_worker.process_next_job(eng, out_dir, stale_after_seconds=90) is False
        retry_fresh = client.post(f"/api/v1/report-revisions/{rev_id}/retry")
        assert retry_fresh.status_code == 202
        assert retry_fresh.json()["status"] == "rendering"

        # Now age updated_at to 120s ago -> /retry MUST reset stale 'rendering' to 'pending'
        with eng.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE report_render_job
                    SET status = 'rendering', updated_at = now() - interval '120 seconds'
                    WHERE job_id = :jid
                    """
                ),
                {"jid": job_id},
            )
        retry_stale = client.post(f"/api/v1/report-revisions/{rev_id}/retry")
        assert retry_stale.status_code == 202
        assert retry_stale.json()["revision_id"] == rev_id
        assert retry_stale.json()["status"] == "pending"

        # Now simulate stale 'rendering' again and let real Docker worker reclaim it via --once --stale-after 90
        with eng.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE report_render_job
                    SET status = 'rendering', updated_at = now() - interval '120 seconds'
                    WHERE job_id = :jid
                    """
                ),
                {"jid": job_id},
            )
        def delayed_renderer(**kwargs):
            with eng.begin() as conn:
                conn.execute(text("UPDATE report_render_job SET updated_at=now()-interval '120 seconds' WHERE job_id=:j"), {'j': job_id})
            subprocess.run(['docker', 'compose', '--profile', 'report', 'run', '--rm', '-T',
                            'report-worker', 'python3', '-m', 'app.workers.report_worker', '--once'],
                           cwd=str(REPO_ROOT), check=True)
            assert client.get(f'/api/v1/report-revisions/{rev_id}').json()['job_status'] == 'ready'
            if old_fails:
                raise ReportRenderError('old renderer returned after takeover')
            for key in ('rel_pdf_path', 'rel_docx_path'):
                path = kwargs['output_dir'] / kwargs[key]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'stale')
            return ('0'*64, '0'*64, 1)

        monkeypatch.setattr(report_worker, 'render_report_pdf', delayed_renderer)
        assert report_worker.process_next_job(eng, out_dir, stale_after_seconds=90)
        ready_detail = client.get(f"/api/v1/report-revisions/{rev_id}").json()
        assert ready_detail["job_status"] == "ready"
        assert ready_detail["attempt_count"] >= 2
        orig_sha = ready_detail["pdf_sha256"]
        assert orig_sha
        orig_bytes = client.get(
            f"/api/v1/report-revisions/{rev_id}/download", params={"format": "pdf"}
        ).content
        assert hashlib.sha256(orig_bytes).hexdigest() == orig_sha

        # Guard: if an already-frozen revision is marked stale 'rendering', worker MUST NOT overwrite frozen PDF
        with eng.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE report_render_job
                    SET status = 'rendering', updated_at = now() - interval '120 seconds'
                    WHERE job_id = :jid
                    """
                ),
                {"jid": job_id},
            )
        subprocess.run(
            [
                "docker",
                "compose",
                "--profile",
                "report",
                "run",
                "--rm",
                "-T",
                "report-worker",
                "python3",
                "-m",
                "app.workers.report_worker",
                "--once",
                "--stale-after",
                "90",
            ],
            cwd=str(REPO_ROOT),
            check=True,
        )
        after_guard = client.get(f"/api/v1/report-revisions/{rev_id}").json()
        assert after_guard["job_status"] == "failed"
        assert after_guard["pdf_sha256"] == orig_sha
        pdf_disk = out_dir / f"case_{case_id}" / f"rev_{ready_detail['revision_no']}.pdf"
        assert hashlib.sha256(pdf_disk.read_bytes()).hexdigest() == orig_sha
    finally:
        subprocess.run(["docker", "start", WORKER_CONTAINER], check=True)



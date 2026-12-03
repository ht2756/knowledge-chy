"""Wave 04 S7 evidence projections, Claim 4-tuple validation, export immutability, and field review tests."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
from datetime import date
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from docxtpl import DocxTemplate
from pypdf import PdfReader
from sqlalchemy import text

from app.services.report_renderer import (
    _normalize_report_context,
    _validate_pdf,
    resolve_template_path,
)
from app.workers import report_worker
from tests.wave04.conftest import (
    create_case_turn_with_facts,
    login_test_client,
    seed_s7_environment,
    temporary_test_user,
)


def _docker_libreoffice_render(
    *,
    report_json: dict[str, Any],
    output_dir: Path,
    rel_docx_path: str | Path,
    rel_pdf_path: str | Path,
    template_path: str | Path | None = None,
    job_id: int | str | None = None,
    timeout_seconds: int = 60,
) -> tuple[str, str, int]:
    """Render real docxtpl DOCX and convert via LibreOffice inside house-safety-kb-report-worker."""
    tpl = (
        Path(template_path)
        if template_path is not None
        else resolve_template_path(str(report_json.get("template_version") or "s3_repair_fund_v1"))
    )
    ctx = _normalize_report_context(report_json)
    dest_docx = output_dir / rel_docx_path
    dest_pdf = output_dir / rel_pdf_path
    dest_docx.parent.mkdir(parents=True, exist_ok=True)
    dest_pdf.parent.mkdir(parents=True, exist_ok=True)

    work_dir = output_dir / f".lo_work_{job_id or uuid4().hex[:8]}"
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        tmp_docx = work_dir / "report.docx"
        tmp_pdf = work_dir / "report.pdf"
        doc = DocxTemplate(str(tpl))
        doc.render(ctx)
        doc.save(str(tmp_docx))

        proc = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "-v",
                f"{work_dir}:/work",
                "house-safety-kb-report-worker",
                "soffice",
                "--headless",
                "--norestore",
                "-env:UserInstallation=file:///tmp/lo_profile_w04",
                "--convert-to",
                "pdf",
                "--outdir",
                "/work",
                "/work/report.docx",
            ],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=True,
        )
        assert tmp_pdf.exists(), f"LibreOffice failed: {proc.stderr} {proc.stdout}"
        pages = _validate_pdf(tmp_pdf)
        docx_bytes = tmp_docx.read_bytes()
        pdf_bytes = tmp_pdf.read_bytes()
        dest_docx.write_bytes(docx_bytes)
        dest_pdf.write_bytes(pdf_bytes)
        return (
            hashlib.sha256(docx_bytes).hexdigest(),
            hashlib.sha256(pdf_bytes).hexdigest(),
            pages,
        )
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def _extract_pdf_text(pdf_bytes: bytes) -> str:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    return "\n".join((p.extract_text() or "").strip() for p in reader.pages)


def test_evidence_projections_and_redaction_isolation(
    tmp_path: Path,
    isolated_pg,
    reset_runtime_caches,
) -> None:
    """Verify case_fact, neighbor_chunk, and unverified clause evidence endpoints & isolation."""
    eng, url = isolated_pg
    reset_runtime_caches(
        DATABASE_URL=url,
        REPORT_OUTPUT_DIR=str(tmp_path / "reports"),
        WAVE04_PROTOTYPE_ENABLED="true",
    )

    from app.repo.evidence_repo import (
        ensure_case_fact_evidence_token,
        ensure_clause_evidence_token,
        ensure_neighbor_chunk_evidence_token,
    )

    with eng.begin() as conn:
        env_data = seed_s7_environment(conn)
        c1 = create_case_turn_with_facts(
            conn,
            publish_id=env_data["publish_id"],
            building_id=env_data["building_a_id"],
            tracks=["repair_fund", "safety"],
        )
        c2 = create_case_turn_with_facts(
            conn,
            publish_id=env_data["publish_id"],
            building_id=env_data["building_a_id"],
            tracks=["repair_fund", "safety"],
        )
        ev_fact = ensure_case_fact_evidence_token(
            conn,
            org_code="01029",
            case_id=c1["case_id"],
            building_id=env_data["building_a_id"],
            fact_id=c1["fact_ids"]["repair.completion_or_review_record"],
            fact_key="repair.completion_or_review_record",
            fact_version=1,
        )
        ev_neighbor = ensure_neighbor_chunk_evidence_token(
            conn,
            org_code="01029",
            case_id=c1["case_id"],
            case_building_id=env_data["building_a_id"],
            publish_id=env_data["publish_id"],
            chunk_id=env_data["chunk_b_id"],
            neighbor_alias="邻楼参考-B1",
        )
        ev_unverified_clause = ensure_clause_evidence_token(
            conn,
            org_code="01029",
            building_id=env_data["building_a_id"],
            case_id=c1["case_id"],
            edition_id="京建发〔2010〕272号",
            clause_no="4.9.9",
            citation_label="未核条文",
        )
        b_row = conn.execute(
            text("SELECT zhuang_id, unique_code FROM buildings WHERE building_id = :bid"),
            {"bid": env_data["building_b_id"]},
        ).mappings().one()

    client_a = login_test_client(env_data["user_a"], env_data["pass_a"])
    client_b = login_test_client(env_data["user_b"], env_data["pass_b"])

    # 1. case_fact projection
    r_fact = client_a.get(f"/api/v1/evidence/{ev_fact}", params={"case_id": c1["case_id"]})
    assert r_fact.status_code == 200, r_fact.text
    jf = r_fact.json()
    assert jf["kind"] == "case_fact"
    assert jf["case_id"] == c1["case_id"]
    assert "target_ref" not in jf
    # Cross-case and cross-org blocked with 404
    assert client_a.get(f"/api/v1/evidence/{ev_fact}", params={"case_id": c2["case_id"]}).status_code == 404
    assert client_b.get(f"/api/v1/evidence/{ev_fact}").status_code == 404

    # 2. neighbor_chunk projection & zero-leakage
    r_nb = client_a.get(f"/api/v1/evidence/{ev_neighbor}", params={"case_id": c1["case_id"]})
    assert r_nb.status_code == 200, r_nb.text
    jnb = r_nb.json()
    assert jnb["kind"] == "neighbor_chunk"
    assert jnb["neighbor_alias"] == "邻楼参考-B1"
    assert jnb["detection_date"] == "2022-05-10"
    assert jnb["date_unknown"] is False
    assert jnb["grade_code"] == "Csu"
    assert jnb["conclusion_raw"] == "Csu"
    assert jnb["damage_desc"] == "B楼独有记录：B楼山墙斜向裂缝"
    assert jnb["suggestion"] == "建议对邻楼裂缝进行加固"
    assert jnb["editions"] == ["DB11/ 637-2015"]
    assert jnb["edition_details"] == [
        {
            "edition_id": "DB11/ 637-2015",
            "code": "DB11/T 637-2024",
            "name": "房屋结构综合安全性鉴定标准",
            "version": "2015",
            "status": "废止",
        }
    ]
    assert "target_ref" not in jnb
    assert "pdf_url" not in jnb or jnb["pdf_url"] is None
    assert "building_id" not in jnb
    assert "zhuang_id" not in jnb
    assert "unique_code" not in jnb
    assert "raw_id" not in jnb
    assert "address" not in jnb
    assert "source_file" not in jnb
    assert env_data["building_b_id"] not in jnb.values()
    blob_nb = json.dumps(jnb, ensure_ascii=False)
    for forbidden in (
        str(b_row["zhuang_id"]),
        str(b_row["unique_code"]),
        "FORBIDDEN_RAW_B1",
        f"FORBIDDEN_RAW_B_{env_data['publish_id']}",
        "01029",
        "private_source.xlsx",
    ):
        assert forbidden not in blob_nb, f"Neighbor projection leaked {forbidden}"
    # Cross-case reuse & PDF download blocked
    assert client_a.get(f"/api/v1/evidence/{ev_neighbor}", params={"case_id": c2["case_id"]}).status_code == 404
    assert client_a.get(f"/api/v1/evidence/{ev_neighbor}/pdf").status_code == 404
    assert client_b.get(f"/api/v1/evidence/{ev_neighbor}").status_code == 404

    # 3. Unverified clause preserves G3-04 contract (page_from=null, pdf_url=null, /pdf -> 404)
    r_uc = client_a.get(f"/api/v1/evidence/{ev_unverified_clause}")
    assert r_uc.status_code == 200, r_uc.text
    juc = r_uc.json()
    assert juc["transcription_verified"] is False
    assert juc["page_from"] is None
    assert juc["pdf_url"] is None
    assert juc["available"] is False
    assert client_a.get(f"/api/v1/evidence/{ev_unverified_clause}/pdf").status_code == 404


def test_direct_mismatched_claims_blocked_with_422_no_revision_or_job(
    tmp_path: Path,
    isolated_pg,
    reset_runtime_caches,
) -> None:
    """Direct submission of mismatched Claims MUST return 422 and create 0 revisions/jobs."""
    eng, url = isolated_pg
    reset_runtime_caches(
        DATABASE_URL=url,
        REPORT_OUTPUT_DIR=str(tmp_path / "reports"),
        WAVE04_PROTOTYPE_ENABLED="true",
    )

    from app.repo.evidence_repo import (
        ensure_case_fact_evidence_token,
        ensure_clause_evidence_token,
        ensure_excel_cell_evidence_token,
        ensure_neighbor_chunk_evidence_token,
    )

    with eng.begin() as conn:
        env_data = seed_s7_environment(conn)
        c1 = create_case_turn_with_facts(
            conn,
            publish_id=env_data["publish_id"],
            building_id=env_data["building_a_id"],
            tracks=["repair_fund", "safety"],
        )
        c2 = create_case_turn_with_facts(
            conn,
            publish_id=env_data["publish_id"],
            building_id=env_data["building_b_id"],
            tracks=["repair_fund", "safety"],
        )
        ev_fact = ensure_case_fact_evidence_token(
            conn,
            org_code="01029",
            case_id=c1["case_id"],
            building_id=env_data["building_a_id"],
            fact_id=c1["fact_ids"]["repair.completion_or_review_record"],
            fact_key="repair.completion_or_review_record",
            fact_version=1,
        )
        ev_neighbor = ensure_neighbor_chunk_evidence_token(
            conn,
            org_code="01029",
            case_id=c1["case_id"],
            case_building_id=env_data["building_a_id"],
            publish_id=env_data["publish_id"],
            chunk_id=env_data["chunk_b_id"],
            neighbor_alias="邻楼参考-B1",
        )
        ev_neighbor_c2 = ensure_neighbor_chunk_evidence_token(
            conn,
            org_code="01029",
            case_id=c2["case_id"],
            case_building_id=env_data["building_b_id"],
            publish_id=env_data["publish_id"],
            chunk_id=env_data["chunk_b_id"],
            neighbor_alias="邻楼参考-C2",
        )
        ev_hist = ensure_excel_cell_evidence_token(
            conn,
            org_code="01029",
            building_id=env_data["building_a_id"],
            case_id=c1["case_id"],
            publish_id=env_data["publish_id"],
            batch_id=env_data["batch_id"],
            sheet="Sheet1",
            row_no=9,
            col_letter="AD",
            source_file="private_source.xlsx",
            source_sha256="a" * 64,
        )
        ev_unverified = ensure_clause_evidence_token(
            conn,
            org_code="01029",
            building_id=env_data["building_a_id"],
            case_id=c1["case_id"],
            edition_id="京建发〔2010〕272号",
            clause_no="4.9.9",
            citation_label="未核条文",
        )
        ev_expl = ensure_clause_evidence_token(
            conn,
            org_code="01029",
            building_id=env_data["building_a_id"],
            case_id=c1["case_id"],
            edition_id="京建发〔2010〕272号",
            clause_no="4.5.2",
            citation_label="条文说明",
        )

    client = login_test_client(env_data["user_a"], env_data["pass_a"])

    bad_claim_cases = [
        (
            "neighbor_in_current_conclusion",
            {
                "text": "邻楼评定为 Csu，本楼评为 Csu",
                "evidence_id": ev_neighbor,
                "subject_type": "neighbor_case",
                "subject_id": "邻楼参考-B1",
                "event_date": "2022-05-10",
                "assertion_type": "safety_grade",
                "target_section": "current_conclusion",
            },
            "subject_mismatch",
        ),
        (
            "neighbor_token_from_other_case",
            {
                "text": "邻楼参考（邻楼参考-C2，2022-05-10）记载：墙体开裂",
                "evidence_id": ev_neighbor_c2,
                "subject_type": "neighbor_case",
                "subject_id": "邻楼参考-C2",
                "event_date": "2022-05-10",
                "assertion_type": "neighbor_reference",
                "target_section": "neighbor_references",
            },
            "subject_mismatch",
        ),
        (
            "stale_fact_version_claim",
            {
                "text": "本次确认事实：无完工记录",
                "evidence_id": ev_fact,
                "subject_type": "current_case",
                "subject_id": f"case:{c1['case_id']}",
                "assertion_type": "current_fact",
                "target_section": "current_facts",
                "fact_version": 99,
            },
            "version_mismatch",
        ),
        (
            "completion_hallucination_from_no_record",
            {
                "text": "已完工验收合格，确认属于修后复发",
                "evidence_id": ev_fact,
                "subject_type": "current_case",
                "subject_id": f"case:{c1['case_id']}",
                "assertion_type": "current_conclusion",
                "target_section": "risk_and_gaps",
                "fact_version": 1,
            },
            "hallucinated_fact",
        ),
        (
            "ungrounded_seepage_cause_hypothesis",
            {
                "text": "外墙脱落系渗水导致",
                "evidence_id": ev_fact,
                "subject_type": "current_case",
                "subject_id": f"case:{c1['case_id']}",
                "assertion_type": "general",
                "target_section": "risk_and_gaps",
                "fact_version": 1,
            },
            "hallucinated_fact",
        ),
        (
            "unverified_clause_claim",
            {
                "text": "依据京建发〔2010〕272号第4.9.9条",
                "evidence_id": ev_unverified,
                "subject_type": "standard_clause",
                "subject_id": "京建发〔2010〕272号#4.9.9",
                "assertion_type": "clause_citation",
                "target_section": "clause_references",
            },
            "unverified_clause",
        ),
        (
            "explanation_text_part_claim",
            {
                "text": "依据京建发〔2010〕272号第4.5.2条条文说明",
                "evidence_id": ev_expl,
                "subject_type": "standard_clause",
                "subject_id": "京建发〔2010〕272号#4.5.2",
                "assertion_type": "clause_citation",
                "target_section": "clause_references",
            },
            "unverified_clause",
        ),
        (
            "history_upgrade_to_current_eligible",
            {
                "text": "该次历史记录表明今日仍符合维修条件",
                "evidence_id": ev_hist,
                "subject_type": "self_history",
                "subject_id": f"楼幢 #{env_data['building_a_id']}",
                "event_date": "2023-11-16",
                "assertion_type": "self_history",
                "target_section": "history_playback",
            },
            "hallucinated_fact",
        ),
    ]

    for label, claim_dict, expected_code in bad_claim_cases:
        resp = client.post(
            f"/api/v1/cases/{c1['case_id']}/report-revisions",
            json={
                "turn_id": c1["turn_id"],
                "expected_fact_version": 1,
                "idempotency_key": f"bad-{label}-{uuid4().hex[:8]}",
                "claims": [claim_dict],
            },
        )
        assert resp.status_code == 422, f"{label}: expected 422, got {resp.status_code}: {resp.text}"
        detail = resp.json()["detail"]
        assert isinstance(detail, dict), f"{label}: expected structured detail dict, got {detail}"
        assert detail.get("error_code") == expected_code, f"{label}: {detail}"

    with eng.connect() as conn:
        rev_cnt = conn.scalar(
            text("SELECT COUNT(*) FROM report_revision WHERE case_id = :cid"),
            {"cid": c1["case_id"]},
        )
        job_cnt = conn.scalar(
            text(
                """
                SELECT COUNT(*)
                FROM report_render_job j
                JOIN report_revision r ON r.revision_id = j.revision_id
                WHERE r.case_id = :cid
                """
            ),
            {"cid": c1["case_id"]},
        )
        assert rev_cnt == 0
        assert job_cnt == 0


def test_s7_multitrack_pdf_export_s3_compat_sha_immutability_and_field_review(
    tmp_path: Path,
    isolated_pg,
    reset_runtime_caches,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify S7 multitrack DOCX/PDF export, S3 compat, old PDF SHA-256 immutability, and field_review."""
    eng, url = isolated_pg
    out_dir = tmp_path / "reports"
    reset_runtime_caches(
        DATABASE_URL=url,
        REPORT_OUTPUT_DIR=str(out_dir),
        WAVE04_PROTOTYPE_ENABLED="true",
        FIELD_REVIEW_WRITE_ENABLED="false",
        FIELD_REVIEW_KIND="test",
    )
    monkeypatch.setattr(report_worker, "render_report_pdf", _docker_libreoffice_render)

    with eng.begin() as conn:
        env_data = seed_s7_environment(conn)
        # Case A1: legacy S3 workflow_version='s3' (single repair_fund)
        s3_case = create_case_turn_with_facts(
            conn,
            publish_id=env_data["publish_id"],
            building_id=env_data["building_a_id"],
            tracks=["repair_fund"],
            workflow_version="s3",
        )
        # Case A2: S7 dual-track workflow_version='s7'
        s7_case = create_case_turn_with_facts(
            conn,
            publish_id=env_data["publish_id"],
            building_id=env_data["building_a_id"],
            tracks=["repair_fund", "safety"],
            workflow_version="s7",
        )

    client_a = login_test_client(env_data["user_a"], env_data["pass_a"])
    client_b = login_test_client(env_data["user_b"], env_data["pass_b"])

    # 1. S3 legacy case still freezes with s3_repair_fund_v1 even though WAVE04_PROTOTYPE_ENABLED=true
    s3_freeze = client_a.post(
        f"/api/v1/cases/{s3_case['case_id']}/report-revisions",
        json={
            "turn_id": s3_case["turn_id"],
            "expected_fact_version": 1,
            "idempotency_key": f"s3-compat-{uuid4().hex[:8]}",
        },
    )
    assert s3_freeze.status_code == 202, s3_freeze.text
    assert s3_freeze.json()["template_version"] == "s3_repair_fund_v1"
    assert report_worker.process_next_job(eng, out_dir) is True
    s3_dl = client_a.get(f"/api/v1/report-revisions/{s3_freeze.json()['revision_id']}/download", params={"format": "pdf"})
    assert s3_dl.status_code == 200
    assert s3_dl.content.startswith(b"%PDF-")

    # 2. S7 dual-track case freezes with s7_multitrack_v1, excludes AI crosscheck, renders real Chinese DOCX & PDF
    s7_rev1 = client_a.post(
        f"/api/v1/cases/{s7_case['case_id']}/report-revisions",
        json={
            "turn_id": s7_case["turn_id"],
            "expected_fact_version": 1,
            "idempotency_key": f"s7-rev1-{uuid4().hex[:8]}",
        },
    )
    assert s7_rev1.status_code == 202, s7_rev1.text
    rev1_data = s7_rev1.json()
    rev1_id = int(rev1_data["revision_id"])
    assert rev1_data["template_version"] == "s7_multitrack_v1"
    assert rev1_data["review_status"] == "unreviewed"
    assert rev1_data["derived_review_status"] == "unreviewed"
    rjson = rev1_data["report_json"]
    assert rjson["schema_version"] == "s7-multitrack-v1"
    assert [ts["track"] for ts in rjson["track_sections"]] == ["repair_fund", "safety"]
    assert "ai_crosscheck" not in json.dumps(rjson, ensure_ascii=False)
    assert any("DB11/ 637-2015" in str(w) for w in rjson.get("abolished_edition_warnings", []))

    # Before worker renders -> download returns 409
    assert client_a.get(f"/api/v1/report-revisions/{rev1_id}/download", params={"format": "pdf"}).status_code == 409

    assert report_worker.process_next_job(eng, out_dir) is True
    pdf1_resp = client_a.get(f"/api/v1/report-revisions/{rev1_id}/download", params={"format": "pdf"})
    docx1_resp = client_a.get(f"/api/v1/report-revisions/{rev1_id}/download", params={"format": "docx"})
    assert pdf1_resp.status_code == 200
    assert docx1_resp.status_code == 200
    assert pdf1_resp.content.startswith(b"%PDF-")
    rev1_pdf_sha = hashlib.sha256(pdf1_resp.content).hexdigest()
    pdf1_text = _extract_pdf_text(pdf1_resp.content)
    assert "辅助分析，未经专业鉴定，需现场复核" in pdf1_text
    assert "repair_fund" in pdf1_text or "维修资金" in pdf1_text
    assert "safety" in pdf1_text or "安全性鉴定" in pdf1_text
    assert "AI 初判，待核验" not in pdf1_text
    assert "ai_crosscheck" not in pdf1_text

    # 3. Simulate fact correction to fact_version=2 and freeze+export Rev 2 -> Rev 1 PDF SHA-256 MUST NOT change
    with eng.begin() as conn:
        conn.execute(
            text("UPDATE assessment_case SET fact_version = 2, status = 'asking' WHERE case_id = :cid"),
            {"cid": s7_case["case_id"]},
        )
        conn.execute(
            text(
                """
                UPDATE case_fact
                SET verify_status = 'superseded'
                WHERE case_id = :cid AND fact_key = 'repair.within_warranty'
                """
            ),
            {"cid": s7_case["case_id"]},
        )
        conn.execute(
            text(
                """
                INSERT INTO case_fact (
                    case_id, question_id, fact_key, fact_value, source, verify_status, fact_version
                )
                VALUES (
                    :cid, 'q_within_warranty', 'repair.within_warranty', '{"value":"否"}'::jsonb,
                    'user', 'confirmed', 2
                )
                """
            ),
            {"cid": s7_case["case_id"]},
        )
        msg2 = int(
            conn.scalar(
                text(
                    """
                    INSERT INTO message (conversation_id, client_msg_id, role, content, request_sha256)
                    VALUES (:conv, :cmid, 'user', '更正：已过保修期', :sha)
                    RETURNING message_id
                    """
                ),
                {"conv": s7_case["conv_id"], "cmid": f"cm2_{uuid4().hex}", "sha": "8" * 64},
            )
        )
        turn2_id = int(
            conn.scalar(
                text(
                    """
                    INSERT INTO turn_snapshot (
                        conversation_id, message_id, case_id, publish_id, fact_version, response_json
                    )
                    VALUES (:conv, :mid, :cid, :pid, 2, CAST(:rjson AS JSONB))
                    RETURNING turn_id
                    """
                ),
                {
                    "conv": s7_case["conv_id"],
                    "mid": msg2,
                    "cid": s7_case["case_id"],
                    "pid": env_data["publish_id"],
                    "rjson": json.dumps({"intent": "recurrence_check", "emergency_active": False}),
                },
            )
        )

    s7_rev2 = client_a.post(
        f"/api/v1/cases/{s7_case['case_id']}/report-revisions",
        json={
            "turn_id": turn2_id,
            "expected_fact_version": 2,
            "idempotency_key": f"s7-rev2-{uuid4().hex[:8]}",
        },
    )
    assert s7_rev2.status_code == 202, s7_rev2.text
    rev2_id = int(s7_rev2.json()["revision_id"])
    assert report_worker.process_next_job(eng, out_dir) is True
    pdf2_resp = client_a.get(f"/api/v1/report-revisions/{rev2_id}/download", params={"format": "pdf"})
    assert pdf2_resp.status_code == 200
    assert hashlib.sha256(pdf2_resp.content).hexdigest() != rev1_pdf_sha

    # Re-download Rev 1 PDF -> exact SHA-256 unchanged!
    pdf1_redl = client_a.get(f"/api/v1/report-revisions/{rev1_id}/download", params={"format": "pdf"})
    assert pdf1_redl.status_code == 200
    assert hashlib.sha256(pdf1_redl.content).hexdigest() == rev1_pdf_sha

    # 4. Field review auth matrix & test/real state rules
    with temporary_test_user(eng, org_code="01029", role="reviewer") as rev_user:
        # 401 unauthenticated
        anon = client_a.post.__self__.__class__(client_a.app)
        assert anon.post(
            f"/api/v1/report-revisions/{rev2_id}/field-review",
            json={"track": "repair_fund", "verdict": "agree"},
        ).status_code == 401

        # 404 cross-org even when write switch is disabled
        assert client_b.post(
            f"/api/v1/report-revisions/{rev2_id}/field-review",
            json={"track": "repair_fund", "verdict": "agree"},
        ).status_code == 404

        # 403 default disabled even for active reviewer
        rev_client = login_test_client(rev_user["username"], rev_user["password"])
        assert rev_client.post(
            f"/api/v1/report-revisions/{rev2_id}/field-review",
            json={"track": "repair_fund", "verdict": "agree"},
        ).status_code == 403

        # Enable FIELD_REVIEW_WRITE_ENABLED=true with kind=test
        reset_runtime_caches(
            DATABASE_URL=url,
            REPORT_OUTPUT_DIR=str(out_dir),
            WAVE04_PROTOTYPE_ENABLED="true",
            FIELD_REVIEW_WRITE_ENABLED="true",
            FIELD_REVIEW_KIND="test",
        )
        # 403 for analyst role
        assert client_a.post(
            f"/api/v1/report-revisions/{rev2_id}/field-review",
            json={"track": "repair_fund", "verdict": "agree"},
        ).status_code == 403

        # 422 extra="forbid" blocks client-supplied review_kind
        assert rev_client.post(
            f"/api/v1/report-revisions/{rev2_id}/field-review",
            json={"track": "repair_fund", "verdict": "agree", "review_kind": "real"},
        ).status_code == 422

        # 422 modify without non-empty reason
        assert rev_client.post(
            f"/api/v1/report-revisions/{rev2_id}/field-review",
            json={"track": "repair_fund", "verdict": "modify", "reason": "   "},
        ).status_code == 422

        # test review agree & modify succeed (201) without changing exported status or PDF hash
        fr_test1 = rev_client.post(
            f"/api/v1/report-revisions/{rev2_id}/field-review",
            json={"track": "repair_fund", "verdict": "agree"},
        )
        assert fr_test1.status_code == 201, fr_test1.text
        assert fr_test1.json()["review"]["review_kind"] == "test"
        assert fr_test1.json()["derived_review_status"] == "test_reviewed"
        assert fr_test1.json()["case_status"] == "exported"

        fr_test2 = rev_client.post(
            f"/api/v1/report-revisions/{rev2_id}/field-review",
            json={"track": "safety", "verdict": "modify", "final_grade": "Bsu", "reason": "现场复核确认为 Bsu"},
        )
        assert fr_test2.status_code == 201, fr_test2.text
        assert fr_test2.json()["case_status"] == "exported"
        assert fr_test2.json()["review_status"] == "unreviewed"

        # Switch to FIELD_REVIEW_KIND=real -> old revision rev1 does NOT advance status;
        # latest exported revision rev2 advances exported -> field_reviewed only after ALL tracks reviewed!
        reset_runtime_caches(
            DATABASE_URL=url,
            REPORT_OUTPUT_DIR=str(out_dir),
            WAVE04_PROTOTYPE_ENABLED="true",
            FIELD_REVIEW_WRITE_ENABLED="true",
            FIELD_REVIEW_KIND="real",
        )
        fr_old_rev = rev_client.post(
            f"/api/v1/report-revisions/{rev1_id}/field-review",
            json={"track": "repair_fund", "verdict": "agree"},
        )
        assert fr_old_rev.status_code == 201
        assert fr_old_rev.json()["case_status"] == "exported"

        fr_real1 = rev_client.post(
            f"/api/v1/report-revisions/{rev2_id}/field-review",
            json={"track": "repair_fund", "verdict": "agree"},
        )
        assert fr_real1.status_code == 201
        assert fr_real1.json()["derived_review_status"] == "partial_reviewed"
        assert fr_real1.json()["case_status"] == "exported"

        fr_real2 = rev_client.post(
            f"/api/v1/report-revisions/{rev2_id}/field-review",
            json={"track": "safety", "verdict": "agree"},
        )
        assert fr_real2.status_code == 201
        assert fr_real2.json()["derived_review_status"] == "field_reviewed"
        assert fr_real2.json()["case_status"] == "field_reviewed"
        assert fr_real2.json()["review_status"] == "unreviewed"

        # Original PDF SHA-256 and frozen report_json.review_status remain untouched
        rev2_detail = client_a.get(f"/api/v1/report-revisions/{rev2_id}").json()
        assert rev2_detail["review_status"] == "unreviewed"
        assert rev2_detail["derived_review_status"] == "field_reviewed"
        assert rev2_detail["report_json"]["review_status"] == "unreviewed"

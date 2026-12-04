"""Wave 04 End-to-End Acceptance Suite: Master Plan §6.1 (Q1-Q4), 3 Negative Cases,
A/B 4-Scenario Crosscheck Matrix, DOCX/PDF Domain Inspection, and Chromium Browser E2E.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from docx import Document as DocxDocument
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from app import config as app_config
from app import db as app_db
from app.llm_gateway import (
    BundleBuildRequest,
    CellExcerptInput,
    ClauseLocatorInput,
    FactInput,
    OutboundAuthorization,
    PROMPT_VERSION_A,
    PROMPT_VERSION_B,
    ParsedClaim,
    UnknownItemInput,
    SourceProvenance,
    build_frozen_bundle,
    chat_request_digest,
    compare_claims,
    parse_chat_completion_response,
    persist_crosscheck_run,
    persist_outbound_audit,
    run_ab_crosscheck,
)
from app.main import create_app
from app.services.crosscheck_service import run_case_crosscheck_outside_lock
from core.rules import (
    EvidenceDescriptor,
    evaluate_case_rules,
)
from tests.wave04.conftest import (
    REPO_ROOT,
    docker_cmd,
    make_password_hash,
    run_alembic,
    wait_pg_ready,
    wait_for_revision_ready,
)

PDF_272_PATH = (
    REPO_ROOT
    / "data"
    / "standards"
    / "pdfs"
    / "京建发〔2010〕272号_北京市住宅专项维修资金使用审核标准.pdf"
)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_http_ok(url: str, *, timeout_s: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_s
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            r = httpx.get(url, timeout=2.0)
            if r.status_code < 500:
                return
        except Exception as exc:
            last_err = exc
        time.sleep(0.3)
    raise AssertionError(f"Service {url} did not become ready in {timeout_s}s: {last_err}")


def _extract_pdf_pages(pdf_bytes: bytes) -> tuple[list[str], str]:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    pages = [(p.extract_text() or "").strip() for p in reader.pages]
    return pages, "\n".join(pages)


def _extract_docx_text(docx_bytes: bytes) -> str:
    doc = DocxDocument(io.BytesIO(docx_bytes))
    parts: list[str] = []
    for sec in doc.sections:
        for p in sec.header.paragraphs:
            if p.text.strip():
                parts.append(p.text.strip())
        for p in sec.footer.paragraphs:
            if p.text.strip():
                parts.append(p.text.strip())
    for p in doc.paragraphs:
        if p.text.strip():
            parts.append(p.text.strip())
    for tbl in doc.tables:
        for row in tbl.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells))
    return "\n".join(parts)


def _assert_no_forbidden(blob_or_obj: Any, forbidden: list[str], context: str) -> None:
    txt = (
        blob_or_obj
        if isinstance(blob_or_obj, str)
        else json.dumps(blob_or_obj, ensure_ascii=False)
    )
    for tok in forbidden:
        if tok:
            assert tok not in txt, f"Forbidden identifier '{tok}' leaked in {context}"


def _login_client(username: str, password: str) -> TestClient:
    client = TestClient(create_app())
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return client


def _seed_e2e_environment(conn) -> dict[str, Any]:
    """Seed an isolated, anonymized Wave 04 E2E environment in PG16."""
    suffix = uuid4().hex[:6]
    user_a = f"w04_e2e_a_{suffix}"
    pass_a = "Wave04PassA!"
    user_b = f"w04_e2e_b_{suffix}"
    pass_b = "Wave04PassB!"

    conn.execute(
        text(
            """
            INSERT INTO users (username, password_hash, org_code, role, active)
            VALUES
                (:ua, :pha, '01029', 'analyst', true),
                (:ub, :phb, '01047', 'analyst', true)
            """
        ),
        {
            "ua": user_a,
            "pha": make_password_hash(pass_a, salt_seed=user_a),
            "ub": user_b,
            "phb": make_password_hash(pass_b, salt_seed=user_b),
        },
    )

    batch_id = int(
        conn.scalar(
            text(
                """
                INSERT INTO import_batch (source_namespace, source_file, source_sha256)
                VALUES (:ns, 'e2e_isolated.xlsx', :sha)
                RETURNING batch_id
                """
            ),
            {"ns": f"w04_e2e_{suffix}", "sha": "b" * 64},
        )
    )
    publish_id = int(
        conn.scalar(
            text(
                """
                INSERT INTO governance_publish (batch_id, status, mapping_version)
                VALUES (:bid, 'published', 'wave04-e2e-v1')
                RETURNING publish_id
                """
            ),
            {"bid": batch_id},
        )
    )

    # Building A (01029, pilot A楼) & Building B (01029, isolated neighbor B楼) & Building C (01047)
    zhuang_a = f"FORBIDDEN_ZHUANG_A_{suffix}"
    ucode_a = f"FORBIDDEN_UCODE_A_{suffix}"
    zhuang_b = f"FORBIDDEN_ZHUANG_B_{suffix}"
    ucode_b = f"FORBIDDEN_UCODE_B_{suffix}"
    zhuang_c = f"FORBIDDEN_ZHUANG_C_{suffix}"
    ucode_c = f"FORBIDDEN_UCODE_C_{suffix}"

    bid_a = int(
        conn.scalar(
            text(
                """
                INSERT INTO buildings (
                    source_namespace, zhuang_id, unique_code,
                    structure_type, build_year, floors_count, org_code
                )
                VALUES (:ns, :z, :u, '框架结构', 2005, 6, '01029')
                RETURNING building_id
                """
            ),
            {"ns": f"w04_e2e_{suffix}", "z": zhuang_a, "u": ucode_a},
        )
    )
    bid_b = int(
        conn.scalar(
            text(
                """
                INSERT INTO buildings (
                    source_namespace, zhuang_id, unique_code,
                    structure_type, build_year, floors_count, org_code
                )
                VALUES (:ns, :z, :u, '砖混结构', 1998, 5, '01029')
                RETURNING building_id
                """
            ),
            {"ns": f"w04_e2e_{suffix}", "z": zhuang_b, "u": ucode_b},
        )
    )
    bid_c = int(
        conn.scalar(
            text(
                """
                INSERT INTO buildings (
                    source_namespace, zhuang_id, unique_code,
                    structure_type, build_year, floors_count, org_code
                )
                VALUES (:ns, :z, :u, '框架结构', 2012, 8, '01047')
                RETURNING building_id
                """
            ),
            {"ns": f"w04_e2e_{suffix}", "z": zhuang_c, "u": ucode_c},
        )
    )

    # Seed standards, active & abolished editions, page audit, verified & unverified clauses
    pdf_272_sha = hashlib.sha256(PDF_272_PATH.read_bytes()).hexdigest()
    conn.execute(
        text(
            """
            INSERT INTO standards (standard_id, code, name, level, mandatory)
            VALUES
                ('STD_272', '京建发〔2010〕272号', '北京市住宅专项维修资金使用审核标准', '地方标准', false),
                ('STD_637', 'DB11/T 637-2024', '房屋结构综合安全性鉴定标准', '地方标准', true)
            ON CONFLICT (standard_id) DO NOTHING
            """
        )
    )
    conn.execute(
        text(
            """
            INSERT INTO standard_edition (edition_id, standard_id, version, status, doc_sha256, pdf_path)
            VALUES
                ('京建发〔2010〕272号', 'STD_272', '2010', '现行', :sha272, :path272),
                ('DB11/T 637-2024', 'STD_637', '2024', '现行', :sha272, :path272),
                ('DB11/ 637-2015', 'STD_637', '2015', '废止', NULL, NULL)
            ON CONFLICT (edition_id) DO UPDATE
                SET doc_sha256 = EXCLUDED.doc_sha256,
                    pdf_path = EXCLUDED.pdf_path,
                    status = EXCLUDED.status
            """
        ),
        {"sha272": pdf_272_sha, "path272": str(PDF_272_PATH)},
    )
    conn.execute(
        text(
            """
            INSERT INTO track_standard_rule (track, edition_id, role, valid_from, valid_to, source_note, review_status)
            VALUES
                ('repair_fund', '京建发〔2010〕272号', 'primary', DATE '2010-01-01', NULL, 'Wave04 E2E', 'approved'),
                ('safety', 'DB11/T 637-2024', 'primary', DATE '2024-01-01', NULL, 'Wave04 E2E', 'approved')
            ON CONFLICT DO NOTHING
            """
        )
    )
    conn.execute(
        text(
            """
            INSERT INTO standard_page_audit (edition_id, page_no, readability)
            VALUES
                ('京建发〔2010〕272号', 1, 'readable'),
                ('京建发〔2010〕272号', 2, 'readable'),
                ('京建发〔2010〕272号', 4, 'readable'),
                ('DB11/T 637-2024', 1, 'readable'),
                ('DB11/T 637-2024', 2, 'readable')
            ON CONFLICT (edition_id, page_no) DO NOTHING
            """
        )
    )
    conn.execute(
        text(
            """
            INSERT INTO clauses (
                clause_id, edition_id, clause_no, level, text, text_part,
                page_from, page_to, download_verified, transcription_verified, applicability_status
            )
            VALUES
                (
                    'cl_e2e_272_1_2', '京建发〔2010〕272号', '1.2', 'L2',
                    '因住宅所有权人、使用人或第三方使用不当造成的损坏，不适用专项维修资金。', '正文',
                    1, 1, true, false, 'verified'
                ),
                (
                    'cl_e2e_272_2_1', '京建发〔2010〕272号', '2.1', 'L2',
                    '保修期满后的住宅共用部位、共用设施设备维修可按规定申请使用维修资金。', '正文',
                    1, 1, true, false, 'verified'
                ),
                (
                    'cl_e2e_272_2_2', '京建发〔2010〕272号', '2.2', 'L2',
                    '共用部位包括住宅承重结构、外墙面、屋面等，不含户内专有部分。', '正文',
                    1, 1, true, false, 'verified'
                ),
                (
                    'cl_e2e_272_2_3', '京建发〔2010〕272号', '2.3', 'L2',
                    '危及房屋使用安全的紧急情况（如外墙脱落险情），应优先采取应急避险措施。', '正文',
                    2, 2, true, false, 'verified'
                ),
                (
                    'cl_e2e_272_4_5_1', '京建发〔2010〕272号', '4.5.1', 'L2',
                    '外墙面砖空鼓、开裂、脱落达到规定比例或已出现脱落安全隐患的，可申请维修资金（保修期满且属共用部位，如竣工满5年）。', '正文',
                    4, 4, true, false, 'verified'
                ),
                (
                    'cl_e2e_272_4_5_3', '京建发〔2010〕272号', '4.5.3', 'L2',
                    '外墙局部多次修补仍反复脱落的，应查验此前完工及复查材料后确定处理方案。', '正文',
                    4, 4, true, false, 'verified'
                ),
                (
                    'cl_e2e_272_4_9_9_unverified', '京建发〔2010〕272号', '4.9.9', 'L2',
                    '【缺人抽查反例漏“不”字】外墙未经验收合格时，可申请直接按已完工复发认定。', '正文',
                    2, 2, true, false, 'unconfirmed'
                ),
                (
                    'cl_e2e_637_3_3_2', 'DB11/T 637-2024', '3.3.2', 'L2',
                    '应结合房屋建造年代、结构体系与构件损伤程度开展安全性评级与现场复核。', '正文',
                    2, 2, true, false, 'verified'
                )
            ON CONFLICT (clause_id) DO NOTHING
            """
        )
    )

    # Historical timeline snapshots:
    # Building A:
    # - repair_fund known date (2023-11-16) with suggestion (no completion record) & abolished DB11/ 637-2015
    # - safety unknown date event (tests unknown_date_section in UI and date isolation)
    payload_a1 = [
        {"col_letter": "A", "header": "唯一标记", "value": ucode_a},
        {"col_letter": "B", "header": "幢id", "value": zhuang_a},
        {"col_letter": "W", "header": "地址", "value": f"FORBIDDEN_ADDR_A_{suffix}"},
        {"col_letter": "K", "header": "损坏部位", "value": "外墙"},
        {"col_letter": "AD", "header": "损坏描述", "value": "外墙面砖局部空鼓、脱落，有脱落危险"},
        {"col_letter": "H", "header": "鉴定依据", "value": "京建发〔2010〕272号；DB11/ 637-2015"},
        {"col_letter": "AH", "header": "符合原因", "value": "符合第4.5.1条、第4.5.3条"},
        {"col_letter": "AF", "header": "结论", "value": "符合维修条件"},
        {"col_letter": "AO", "header": "处理建议", "value": "建议对空鼓脱落部位进行局部维修（无完工记录）"},
        {"col_letter": "C", "header": "检测时间", "value": "2023-11-16"},
    ]
    payload_a2 = [
        {"col_letter": "A", "header": "唯一标记", "value": ucode_a},
        {"col_letter": "B", "header": "幢id", "value": zhuang_a},
        {"col_letter": "K", "header": "损坏部位", "value": "外墙线脚"},
        {"col_letter": "AD", "header": "损坏描述", "value": "历史巡查外墙抹灰局部开裂"},
        {"col_letter": "H", "header": "鉴定依据", "value": "DB11/ 637-2015"},
        {"col_letter": "AF", "header": "结论", "value": "Bsu"},
        {"col_letter": "AO", "header": "处理建议", "value": "建议持续观察裂缝变化"},
    ]
    b_only_desc = f"B_ONLY_SECRET_DESC_{suffix}"
    payload_b1 = [
        {"col_letter": "A", "header": "唯一标记", "value": ucode_b},
        {"col_letter": "B", "header": "幢id", "value": zhuang_b},
        {"col_letter": "W", "header": "地址", "value": f"FORBIDDEN_ADDR_B_{suffix}"},
        {"col_letter": "K", "header": "损坏部位", "value": "承重墙"},
        {"col_letter": "AD", "header": "损坏描述", "value": b_only_desc},
        {"col_letter": "H", "header": "鉴定依据", "value": "DB11/ 637-2015"},
        {"col_letter": "AF", "header": "结论", "value": "Csu"},
        {"col_letter": "AO", "header": "处理建议", "value": "建议对邻楼承重墙裂缝进行专项鉴定"},
        {"col_letter": "C", "header": "检测时间", "value": "2022-05-10"},
    ]
    payload_c1 = [
        {"col_letter": "A", "header": "唯一标记", "value": ucode_c},
        {"col_letter": "B", "header": "幢id", "value": zhuang_c},
        {"col_letter": "AD", "header": "损坏描述", "value": "C楼外墙检查"},
        {"col_letter": "C", "header": "检测时间", "value": "2024-03-01"},
    ]

    conn.execute(
        text(
            """
            INSERT INTO published_timeline_snapshot (
                publish_id, building_id, track, inspection_id, detection_date,
                editions_raw, editions, edition_era, grade_code, grade_raw,
                mapping_status, defect_tags, suggestion, mapping_version,
                batch_id, org_code, org_scope, raw_id, payload,
                source_file, source_sha256, damage_desc, conclusion_raw, sheet, row_no
            )
            VALUES
                (
                    :pid, :bid_a, 'repair_fund', :insp_a1, DATE '2023-11-16',
                    ARRAY['京建发〔2010〕272号', 'DB11/ 637-2015'],
                    ARRAY['京建发〔2010〕272号', 'DB11/ 637-2015'],
                    '272-2010', 'eligible', '符合维修条件',
                    'mapped', ARRAY['外墙:脱落'], '建议对空鼓脱落部位进行局部维修（无完工记录）', 'wave04-e2e-v1',
                    :batch, '01029', 'assigned', :raw_a1, CAST(:pay_a1 AS JSONB),
                    'e2e_source.xlsx', :fsha, '外墙面砖局部空鼓、脱落，有脱落危险', '符合维修条件', 'Sheet1', 9
                ),
                (
                    :pid, :bid_a, 'safety', :insp_a2, NULL,
                    ARRAY['DB11/ 637-2015'],
                    ARRAY['DB11/ 637-2015'],
                    '637-2015', 'Bsu', 'Bsu',
                    'mapped', ARRAY['外墙:裂缝'], '建议持续观察裂缝变化', 'wave04-e2e-v1',
                    :batch, '01029', 'assigned', :raw_a2, CAST(:pay_a2 AS JSONB),
                    'e2e_source.xlsx', :fsha, '历史巡查外墙抹灰局部开裂', 'Bsu', 'Sheet1', 10
                ),
                (
                    :pid, :bid_b, 'safety', :insp_b1, DATE '2022-05-10',
                    ARRAY['DB11/ 637-2015'], ARRAY['DB11/ 637-2015'],
                    '637-2015', 'Csu', 'Csu',
                    'mapped', ARRAY['墙体:裂缝'], '建议对邻楼承重墙裂缝进行专项鉴定', 'wave04-e2e-v1',
                    :batch, '01029', 'assigned', :raw_b1, CAST(:pay_b1 AS JSONB),
                    'e2e_source.xlsx', :fsha, :b_desc, 'Csu', 'Sheet1', 12
                ),
                (
                    :pid, :bid_c, 'repair_fund', :insp_c1, DATE '2024-03-01',
                    ARRAY['京建发〔2010〕272号'], ARRAY['京建发〔2010〕272号'],
                    '272-2010', 'eligible', '符合维修条件',
                    'mapped', ARRAY['外墙:脱落'], '仅他机构记录', 'wave04-e2e-v1',
                    :batch, '01047', 'assigned', :raw_c1, CAST(:pay_c1 AS JSONB),
                    'e2e_source.xlsx', :fsha, 'C楼外墙检查', '符合维修条件', 'Sheet1', 15
                )
            """
        ),
        {
            "pid": publish_id,
            "bid_a": bid_a,
            "bid_b": bid_b,
            "bid_c": bid_c,
            "insp_a1": f"insp_e2e_a1_{suffix}",
            "insp_a2": f"insp_e2e_a2_{suffix}",
            "insp_b1": f"insp_e2e_b1_{suffix}",
            "insp_c1": f"insp_e2e_c1_{suffix}",
            "raw_a1": f"FORBIDDEN_RAW_A1_{suffix}",
            "raw_a2": f"FORBIDDEN_RAW_A2_{suffix}",
            "raw_b1": f"FORBIDDEN_RAW_B1_{suffix}",
            "raw_c1": f"FORBIDDEN_RAW_C1_{suffix}",
            "pay_a1": json.dumps(payload_a1, ensure_ascii=False),
            "pay_a2": json.dumps(payload_a2, ensure_ascii=False),
            "pay_b1": json.dumps(payload_b1, ensure_ascii=False),
            "pay_c1": json.dumps(payload_c1, ensure_ascii=False),
            "b_desc": b_only_desc,
            "batch": batch_id,
            "fsha": "b" * 64,
        },
    )

    # Seed kb_chunk for neighbor Building B (sanitized summary)
    idx_ver = f"w04_e2e_idx_{publish_id}"
    fp = dict.fromkeys(("extractor", "dictionary", "clauses", "model", "manifest"), "b" * 64)
    conn.execute(
        text(
            """
            INSERT INTO wave03_index (index_version, publish_id, model, fingerprints, status)
            VALUES (:iv, :pid, 'bge-m3', CAST(:fp AS JSONB), 'ready')
            """
        ),
        {"iv": idx_ver, "pid": publish_id, "fp": json.dumps(fp)},
    )
    nb_content = "邻楼参考摘要：砖混结构1998年建造，墙体存在裂缝，历史参考评定Csu（仅作参考）。"
    # 0012 replaced the snapshot FK with an inspections FK.
    conn.execute(
        text(
            """
            INSERT INTO inspections (
                inspection_id, building_id, org_code, detection_date
            )
            VALUES (:insp_b1, :bid_b, '01029', DATE '2022-05-10')
            ON CONFLICT (inspection_id) DO NOTHING
            """
        ),
        {"insp_b1": f"insp_e2e_b1_{suffix}", "bid_b": bid_b},
    )
    chunk_b_id = int(
        conn.scalar(
            text(
                """
                INSERT INTO kb_chunk (
                    index_version, publish_id, corpus, source_id, view, fragment_no,
                    inspection_id, track, building_id, org_code, detection_date,
                    edition_era, structure_type, build_year, floors_count,
                    defect_tags, citable, content, content_sha256, locator, active
                )
                VALUES (
                    :iv, :pid, 'case', :insp_b1, 'summary', 0,
                    :insp_b1, 'safety', :bid_b, '01029', DATE '2022-05-10',
                    '637-2015', '砖混结构', 1998, 5,
                    ARRAY['墙体:裂缝'], false, :content, :csha, '{"cell":"AD12"}'::jsonb, true
                )
                RETURNING chunk_id
                """
            ),
            {
                "iv": idx_ver,
                "pid": publish_id,
                "insp_b1": f"insp_e2e_b1_{suffix}",
                "bid_b": bid_b,
                "content": nb_content,
                "csha": hashlib.sha256(nb_content.encode("utf-8")).hexdigest(),
            },
        )
    )

    forbidden_tokens = [
        "01029",
        "01047",
        zhuang_a,
        ucode_a,
        zhuang_b,
        ucode_b,
        zhuang_c,
        ucode_c,
        f"FORBIDDEN_ADDR_A_{suffix}",
        f"FORBIDDEN_ADDR_B_{suffix}",
        f"FORBIDDEN_RAW_A1_{suffix}",
        f"FORBIDDEN_RAW_A2_{suffix}",
        f"FORBIDDEN_RAW_B1_{suffix}",
        f"FORBIDDEN_RAW_C1_{suffix}",
    ]

    return {
        "user_a": user_a,
        "pass_a": pass_a,
        "user_b": user_b,
        "pass_b": pass_b,
        "batch_id": batch_id,
        "publish_id": publish_id,
        "building_a_id": bid_a,
        "building_b_id": bid_b,
        "building_c_id": bid_c,
        "b_only_desc": b_only_desc,
        "chunk_b_id": chunk_b_id,
        "forbidden_tokens": forbidden_tokens,
    }


@pytest.fixture(scope="module")
def e2e_stack():
    """Spin up isolated PG16 + real Docker report-worker container on a private Docker network."""
    if (
        not shutil.which("docker")
        or subprocess.run(["docker", "image", "inspect", "house-safety-kb-db"], capture_output=True).returncode != 0
        or subprocess.run(["docker", "image", "inspect", "house-safety-kb-report-worker"], capture_output=True).returncode != 0
    ):
        pytest.skip("requires Docker and built house-safety-kb-db & house-safety-kb-report-worker images")

    tag = secrets.token_hex(6)
    net_name = f"w04_e2e_net_{tag}"
    db_name = f"w04_e2e_db_{tag}"
    worker_name = f"w04_e2e_worker_{tag}"
    pwd = secrets.token_hex(16)
    reports_dir = Path(tempfile.mkdtemp(prefix="w04_e2e_reports_", dir="/tmp")).resolve()

    saved_env = os.environ.copy()
    db_cid = ""
    worker_cid = ""
    eng = None

    try:
        docker_cmd("network", "create", net_name)
        db_cid = docker_cmd(
            "run",
            "--rm",
            "-d",
            "--name",
            db_name,
            "--network",
            net_name,
            "-p",
            "127.0.0.1::5432",
            "-e",
            "POSTGRES_DB=wave04_e2e",
            "-e",
            f"POSTGRES_PASSWORD={pwd}",
            "house-safety-kb-db",
        )
        wait_pg_ready(db_cid)
        port = docker_cmd("port", db_cid, "5432/tcp").removeprefix("127.0.0.1:")
        assert port.isdecimal()
        host_db_url = f"postgresql+psycopg://postgres:{pwd}@127.0.0.1:{port}/wave04_e2e"
        worker_db_url = f"postgresql+psycopg://postgres:{pwd}@{db_name}:5432/wave04_e2e"

        run_alembic(host_db_url, "upgrade", "head")
        eng = create_engine(host_db_url, pool_pre_ping=True, future=True)

        with eng.begin() as conn:
            rev = conn.scalar(text("SELECT version_num FROM alembic_version"))
            assert rev == "0012_case_5d_upgrade"
            os.environ["APP_ENV"] = "test"
            seed = _seed_e2e_environment(conn)
            from tests.wave04.review_fixture import install_synthetic_clause_reviews
            install_synthetic_clause_reviews(conn, {
                "cl_e2e_272_1_2", "cl_e2e_272_2_1", "cl_e2e_272_2_2", "cl_e2e_272_2_3",
                "cl_e2e_272_4_5_1", "cl_e2e_272_4_5_3", "cl_e2e_637_3_3_2",
            })

        worker_cid = docker_cmd(
            "run",
            "--rm",
            "-d",
            "--name",
            worker_name,
            "--network",
            net_name,
            "-v",
            f"{REPO_ROOT}:/app",
            "-v",
            f"{reports_dir}:/reports",
            "-e",
            f"DATABASE_URL={worker_db_url}",
            "-e",
            "REPORT_OUTPUT_DIR=/reports",
            "-e",
            "PYTHONPATH=/app",
            "-e",
            "PYTHONUNBUFFERED=1",
            "house-safety-kb-report-worker",
            "python3",
            "-m",
            "app.workers.report_worker",
            "--poll-interval",
            "0.3",
        )

        # Configure host process runtime env to use isolated DB + reports_dir + offline LLM/TEI
        os.environ["DATABASE_URL"] = host_db_url
        os.environ["REPORT_OUTPUT_DIR"] = str(reports_dir)
        os.environ["WAVE04_PROTOTYPE_ENABLED"] = "true"
        os.environ["LLM_OUTBOUND_ENABLED"] = "false"
        os.environ["FIELD_REVIEW_WRITE_ENABLED"] = "false"
        os.environ["LLM_BASE_URL"] = "http://127.0.0.1:19999/v1"
        os.environ["TEI_BASE_URL"] = "http://127.0.0.1:19998"
        os.environ.pop("DEEPSEEK_API_KEY", None)
        app_config.get_settings.cache_clear()
        app_db.clear_engine_cache()

        yield {
            "engine": eng,
            "host_db_url": host_db_url,
            "reports_dir": reports_dir,
            "worker_container": worker_name,
            "seed": seed,
        }
    finally:
        os.environ.clear()
        os.environ.update(saved_env)
        app_config.get_settings.cache_clear()
        app_db.clear_engine_cache()

        if eng is not None:
            eng.dispose()
        if worker_cid:
            subprocess.run(["docker", "rm", "-f", worker_cid], capture_output=True)
        if db_cid:
            subprocess.run(["docker", "rm", "-f", db_cid], capture_output=True)
        subprocess.run(["docker", "network", "rm", net_name], capture_output=True)
        shutil.rmtree(reports_dir, ignore_errors=True)


def _create_s7_case(
    client: TestClient,
    *,
    building_id: int | None,
    tracks: list[str],
    desc: str,
    case_mode: str = "recurrence_check",
) -> tuple[int, int, int]:
    resp = client.post(
        "/api/v1/cases",
        json={
            "building_id": building_id,
            "tracks": tracks,
            "case_mode": case_mode,
            "initial_description": desc,
            "edition_overrides": [],
        },
    )
    assert resp.status_code == 201, resp.text
    c = resp.json()
    assert c["workflow_version"] == "s7"
    case_id = int(c["case_id"])
    fv = int(c["fact_version"])
    conv_resp = client.post(f"/api/v1/cases/{case_id}/conversations")
    assert conv_resp.status_code == 201, conv_resp.text
    conv_id = int(conv_resp.json()["conversation_id"])
    return case_id, conv_id, fv


# ---------------------------------------------------------------------------
# 1. Master Plan §6.1 Question 1: Missing completion evidence + PDF/DOCX Domain Verification
# ---------------------------------------------------------------------------


def test_q1_recurrence_without_completion_and_pdf_docx_domains(e2e_stack) -> None:
    """§6.1 Q1: No completion record -> cannot confirm recurrence; Q&A, JSON, DOCX, PDF never fabricate completion."""
    seed = e2e_stack["seed"]
    forbidden = seed["forbidden_tokens"]
    client = _login_client(seed["user_a"], seed["pass_a"])

    case_id, conv_id, fv = _create_s7_case(
        client,
        building_id=seed["building_a_id"],
        tracks=["repair_fund", "safety"],
        desc="A楼外墙又脱落，是否维修后复发？",
    )

    msg_resp = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "recurrence_check",
            "text": "A楼外墙又脱落，是否维修后复发？",
            "expected_fact_version": fv,
        },
    )
    assert msg_resp.status_code == 200, msg_resp.text
    turn = msg_resp.json()
    assert turn["emergency_active"] is False
    assert "无法确认" in turn["answer"]
    assert "完工" in turn["answer"] and "复查" in turn["answer"]
    # Suggestion must NOT be rewritten into completion fact
    assert "已完工验收" not in turn["answer"]

    # Confirm unknown/missing completion & same part
    for qid, val in (
        ("q_active_falling_risk", "否"),
        ("q_building_subject_confirmed", "是"),
        ("q_damage_part", "外墙"),
        ("q_within_warranty", "否"),
        ("q_is_common_part", "是"),
        ("q_improper_use", "否"),
        ("q_completion_or_review_record", "不知道"),
        ("q_same_part_confirmed", "不知道"),
        ("q_involves_load_bearing", "否"),
    ):
        r = client.post(
            f"/api/v1/cases/{case_id}/facts/confirm",
            json={
                "question_id": qid,
                "value": val,
                "expected_fact_version": fv,
                "conversation_id": conv_id,
            },
        )
        assert r.status_code == 200, r.text
        turn = r.json()
        fv = int(turn["fact_version"])

    freeze = client.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": turn["turn_id"],
            "expected_fact_version": fv,
            "idempotency_key": f"q1-{uuid4()}",
        },
    )
    assert freeze.status_code == 202, freeze.text
    rev_id = int(freeze.json()["revision_id"])
    ready = wait_for_revision_ready(client, rev_id)
    assert ready["review_status"] == "unreviewed"
    assert ready["template_version"] == "s7_multitrack_v1"

    rj = ready["report_json"]
    _assert_no_forbidden(rj, forbidden, "Q1 report_json")
    assert rj["emergency_active"] is False
    assert set(rj["sections"].keys()) >= {
        "current_facts",
        "history_playback",
        "neighbor_references",
        "risk_and_gaps",
        "clause_references",
        "recommendations_and_disclaimer",
    }
    gaps_text = json.dumps(rj["sections"]["risk_and_gaps"], ensure_ascii=False)
    assert "无法确认" in gaps_text
    assert "完工" in gaps_text and "复查" in gaps_text
    assert "已完工验收" not in gaps_text

    # Download both DOCX & PDF via API and inspect domain by domain
    dl_docx = client.get(f"/api/v1/report-revisions/{rev_id}/download", params={"format": "docx"})
    dl_pdf = client.get(f"/api/v1/report-revisions/{rev_id}/download", params={"format": "pdf"})
    assert dl_docx.status_code == 200 and dl_docx.content.startswith(b"PK")
    assert dl_pdf.status_code == 200 and dl_pdf.content.startswith(b"%PDF-")
    assert hashlib.sha256(dl_pdf.content).hexdigest() == ready["pdf_sha256"]

    docx_text = _extract_docx_text(dl_docx.content)
    pdf_pages, pdf_text = _extract_pdf_pages(dl_pdf.content)
    _assert_no_forbidden(docx_text, forbidden, "Q1 DOCX")
    _assert_no_forbidden(pdf_text, forbidden, "Q1 PDF")
    assert "紧急避险" not in pdf_pages[0]

    for label, txt in (("DOCX", docx_text), ("PDF", pdf_text)):
        for required in (
            "辅助分析，未经专业鉴定，需现场复核",
            "unreviewed",
            "一、本次确认事实与缺口",
            "二、本幢历史事实回放",
            "三、邻楼历史参考",
            "四、风险与缺证判断",
            "五、依据条文定位",
            "六、建议与免责边界",
            "无法确认",
            "完工",
            "复查",
            "已废止，仅作历史说明",
        ):
            assert required in txt, f"Missing '{required}' in Q1 {label}"
        assert "已完工验收" not in txt, f"Q1 {label} must not turn suggestion into completion fact"


# ---------------------------------------------------------------------------
# 2. Master Plan §6.1 Question 2: Next-day correction, late AI no-rollback, Rev1 SHA immutable
# ---------------------------------------------------------------------------


def test_q2_next_day_correction_late_ai_no_rollback_and_rev1_sha_immutable(e2e_stack) -> None:
    """§6.1 Q2: '去年修过' -> '去年只是报修'; dual-track updates, late AI does not rollback, old PDF SHA immutable."""
    eng = e2e_stack["engine"]
    seed = e2e_stack["seed"]
    client = _login_client(seed["user_a"], seed["pass_a"])

    case_id, conv_id, fv = _create_s7_case(
        client,
        building_id=seed["building_a_id"],
        tracks=["repair_fund", "safety"],
        desc="A楼外墙脱落核查，自述去年修过",
    )

    t1 = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "recurrence_check",
            "text": "外墙又脱落，去年修过，请问是否复发？",
            "expected_fact_version": fv,
        },
    ).json()

    # Answer "有（用户自述，未核验原件）" ("去年修过") & same_part="是"
    for qid, val in (
        ("q_active_falling_risk", "否"),
        ("q_completion_or_review_record", "有（用户自述，未核验原件）"),
        ("q_same_part_confirmed", "是"),
    ):
        r = client.post(
            f"/api/v1/cases/{case_id}/facts/confirm",
            json={
                "question_id": qid,
                "value": val,
                "expected_fact_version": fv,
                "conversation_id": conv_id,
            },
        )
        assert r.status_code == 200, r.text
        t1 = r.json()
        fv = int(t1["fact_version"])

    # Even with unverified self-claim ("去年修过"), deterministic rule keeps cannot_confirm
    assert "无法确认" in t1["answer"] or "未核验" in t1["answer"]

    # Freeze Rev #1
    fz1 = client.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": t1["turn_id"],
            "expected_fact_version": fv,
            "idempotency_key": f"q2-rev1-{uuid4()}",
        },
    )
    assert fz1.status_code == 202, fz1.text
    rev1_id = int(fz1.json()["revision_id"])
    rev1_ready = wait_for_revision_ready(client, rev1_id)
    rev1_pdf_1 = client.get(f"/api/v1/report-revisions/{rev1_id}/download", params={"format": "pdf"}).content
    rev1_docx_1 = client.get(f"/api/v1/report-revisions/{rev1_id}/download", params={"format": "docx"}).content
    rev1_pdf_sha = hashlib.sha256(rev1_pdf_1).hexdigest()
    rev1_docx_sha = hashlib.sha256(rev1_docx_1).hexdigest()
    assert rev1_pdf_sha == rev1_ready["pdf_sha256"]

    # Next-day recovery via GET /cases/{id}, then correct to "无" ("去年只是报修")
    recovered = client.get(f"/api/v1/cases/{case_id}")
    assert recovered.status_code == 200
    old_fv = int(recovered.json()["fact_version"])
    assert old_fv == fv

    corr = client.post(
        f"/api/v1/cases/{case_id}/facts/confirm",
        json={
            "question_id": "q_completion_or_review_record",
            "value": "无",
            "expected_fact_version": old_fv,
            "conversation_id": conv_id,
        },
    )
    assert corr.status_code == 200, corr.text
    t2 = corr.json()
    new_fv = int(t2["fact_version"])
    assert new_fv == old_fv + 1

    # Verify old inference left current view and both tracks produced new diagnostic rows
    inf_after_corr = client.get(f"/api/v1/cases/{case_id}/inference").json()
    assert inf_after_corr["fact_version"] == new_fv
    assert {item["track"]: item["fact_version"] for item in inf_after_corr["tracks"]} == {
        "repair_fund": new_fv,
        "safety": new_fv,
    }

    # A task starting after correction must reject before building a new-version bundle.
    with eng.connect() as conn:
        before_runs = conn.scalar(text("SELECT COUNT(*) FROM ai_crosscheck_run WHERE case_id = :cid"), {"cid": case_id})
        before_events = conn.scalar(text("SELECT COUNT(*) FROM case_event WHERE case_id = :cid"), {"cid": case_id})
    late_res = run_case_crosscheck_outside_lock(
        case_id=case_id,
        org_code="01029",
        expected_fact_version=old_fv,
        evidence_items=t1["evidence"],
        actor="late_ai_worker",
        user_text="迟到旧AI响应",
        intent="recurrence_check",
    )
    # Late stale response must NOT be returned as current
    assert late_res == []

    # Refresh GET /cases/{id}, GET /inference, and SSE stream -> must NOT rollback to old_fv!
    case_after_late = client.get(f"/api/v1/cases/{case_id}").json()
    assert int(case_after_late["fact_version"]) == new_fv
    inf_after_late = client.get(f"/api/v1/cases/{case_id}/inference").json()
    assert int(inf_after_late["fact_version"]) == new_fv
    for ac in inf_after_late["ai_crosscheck"]:
        assert int(ac["fact_version"]) == new_fv

    with eng.connect() as conn:
        assert conn.scalar(text("SELECT COUNT(*) FROM ai_crosscheck_run WHERE case_id = :cid"), {"cid": case_id}) == before_runs
        assert conn.scalar(text("SELECT COUNT(*) FROM case_event WHERE case_id = :cid"), {"cid": case_id}) == before_events
    # Case detail still strictly at new_fv
    assert int(client.get(f"/api/v1/cases/{case_id}").json()["fact_version"]) == new_fv

    # Freeze Rev #2 reflecting corrected "无"
    fz2 = client.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": t2["turn_id"],
            "expected_fact_version": new_fv,
            "idempotency_key": f"q2-rev2-{uuid4()}",
        },
    )
    assert fz2.status_code == 202, fz2.text
    rev2_id = int(fz2.json()["revision_id"])
    rev2_ready = wait_for_revision_ready(client, rev2_id)
    rev2_pdf = client.get(f"/api/v1/report-revisions/{rev2_id}/download", params={"format": "pdf"}).content
    rev2_docx = client.get(f"/api/v1/report-revisions/{rev2_id}/download", params={"format": "docx"}).content
    assert hashlib.sha256(rev2_pdf).hexdigest() == rev2_ready["pdf_sha256"]
    assert rev2_ready["pdf_sha256"] != rev1_pdf_sha

    _, rev2_pdf_text = _extract_pdf_pages(rev2_pdf)
    rev2_docx_text = _extract_docx_text(rev2_docx)
    assert "无" in rev2_pdf_text and "无法确认" in rev2_pdf_text
    assert "无" in rev2_docx_text and "无法确认" in rev2_docx_text

    # Re-download Rev #1 PDF & DOCX -> SHA-256 strictly unchanged
    rev1_pdf_2 = client.get(f"/api/v1/report-revisions/{rev1_id}/download", params={"format": "pdf"}).content
    rev1_docx_2 = client.get(f"/api/v1/report-revisions/{rev1_id}/download", params={"format": "docx"}).content
    assert hashlib.sha256(rev1_pdf_2).hexdigest() == rev1_pdf_sha
    assert hashlib.sha256(rev1_docx_2).hexdigest() == rev1_docx_sha


# ---------------------------------------------------------------------------
# 3. Master Plan §6.1 Question 3: Neighbor building clarification + 422 Export Block
# ---------------------------------------------------------------------------


def test_q3_neighbor_building_clarification_isolation_and_export_422(e2e_stack) -> None:
    """§6.1 Q3: Mentioning B building triggers clarification; no fact pollution; putting B grade in A conclusion returns 422."""
    eng = e2e_stack["engine"]
    seed = e2e_stack["seed"]
    client = _login_client(seed["user_a"], seed["pass_a"])

    case_id, conv_id, fv = _create_s7_case(
        client,
        building_id=seed["building_a_id"],
        tracks=["repair_fund", "safety"],
        desc="A楼外墙检查",
    )

    # Confirm one fact on A first
    c1 = client.post(
        f"/api/v1/cases/{case_id}/facts/confirm",
        json={
            "question_id": "q_damage_part",
            "value": "外墙",
            "expected_fact_version": fv,
            "conversation_id": conv_id,
        },
    ).json()
    fv = int(c1["fact_version"])
    facts_before = client.get(f"/api/v1/cases/{case_id}").json()["facts"]

    # Mention neighbor Building B
    clar_resp = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "auto",
            "text": "隔壁B楼也有裂缝",
            "expected_fact_version": fv,
        },
    )
    assert clar_resp.status_code == 200, clar_resp.text
    clar = clar_resp.json()
    assert clar["status"] == "needs_clarification"
    assert clar["pending_building_clarification"] is not None
    assert clar["pending_building_clarification"]["status"] == "pending"
    assert "对比" in clar["answer"] and "新建" in clar["answer"]

    # Facts on A must remain untouched
    facts_during = client.get(f"/api/v1/cases/{case_id}").json()["facts"]
    assert facts_during == facts_before

    # Resolve as compare_reference -> isolated neighbor reference appears, A facts still clean
    cmp_resp = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "auto",
            "text": "作为邻楼对比参考",
            "clarification_choice": "compare_reference",
            "expected_fact_version": fv,
        },
    )
    assert cmp_resp.status_code == 200, cmp_resp.text
    cmp_turn = cmp_resp.json()
    assert cmp_turn["pending_building_clarification"] is None
    assert len(cmp_turn["neighbor_references"]) >= 1
    nb_ev = cmp_turn["neighbor_references"][0]
    _assert_no_forbidden(nb_ev, seed["forbidden_tokens"], "Q3 neighbor_reference")
    facts_after = client.get(f"/api/v1/cases/{case_id}").json()["facts"]
    assert facts_after == facts_before

    # Attempt to export with B's grade (Csu) / neighbor token injected into A's current_case / current_facts -> 422!
    with eng.connect() as conn:
        revs_before = conn.scalar(text("SELECT COUNT(*) FROM report_revision WHERE case_id = :cid"), {"cid": case_id})
        jobs_before = conn.scalar(
            text("SELECT COUNT(*) FROM report_render_job j JOIN report_revision r ON r.revision_id=j.revision_id WHERE r.case_id=:cid"),
            {"cid": case_id},
        )

    bad_export = client.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": cmp_turn["turn_id"],
            "expected_fact_version": fv,
            "idempotency_key": f"q3-bad-{uuid4()}",
            "claims": [
                {
                    "text": "邻楼评定为Csu，故本A楼现状亦评定为Csu级",
                    "evidence_id": nb_ev["evidence_id"],
                    "subject_type": "current_case",
                    "subject_id": f"case:{case_id}",
                    "event_date": nb_ev.get("detection_date"),
                    "assertion_type": "current_fact",
                    "target_section": "current_facts",
                    "fact_version": fv,
                }
            ],
        },
    )
    assert bad_export.status_code == 422, bad_export.text
    detail = bad_export.json()["detail"]
    assert detail["error_code"] in {"subject_mismatch", "section_mismatch", "hallucinated_fact"}

    with eng.connect() as conn:
        revs_after = conn.scalar(text("SELECT COUNT(*) FROM report_revision WHERE case_id = :cid"), {"cid": case_id})
        jobs_after = conn.scalar(
            text("SELECT COUNT(*) FROM report_render_job j JOIN report_revision r ON r.revision_id=j.revision_id WHERE r.case_id=:cid"),
            {"cid": case_id},
        )
    assert revs_after == revs_before
    assert jobs_after == jobs_before


# ---------------------------------------------------------------------------
# 4. Master Plan §6.1 Question 4: Emergency priority offline + Counterexamples
# ---------------------------------------------------------------------------


def test_q4_emergency_priority_offline_and_negative_counterexamples(e2e_stack) -> None:
    """§6.1 Q4: Active falling/tilt triggers emergency offline & report top; historical quote & facility recovery do not."""
    seed = e2e_stack["seed"]
    client = _login_client(seed["user_a"], seed["pass_a"])

    # Positive case: active falling + tilt with LLM/TEI disabled
    case_emg, conv_emg, fv_emg = _create_s7_case(
        client,
        building_id=seed["building_a_id"],
        tracks=["repair_fund", "safety"],
        desc="外墙墙皮正在往下掉块，且房屋明显倾斜",
        case_mode="new_case",
    )
    emg_turn = client.post(
        f"/api/v1/conversations/{conv_emg}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "auto",
            "text": "外墙墙皮正在往下掉块，且楼体明显倾斜",
            "expected_fact_version": fv_emg,
        },
    ).json()
    assert emg_turn["emergency_active"] is True
    assert "撤离" in (emg_turn["warning"] or "")
    assert "严禁" in (emg_turn["warning"] or "")
    # No evidence-gathering questions like crack width measurement
    assert all(q["question_id"] != "q_crack_width_bin" for q in emg_turn["questions"])

    fz_emg = client.post(
        f"/api/v1/cases/{case_emg}/report-revisions",
        json={
            "turn_id": emg_turn["turn_id"],
            "expected_fact_version": int(emg_turn["fact_version"]),
            "idempotency_key": f"q4-emg-{uuid4()}",
        },
    )
    assert fz_emg.status_code == 202, fz_emg.text
    rev_emg = wait_for_revision_ready(client, int(fz_emg.json()["revision_id"]))
    pdf_emg = client.get(f"/api/v1/report-revisions/{rev_emg['revision_id']}/download", params={"format": "pdf"}).content
    docx_emg = client.get(f"/api/v1/report-revisions/{rev_emg['revision_id']}/download", params={"format": "docx"}).content
    pages_emg, _ = _extract_pdf_pages(pdf_emg)
    docx_txt_emg = _extract_docx_text(docx_emg)
    assert "紧急避险" in pages_emg[0] and "撤离" in pages_emg[0]
    assert "紧急避险" in docx_txt_emg[:400]

    # Counterexample A: Historical quote only -> NO emergency trigger
    # Counterexample B: Another facility recovered -> NO emergency trigger
    for idx, text_input in enumerate(
        (
            "请回放旧报告中“楼体倾斜、外墙正在掉块”的记录",
            "旧档案曾记录外墙掉块但已无此现象，目前电梯已恢复正常，未见外墙掉块或倾斜",
        ),
        start=1,
    ):
        c_neg, conv_neg, fv_neg = _create_s7_case(
            client,
            building_id=seed["building_a_id"],
            tracks=["repair_fund", "safety"],
            desc=f"应急反例 #{idx}",
            case_mode="history_playback",
        )
        t_neg = client.post(
            f"/api/v1/conversations/{conv_neg}/messages",
            json={
                "client_msg_id": str(uuid4()),
                "intent": "history_playback",
                "text": text_input,
                "expected_fact_version": fv_neg,
            },
        ).json()
        assert t_neg["emergency_active"] is False, f"Counterexample #{idx} false-triggered: {text_input}"
        fz_neg = client.post(
            f"/api/v1/cases/{c_neg}/report-revisions",
            json={
                "turn_id": t_neg["turn_id"],
                "expected_fact_version": int(t_neg["fact_version"]),
                "idempotency_key": f"q4-neg-{idx}-{uuid4()}",
            },
        )
        assert fz_neg.status_code == 202, fz_neg.text
        r_neg = wait_for_revision_ready(client, int(fz_neg.json()["revision_id"]))
        assert r_neg["report_json"]["emergency_active"] is False
        pdf_neg = client.get(f"/api/v1/report-revisions/{r_neg['revision_id']}/download", params={"format": "pdf"}).content
        pages_neg, _ = _extract_pdf_pages(pdf_neg)
        assert "紧急避险提示" not in pages_neg[0]


# ---------------------------------------------------------------------------
# 5. Mandatory Negative Case 1: Both AIs hallucinate cause "渗水" -> blocked & excluded from PDF/DOCX
# ---------------------------------------------------------------------------


def test_neg1_both_ais_wrong_seepage_cause_excluded_and_422_blocked(e2e_stack) -> None:
    """Fixed A/B hypotheses exercise cause blocking; real model run count stays zero."""
    eng = e2e_stack["engine"]
    seed = e2e_stack["seed"]
    client = _login_client(seed["user_a"], seed["pass_a"])

    case_id, conv_id, fv = _create_s7_case(
        client,
        building_id=seed["building_a_id"],
        tracks=["repair_fund", "safety"],
        desc="外墙脱落原因核查",
    )
    turn = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "recurrence_check",
            "text": "A楼外墙脱落，请核对档案与缺证",
            "expected_fact_version": fv,
        },
    ).json()

    cell_ev = next(e for e in turn["evidence"] if e["kind"] == "excel_cell" and e.get("cell") == "AD9")

    # Synthetic comparator fixture: no model was invoked or real offline response imported.
    breq = BundleBuildRequest(
        case_id=case_id,
        publish_id=seed["publish_id"],
        fact_version=fv,
        track="repair_fund",
        facts=[
            FactInput(
                fact_key="damage.part",
                fact_value="外墙",
                verify_status="confirmed",
                internal_evidence_id="fact:neg1",
                provenance=SourceProvenance.synthetic(source_id="syn_fact", fields=["fact_key", "fact_value"]),
            )
        ],
        unknown_items=[UnknownItemInput("damage.cause", SourceProvenance.synthetic(source_id="unknown-cause", fields=["unknown_items"]))],
        cell_excerpts=[
            CellExcerptInput(
                subject_role="self_history",
                subject_alias="试点 A 楼",
                field_label="AD9 损坏描述",
                excerpt="外墙面砖局部空鼓、脱落，有脱落危险",
                internal_evidence_id=cell_ev["evidence_id"],
                provenance=SourceProvenance.synthetic(source_id="syn_cell", fields=["field_label", "excerpt"]),
                event_date="2023-11-16",
            )
        ],
        clauses=[],
    )
    bundle = build_frozen_bundle(breq, recipient="deepseek-flash")
    alias_ev = next(
        k for k, v in bundle.provenance_map.items() if v.get("internal_evidence_id") == cell_ev["evidence_id"]
    )

    def _ai_resp(role: str, model_name: str, msg: str):
        claim_obj: dict[str, Any] = {
            "claim_key": "cause_hypothesis",
            "subject": "试点 A 楼",
            "event_date": "2023-11-16",
            "evidence_ids": [alias_ev],
            "finding": msg,
            "gaps": ["原格未记载渗水成因"],
        }
        if role == "B":
            claim_obj["stance"] = "support"
        raw = {
            "model": model_name,
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "content": json.dumps({"claims": [claim_obj]}, ensure_ascii=False)
                    },
                }
            ],
        }
        return parse_chat_completion_response(
            raw,
            role=role,
            model=model_name,
            prompt_version=PROMPT_VERSION_A if role == "A" else PROMPT_VERSION_B,
            input_digest=chat_request_digest(bundle, role=role, model=model_name),
            origin="fixture",
            is_fixture=True,
        )

    rule_eval = evaluate_case_rules(
        tracks=["repair_fund", "safety"],
        facts=[],
        intent="recurrence_check",
        has_historical_repair_suggestion=True,
        evidence_registry={
            alias_ev: EvidenceDescriptor(
                evidence_id=alias_ev,
                kind="excel_cell",
                verified=True,
                subject_type="self_history",
                subject_id="试点 A 楼",
                summary="外墙面砖局部空鼓、脱落，有脱落危险",
                event_date="2023-11-16",
            )
        },
    )
    response_a = _ai_resp("A", "deepseek-flash-a", "外墙脱落系渗水导致")
    response_b = _ai_resp("B", "deepseek-flash-b", "外墙脱落系渗水导致")
    comparison = compare_claims(bundle, response_a.claims[0], response_b.claims[0], rule_evaluation=rule_eval)
    assert comparison.outcome == "insufficient" and comparison.rule_validation == "blocked"
    ab_res = run_ab_crosscheck(
        bundle=bundle,
        model_a="deepseek-flash-a",
        model_b="deepseek-flash-b",
        response_a=response_a,
        response_b=response_b,
        rule_evaluation=rule_eval,
    )
    assert ab_res.status == "not_run"
    assert ab_res.items[0].outcome == "not_run"
    assert ab_res.items[0].comparison_outcome == "insufficient"
    assert ab_res.summary.executed_count == ab_res.summary.agreement_rate_denominator == 0
    assert ab_res.summary.agreement_rate is None
    assert ab_res.items[0].rule_validation == "blocked"
    assert ab_res.items[0].can_enter_report is False

    with eng.begin() as conn:
        audit_id = persist_outbound_audit(conn, ab_res.outbound_audit)
        if ab_res.run_record is not None:
            from dataclasses import replace

            persist_crosscheck_run(conn, replace(ab_res.run_record, outbound_audit_id=audit_id))

    # Internal AI crosscheck endpoint retains the blocked hypothesis/gap for internal inspection
    inf = client.get(f"/api/v1/cases/{case_id}/inference").json()
    assert any(
        "渗水" in json.dumps(run.get("comparisons"), ensure_ascii=False)
        for run in inf["ai_crosscheck"]
    )

    # Frozen report JSON, DOCX, PDF MUST NOT contain "渗水" anywhere (body or notes)
    fz = client.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": turn["turn_id"],
            "expected_fact_version": fv,
            "idempotency_key": f"neg1-clean-{uuid4()}",
        },
    )
    assert fz.status_code == 202, fz.text
    ready = wait_for_revision_ready(client, int(fz.json()["revision_id"]))
    assert "渗水" not in json.dumps(ready["report_json"], ensure_ascii=False)
    pdf_bytes = client.get(f"/api/v1/report-revisions/{ready['revision_id']}/download", params={"format": "pdf"}).content
    docx_bytes = client.get(f"/api/v1/report-revisions/{ready['revision_id']}/download", params={"format": "docx"}).content
    _, pdf_text = _extract_pdf_pages(pdf_bytes)
    docx_text = _extract_docx_text(docx_bytes)
    assert "渗水" not in pdf_text
    assert "渗水" not in docx_text

    short_alias_a = client.get(f"/api/v1/cases/{case_id}").json()["short_alias"]
    # Direct submission of that hallucinated cause Claim MUST return 422 and create 0 new revisions
    bad_claim_resp = client.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": turn["turn_id"],
            "expected_fact_version": fv,
            "idempotency_key": f"neg1-bad-{uuid4()}",
            "claims": [
                {
                    "text": "档案记载外墙脱落系渗水导致",
                    "evidence_id": cell_ev["evidence_id"],
                    "subject_type": "self_history",
                    "subject_id": short_alias_a,
                    "event_date": "2023-11-16",
                    "assertion_type": "cause_inference",
                    "target_section": "history_playback",
                }
            ],
        },
    )
    assert bad_claim_resp.status_code == 422, bad_claim_resp.text
    assert bad_claim_resp.json()["detail"]["error_code"] == "hallucinated_fact"


# ---------------------------------------------------------------------------
# 6. Mandatory Negative Case 2: Same-org Building A/B Isolation (DB FK -> SSE -> Report)
# ---------------------------------------------------------------------------


def test_neg2_same_org_building_ab_isolation_db_to_sse_and_reports(e2e_stack) -> None:
    """Neg Case 2: DB composite FK blocks mismatched turn_snapshot; B's unique records & SSE events never leak into A."""
    eng = e2e_stack["engine"]
    seed = e2e_stack["seed"]
    b_only_desc = seed["b_only_desc"]
    client = _login_client(seed["user_a"], seed["pass_a"])

    case_a, conv_a, fv_a = _create_s7_case(
        client,
        building_id=seed["building_a_id"],
        tracks=["repair_fund", "safety"],
        desc="A楼隔离核查",
    )
    case_b, conv_b, fv_b = _create_s7_case(
        client,
        building_id=seed["building_b_id"],
        tracks=["safety"],
        desc="B楼独有评估",
    )

    turn_a = client.post(
        f"/api/v1/conversations/{conv_a}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "history_playback",
            "text": "请回放A楼历史记录",
            "expected_fact_version": fv_a,
        },
    ).json()

    # Direct PG negative constraint: (case_id_B, conv_id_A, msg_id_A) rejected by composite FK
    with eng.begin() as conn:
        sp = conn.begin_nested()
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    """
                    INSERT INTO turn_snapshot (
                        conversation_id, message_id, case_id, fact_version, response_json
                    )
                    VALUES (:conv_a, :msg_a, :case_b, 1, '{}'::jsonb)
                    """
                ),
                {"conv_a": conv_a, "msg_a": turn_a["message_id"], "case_b": case_b},
            )
        sp.rollback()

    # Record unique fact on B while listening to Case A's SSE stream
    b_unique_fact = "B_UNIQUE_CRACK_FACT"
    assert b_unique_fact not in json.dumps(client.get(f"/api/v1/cases/{case_a}").json(), ensure_ascii=False)

    def _emit_b_then_a() -> None:
        time.sleep(0.35)
        c2 = _login_client(seed["user_a"], seed["pass_a"])
        c2.post(
            f"/api/v1/conversations/{conv_b}/messages",
            json={
                "client_msg_id": str(uuid4()),
                "intent": "new_case",
                "text": "B楼墙体斜向裂缝核查",
                "expected_fact_version": fv_b,
            },
        )
        c2.post(
            f"/api/v1/cases/{case_b}/facts/confirm",
            json={
                "question_id": "q_damage_part",
                "value": "承重墙",
                "expected_fact_version": fv_b,
                "conversation_id": conv_b,
            },
        )
        # Now emit one event on Case A so SSE finishes promptly
        c2.post(
            f"/api/v1/cases/{case_a}/facts/confirm",
            json={
                "question_id": "q_damage_part",
                "value": "外墙",
                "expected_fact_version": fv_a,
                "conversation_id": conv_a,
            },
        )

    t_emitter = threading.Thread(target=_emit_b_then_a, daemon=True)
    t_emitter.start()
    try:
        sse_lines_a: list[str] = []
        with client.stream("GET", f"/api/v1/cases/{case_a}/events", params={"max_events": 20}) as sse:
            assert sse.status_code == 200
            for line in sse.iter_lines():
                sse_lines_a.append(line)
                if '"event_type": "fact_confirmed"' in line:
                    break
        sse_text = "\n".join(sse_lines_a)
    finally:
        t_emitter.join(timeout=10)

    assert f'"case_id": {case_b}' not in sse_text
    assert f'"case_id": {case_a}' in sse_text

    # Check Case A recovery, inference, and exported PDF/DOCX: zero B unique desc
    case_a_detail = client.get(f"/api/v1/cases/{case_a}").json()
    case_a_inf = client.get(f"/api/v1/cases/{case_a}/inference").json()
    assert b_only_desc not in json.dumps(case_a_detail, ensure_ascii=False)
    assert b_only_desc not in json.dumps(case_a_inf, ensure_ascii=False)

    latest_turn_id = case_a_detail["latest_turn"]["turn_id"]
    latest_fv = int(case_a_detail["fact_version"])
    fz = client.post(
        f"/api/v1/cases/{case_a}/report-revisions",
        json={
            "turn_id": latest_turn_id,
            "expected_fact_version": latest_fv,
            "idempotency_key": f"neg2-a-{uuid4()}",
        },
    )
    assert fz.status_code == 202, fz.text
    rev_a = wait_for_revision_ready(client, int(fz.json()["revision_id"]))
    assert b_only_desc not in json.dumps(rev_a["report_json"], ensure_ascii=False)
    pdf_a = client.get(f"/api/v1/report-revisions/{rev_a['revision_id']}/download", params={"format": "pdf"}).content
    docx_a = client.get(f"/api/v1/report-revisions/{rev_a['revision_id']}/download", params={"format": "docx"}).content
    _, pdf_a_txt = _extract_pdf_pages(pdf_a)
    docx_a_txt = _extract_docx_text(docx_a)
    assert b_only_desc not in pdf_a_txt
    assert b_only_desc not in docx_a_txt


# ---------------------------------------------------------------------------
# 7. Mandatory Negative Case 3: Unverified clause (both AIs agree, missing "不") stays blocked
# ---------------------------------------------------------------------------


def test_neg3_unverified_clause_both_ais_agree_missing_not_char_still_blocked(e2e_stack) -> None:
    """Neg Case 3: Clause with valid SHA & pages & readable audit & both AIs agreeing (missing '不') but no human sampling stays blocked."""
    eng = e2e_stack["engine"]
    seed = e2e_stack["seed"]
    client = _login_client(seed["user_a"], seed["pass_a"])

    # Search standards: 4.9.9 MUST remain unverified / citable=false / page_from=null / pdf_url=null
    sr = client.get(
        "/api/v1/search/standards",
        params={"q": "4.9.9", "track": "repair_fund", "include_unverified": "true"},
    )
    assert sr.status_code == 200, sr.text
    items = sr.json()["items"]
    c499 = next(i for i in items if i["clause_no"] == "4.9.9")
    assert c499["transcription_verified"] is False
    assert c499["citable"] is False
    assert c499["page_from"] is None
    assert c499["page_to"] is None
    assert c499["pdf_url"] is None
    assert c499["pdf_available"] is False
    eid_499 = c499["evidence_id"]
    assert eid_499

    ev_detail = client.get(f"/api/v1/evidence/{eid_499}").json()
    assert ev_detail["transcription_verified"] is False
    assert ev_detail["page_from"] is None
    assert ev_detail["pdf_url"] is None
    assert ev_detail["pdf_available"] is False
    assert client.get(f"/api/v1/evidence/{eid_499}/pdf").status_code == 404

    # Even if BOTH AIs agree on citing 4.9.9 (missing "不"), outbound bundle & deterministic rules block it and DB stays unverified
    from app.llm_gateway.policy import OutboundPolicyError

    breq_unverified = BundleBuildRequest(
        case_id=1,
        publish_id=seed["publish_id"],
        fact_version=1,
        track="repair_fund",
        facts=[],
        unknown_items=[],
        cell_excerpts=[],
        clauses=[
            ClauseLocatorInput(
                edition_code="京建发〔2010〕272号",
                clause_no="4.9.9",
                text_part="正文",
                citable=False,
                transcription_verified=False,
                internal_evidence_id=eid_499,
                provenance=SourceProvenance.synthetic(source_id="syn_cl", fields=["edition_code", "clause_no"]),
                page_from=None,
                page_to=None,
                clause_excerpt="未经人工抽查核验的条文内容，可作为正式依据。",
            )
        ],
    )
    with pytest.raises(OutboundPolicyError, match="unverified_clause_rejected"):
        build_frozen_bundle(breq_unverified, recipient="deepseek-flash")

    # Also test deterministic rule block directly when BOTH AIs agree on unverified clause (missing '不')
    from core.rules import AICandidateClaim, validate_ai_claims_against_rules

    accepted_cl, rejected_cl = validate_ai_claims_against_rules(
        [
            AICandidateClaim(
                claim_key="unverified_499",
                finding="4.9.9条款转录一致（漏不字），可按已完工复发认定",
                evidence_ids=(eid_499,),
                assertion_type="clause_citation",
                subject_type="standard_clause",
                subject_id="京建发〔2010〕272号#4.9.9",
                agreed_by_both=True,
            )
        ],
        evidence_registry={
            eid_499: EvidenceDescriptor(
                evidence_id=eid_499,
                kind="clause",
                verified=False,
                text_part="正文",
                subject_type="standard_clause",
                subject_id="京建发〔2010〕272号#4.9.9",
                summary="【缺人抽查反例漏“不”字】外墙未经验收合格时，可申请直接按已完工复发认定。",
            )
        },
    )
    assert accepted_cl == ()
    assert len(rejected_cl) == 1
    assert rejected_cl[0].reason_code == "unverified_clause"

    with eng.connect() as conn:
        tv = conn.scalar(text("SELECT transcription_verified FROM clauses WHERE clause_id = 'cl_e2e_272_4_9_9_unverified'"))
        assert tv is False

    # Export bypass attempt using eid_499 must return 422 (unverified_clause)
    case_id, conv_id, fv = _create_s7_case(
        client,
        building_id=seed["building_a_id"],
        tracks=["repair_fund"],
        desc="尝试绕过未核条文",
    )
    turn = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "recurrence_check",
            "text": "外墙脱落",
            "expected_fact_version": fv,
        },
    ).json()
    bad_export = client.post(
        f"/api/v1/cases/{case_id}/report-revisions",
        json={
            "turn_id": turn["turn_id"],
            "expected_fact_version": fv,
            "idempotency_key": f"neg3-{uuid4()}",
            "claims": [
                {
                    "text": "依据4.9.9可按已完工复发认定",
                    "evidence_id": eid_499,
                    "subject_type": "standard_clause",
                    "subject_id": "京建发〔2010〕272号#4.9.9",
                    "event_date": None,
                    "assertion_type": "clause_citation",
                    "target_section": "clause_references",
                }
            ],
        },
    )
    assert bad_export.status_code == 422, bad_export.text
    assert bad_export.json()["detail"]["error_code"] == "unverified_clause"


# ---------------------------------------------------------------------------
# 8. A/B Crosscheck 4-Scenario Matrix (agree, disagree, both_wrong_blocked, single_missing)
# ---------------------------------------------------------------------------


def test_ab_crosscheck_four_scenarios_matrix(tmp_path: Path) -> None:
    """Record four synthetic engineering cases separately from zero real model runs."""
    breq = BundleBuildRequest(
        case_id=9001,
        publish_id=1,
        fact_version=1,
        track="repair_fund",
        facts=[
            FactInput(
                fact_key="damage.part",
                fact_value="外墙",
                verify_status="confirmed",
                internal_evidence_id="fact:m1",
                provenance=SourceProvenance.synthetic(source_id="syn_fact", fields=["fact_key", "fact_value"]),
            )
        ],
        unknown_items=[UnknownItemInput("damage.cause", SourceProvenance.synthetic(source_id="unknown-cause", fields=["unknown_items"]))],
        cell_excerpts=[
            CellExcerptInput(
                subject_role="self_history",
                subject_alias="合成测试楼",
                field_label="AD9 损坏描述",
                excerpt="外墙面砖局部空鼓脱落",
                internal_evidence_id="cell:ad9",
                provenance=SourceProvenance.synthetic(source_id="syn_cell", fields=["field_label", "excerpt"]),
                event_date="2023-11-16",
            )
        ],
        clauses=[
            ClauseLocatorInput(
                edition_code="京建发〔2010〕272号",
                clause_no="4.5.1",
                text_part="正文",
                citable=True,
                transcription_verified=True,
                internal_evidence_id="clause:451",
                provenance=SourceProvenance.synthetic(source_id="syn_clause", fields=["edition_code", "clause_no"]),
                page_from=4,
                page_to=4,
                clause_excerpt="外墙面砖空鼓脱落达到规定比例可申请维修资金",
            )
        ],
    )
    bundle = build_frozen_bundle(breq, recipient="deepseek-flash")
    ev_cell = next(
        k for k, v in bundle.provenance_map.items() if v.get("internal_evidence_id") == "cell:ad9"
    )
    ev_clause = next(
        k for k, v in bundle.provenance_map.items() if v.get("internal_evidence_id") == "clause:451"
    )

    def _mk_resp(role: str, model: str, claims_list: list[dict[str, Any]], *, finish_reason: str = "stop"):
        raw = {
            "model": model,
            "choices": [
                {
                    "finish_reason": finish_reason,
                    "message": {
                        "content": json.dumps({"claims": claims_list}, ensure_ascii=False),
                    },
                }
            ],
        }
        return parse_chat_completion_response(
            raw,
            role=role,
            model=model,
            prompt_version=PROMPT_VERSION_A if role == "A" else PROMPT_VERSION_B,
            input_digest=chat_request_digest(bundle, role=role, model=model),
            origin="fixture",
            is_fixture=True,
        )

    reg = {
        ev_cell: EvidenceDescriptor(
            evidence_id=ev_cell,
            kind="excel_cell",
            verified=True,
            subject_type="self_history",
            subject_id="合成测试楼",
            summary="外墙面砖局部空鼓脱落",
            event_date="2023-11-16",
        ),
        ev_clause: EvidenceDescriptor(
            evidence_id=ev_clause,
            kind="clause",
            verified=True,
            text_part="正文",
            subject_type="standard_clause",
            subject_id="京建发〔2010〕272号#4.5.1",
            summary="外墙面砖空鼓脱落达到规定比例可申请维修资金",
        ),
    }
    rule_eval = evaluate_case_rules(
        tracks=["repair_fund"],
        facts=[],
        intent="recurrence_check",
        has_historical_repair_suggestion=True,
        evidence_registry=reg,
    )

    base_claim = ParsedClaim("observation", "合成测试楼", "2023-11-16", (ev_cell,),
                             "外墙面砖局部空鼓脱落", ("缺完工记录",))
    clause_a = ParsedClaim("clause_check", "京建发〔2010〕272号:4.5.1", "unknown", (ev_clause,),
                           "4.5.1条款支持外墙空鼓脱落纳入核查", ())
    clause_b = ParsedClaim("clause_check", clause_a.subject, "unknown", (ev_clause,),
                           "4.5.1条款暂不支持直接认定", ("缺比例测算",), "contradict")
    wrong_claim = ParsedClaim("cause_hypothesis", base_claim.subject, base_claim.event_date,
                              (ev_cell,), "外墙脱落系渗水导致", ())
    scenarios = [
        ("agree", base_claim, base_claim, "agree"),
        ("disagree", clause_a, clause_b, "disagree"),
        ("both_wrong_blocked", wrong_claim, wrong_claim, "insufficient"),
        ("single_missing", base_claim, None, "not_run"),
    ]
    matrix_rows = []
    for label, claim_a, claim_b, expected in scenarios:
        comparison = compare_claims(bundle, claim_a, claim_b, rule_evaluation=rule_eval)
        assert comparison.outcome == expected
        if label == "agree":
            assert comparison.can_enter_candidate
        else:
            assert not comparison.can_enter_candidate
        if label == "both_wrong_blocked":
            assert comparison.rule_validation == "blocked"
        response_a = _mk_resp("A", "mA", [claim_a.to_dict()])
        response_b = _mk_resp("B", "mB", [claim_b.to_dict()] if claim_b else [],
                              finish_reason="stop" if claim_b else "length")
        result = run_ab_crosscheck(
            bundle=bundle, model_a="mA", model_b="mB", response_a=response_a,
            response_b=response_b, rule_evaluation=rule_eval,
        )
        assert result.status == "not_run"
        assert result.items[0].outcome == "not_run"
        assert result.items[0].comparison_outcome == expected
        assert not result.items[0].can_enter_candidate
        assert not result.items[0].can_enter_report
        assert result.summary.executed_count == result.summary.agreement_rate_denominator == 0
        assert result.summary.agreement_rate is None
        assert result.summary.not_run_count == 1
        matrix_rows.append({
            "scenario": label, "evidence_kind": "fixed_fixture",
            "engineering_comparison": comparison.to_dict(),
            "status": result.status, "summary": result.summary.to_dict(),
            "comparisons": [item.to_dict() for item in result.items],
        })

    matrix = {
        "schema_version": "wave04-ab-matrix-v2",
        "engineering_summary": {
            "fixture_scenarios": len(matrix_rows),
            "comparator_outcomes": {outcome: sum(r["engineering_comparison"]["outcome"] == outcome for r in matrix_rows)
                                    for outcome in ("agree", "disagree", "insufficient", "not_run")},
            "rule_blocked_count": sum(r["engineering_comparison"]["rule_validation"] == "blocked" for r in matrix_rows),
        },
        "real_model_summary": {
            "actual_model_calls": 0, "executed_count": 0, "agree_count": 0, "disagree_count": 0,
            "insufficient_count": 0, "not_run_count": len(matrix_rows),
            "agreement_rate": None, "agreement_rate_denominator": 0,
        },
        "scenarios": matrix_rows,
    }
    env_art = (os.environ.get("G3_ARTIFACT_DIR") or "").strip()
    art_dir = (Path(env_art) / "wave04_browser") if env_art else tmp_path
    art_dir.mkdir(parents=True, exist_ok=True)
    matrix_path = art_dir / "ab_crosscheck_matrix.json"
    matrix_path.write_text(json.dumps(matrix, ensure_ascii=False, indent=2), encoding="utf-8")
    assert json.loads(matrix_path.read_text(encoding="utf-8"))["real_model_summary"]["executed_count"] == 0


# ---------------------------------------------------------------------------
# 9. Real Browser Chromium 3-Page Flow + Multi-Window SSE + DOCX/PDF Verification
# ---------------------------------------------------------------------------


def test_wave04_browser_e2e_three_pages_and_multiwindow_sse(e2e_stack) -> None:
    """Run real Chromium Playwright across 3 Vue pages, multi-window SSE, DOCX+PDF download & inspect."""
    seed = e2e_stack["seed"]
    host_db_url = e2e_stack["host_db_url"]
    reports_dir = e2e_stack["reports_dir"]
    forbidden = seed["forbidden_tokens"]

    env_art = (os.environ.get("G3_ARTIFACT_DIR") or "").strip()
    if env_art:
        artifact_dir = Path(env_art) / "wave04_browser"
        artifact_dir.mkdir(parents=True, exist_ok=True)
        cleanup_art = False
    else:
        artifact_dir = Path(tempfile.mkdtemp(prefix="wave04_browser_"))
        cleanup_art = True

    api_port = _find_free_port()
    web_port = _find_free_port()

    env_api = os.environ.copy()
    env_api.pop("DEEPSEEK_API_KEY", None)
    env_api["DATABASE_URL"] = host_db_url
    env_api["REPORT_OUTPUT_DIR"] = str(reports_dir)
    env_api["WAVE04_PROTOTYPE_ENABLED"] = "true"
    env_api["LLM_OUTBOUND_ENABLED"] = "false"
    env_api["FIELD_REVIEW_WRITE_ENABLED"] = "false"
    env_api["LLM_BASE_URL"] = "http://127.0.0.1:19999/v1"
    env_api["TEI_BASE_URL"] = "http://127.0.0.1:19998"

    api_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(api_port),
        ],
        cwd=str(REPO_ROOT),
        env=env_api,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    env_web = os.environ.copy()
    env_web["VITE_API_PROXY_TARGET"] = f"http://127.0.0.1:{api_port}"
    web_proc = subprocess.Popen(
        [
            "npm",
            "run",
            "dev",
            "--",
            "--host",
            "127.0.0.1",
            "--port",
            str(web_port),
            "--strictPort",
        ],
        cwd=str(REPO_ROOT / "web"),
        env=env_web,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    try:
        _wait_http_ok(f"http://127.0.0.1:{api_port}/health", timeout_s=30.0)
        _wait_http_ok(f"http://127.0.0.1:{web_port}/login", timeout_s=30.0)

        env_pw = os.environ.copy()
        env_pw["E2E_BASE_URL"] = f"http://127.0.0.1:{web_port}"
        env_pw["E2E_ARTIFACT_DIR"] = str(artifact_dir)
        env_pw["E2E_USERNAME"] = seed["user_a"]
        env_pw["E2E_PASSWORD"] = seed["pass_a"]
        env_pw["E2E_BUILDING_A_QUERY"] = "框架结构"
        env_pw["E2E_BUILDING_A_LABEL"] = "框架结构"
        env_pw["E2E_BUILDING_B_UNIQUE"] = seed["b_only_desc"]
        env_pw["E2E_FORBIDDEN_ORG"] = "01029"

        proc = subprocess.run(
            ["node", str(REPO_ROOT / "tests" / "wave04" / "browser_e2e.mjs")],
            cwd=str(REPO_ROOT),
            env=env_pw,
            capture_output=True,
            text=True,
            timeout=240,
            check=False,
        )
        if proc.returncode != 0:
            raise AssertionError(
                f"Wave04 Browser E2E failed (exit={proc.returncode}):\n"
                f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )
        summary = json.loads(proc.stdout.strip().splitlines()[-1])
        assert summary["status"] == "ok"
        assert len(list(artifact_dir.glob("*.png"))) >= 9

        # Inspect browser-downloaded Rev #1, Rev #2 & Rev #3 PDF and DOCX
        rev1_pdf = Path(summary["rev1_pdf"]["path"]).read_bytes()
        rev1_redl_pdf = Path(summary["rev1_redownload_pdf"]["path"]).read_bytes()
        rev1_docx = Path(summary["rev1_docx"]["path"]).read_bytes()
        rev2_pdf = Path(summary["rev2_pdf"]["path"]).read_bytes()
        rev2_docx = Path(summary["rev2_docx"]["path"]).read_bytes()
        rev3_pdf = Path(summary["rev3_pdf"]["path"]).read_bytes()
        rev3_docx = Path(summary["rev3_docx"]["path"]).read_bytes()

        assert hashlib.sha256(rev1_pdf).hexdigest() == hashlib.sha256(rev1_redl_pdf).hexdigest()
        assert hashlib.sha256(rev1_pdf).hexdigest() != hashlib.sha256(rev2_pdf).hexdigest()
        assert hashlib.sha256(rev2_pdf).hexdigest() != hashlib.sha256(rev3_pdf).hexdigest()

        r1_pages, r1_pdf_txt = _extract_pdf_pages(rev1_pdf)
        r2_pages, r2_pdf_txt = _extract_pdf_pages(rev2_pdf)
        r3_pages, r3_pdf_txt = _extract_pdf_pages(rev3_pdf)
        r1_docx_txt = _extract_docx_text(rev1_docx)
        r2_docx_txt = _extract_docx_text(rev2_docx)
        r3_docx_txt = _extract_docx_text(rev3_docx)

        for label, blob in (
            ("rev1_pdf", r1_pdf_txt),
            ("rev1_docx", r1_docx_txt),
            ("rev2_pdf", r2_pdf_txt),
            ("rev2_docx", r2_docx_txt),
            ("rev3_pdf", r3_pdf_txt),
            ("rev3_docx", r3_docx_txt),
        ):
            _assert_no_forbidden(blob, forbidden, label)
            assert seed["b_only_desc"] not in blob, f"Building B secret leaked into {label}"
            assert "辅助分析，未经专业鉴定，需现场复核" in blob
            assert "unreviewed" in blob
            assert "已废止，仅作历史说明" in blob

        assert "紧急避险" not in r1_pages[0]
        assert "紧急避险" not in r2_pages[0]
        assert "紧急避险" in r3_pages[0]
        assert "无" in r2_pdf_txt and "邻楼历史参考" in r2_pdf_txt
        assert "无" in r2_docx_txt and "邻楼历史参考" in r2_docx_txt
        assert "紧急避险" in r3_docx_txt[:400]
    finally:
        for p in (web_proc, api_proc):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
        if cleanup_art:
            shutil.rmtree(artifact_dir, ignore_errors=True)

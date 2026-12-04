"""Shared isolated DB, app client, and synthetic data fixtures for Wave 04 verification."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, create_engine, text

from app import config as app_config
from app import db as app_db
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[2]
PBKDF2_ITERATIONS = 260_000


@pytest.fixture(autouse=True)
def explicit_test_environment(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    app_config.get_settings.cache_clear()
    yield
    app_config.get_settings.cache_clear()


def make_password_hash(password: str, *, salt_seed: str | None = None) -> str:
    """Create a PBKDF2-SHA256 hash compatible with app.services.auth."""
    seed = salt_seed or f"wave04-test:{uuid4().hex}"
    salt_hex = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]
    digest_hex = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt_hex),
        PBKDF2_ITERATIONS,
    ).hex()
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt_hex}${digest_hex}"


def docker_cmd(*args: str) -> str:
    """Run a docker CLI command and return stripped stdout."""
    return subprocess.check_output(["docker", *args], text=True).strip()


def wait_pg_ready(container_id: str) -> None:
    """Poll pg_isready inside an ephemeral container until accepting connections."""
    for _ in range(100):
        res = subprocess.run(
            ["docker", "exec", container_id, "pg_isready", "-h", "127.0.0.1"],
            capture_output=True,
        )
        if res.returncode == 0:
            return
        time.sleep(0.2)
    raise RuntimeError("Ephemeral PG16 container did not become ready in time")


def run_alembic(url: str, action: str, revision: str) -> subprocess.CompletedProcess[str]:
    """Execute alembic upgrade/downgrade against an explicit isolated DATABASE_URL."""
    return subprocess.run(
        [sys.executable, "-m", "alembic", action, revision],
        cwd=REPO_ROOT,
        env={**os.environ, "DATABASE_URL": url},
        capture_output=True,
        text=True,
        check=True,
    )


@pytest.fixture(scope="module")
def isolated_pg() -> Iterator[tuple[Engine, str]]:
    """Spin up an ephemeral PG16 container upgraded to the review migration."""
    if (
        not shutil.which("docker")
        or subprocess.run(
            ["docker", "image", "inspect", "house-safety-kb-db"],
            capture_output=True,
        ).returncode
        != 0
    ):
        pytest.skip("requires Docker and locally built house-safety-kb-db image")

    password = secrets.token_hex(16)
    cid = docker_cmd(
        "run",
        "--rm",
        "-d",
        "-p",
        "127.0.0.1::5432",
        "-e",
        "POSTGRES_DB=wave04_verify",
        "-e",
        f"POSTGRES_PASSWORD={password}",
        "house-safety-kb-db",
    )
    try:
        wait_pg_ready(cid)
        port = docker_cmd("port", cid, "5432/tcp").removeprefix("127.0.0.1:")
        assert port.isdecimal()
        url = f"postgresql+psycopg://postgres:{password}@127.0.0.1:{port}/wave04_verify"
        eng = create_engine(url, pool_pre_ping=True, future=True)
        try:
            run_alembic(url, "upgrade", "head")
            with eng.connect() as conn:
                rev = conn.scalar(text("SELECT version_num FROM alembic_version"))
                assert rev == "0012_case_5d_upgrade"
            yield eng, url
        finally:
            eng.dispose()
    finally:
        docker_cmd("rm", "-f", cid)


@pytest.fixture
def reset_runtime_caches(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., None]]:
    """Helper fixture to override env vars and cleanly restore Settings/Engine caches."""

    def _apply(**env_overrides: str | None) -> None:
        monkeypatch.setenv("APP_ENV", "test")
        for k, v in env_overrides.items():
            if v is None:
                monkeypatch.delenv(k, raising=False)
            else:
                monkeypatch.setenv(k, v)
        app_config.get_settings.cache_clear()
        app_db.clear_engine_cache()

    yield _apply
    monkeypatch.undo()
    app_config.get_settings.cache_clear()
    app_db.clear_engine_cache()


def login_test_client(username: str, password: str) -> TestClient:
    """Create a FastAPI TestClient authenticated via /api/v1/auth/login."""
    client = TestClient(create_app())
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return client


def get_s0_building_id(client: TestClient) -> int:
    """Resolve the org01029 S0 pilot building_id via GET /api/v1/buildings."""
    resp = client.get("/api/v1/buildings", params={"q": "A"})
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    s0_items = [b for b in items if b.get("is_s0_pilot")]
    assert len(s0_items) == 1, f"Expected 1 S0 pilot building, got {items}"
    return int(s0_items[0]["building_id"])


def seed_isolated_baseline(conn: Connection) -> dict[str, Any]:
    """Seed minimal users, publish snapshot, two buildings A/B, and standard clauses in isolated PG."""
    analyst_a = conn.scalar(
        text(
            """
            INSERT INTO users (username, password_hash, org_code, role, active)
            VALUES (:u, :ph, '01029', 'analyst', true)
            ON CONFLICT (username) DO UPDATE SET active = true
            RETURNING user_id
            """
        ),
        {"u": f"w04_a_{uuid4().hex[:6]}", "ph": make_password_hash("PassA123!")},
    )
    analyst_b = conn.scalar(
        text(
            """
            INSERT INTO users (username, password_hash, org_code, role, active)
            VALUES (:u, :ph, '01047', 'analyst', true)
            ON CONFLICT (username) DO UPDATE SET active = true
            RETURNING user_id
            """
        ),
        {"u": f"w04_b_{uuid4().hex[:6]}", "ph": make_password_hash("PassB123!")},
    )
    batch_id = conn.scalar(
        text(
            """
            INSERT INTO import_batch (source_namespace, source_file, source_sha256)
            VALUES (:ns, 'isolated.xlsx', :sha)
            RETURNING batch_id
            """
        ),
        {"ns": f"w04_{uuid4().hex[:8]}", "sha": "a" * 64},
    )
    publish_id = conn.scalar(
        text(
            """
            INSERT INTO governance_publish (batch_id, status, mapping_version)
            VALUES (:bid, 'published', 'w04-v1')
            RETURNING publish_id
            """
        ),
        {"bid": batch_id},
    )
    bid_a = conn.scalar(
        text(
            """
            INSERT INTO buildings (
                source_namespace, zhuang_id, unique_code,
                structure_type, build_year, floors_count, org_code
            )
            VALUES ('w04', :z, :u, '框架结构', 2005, 6, '01029')
            RETURNING building_id
            """
        ),
        {"z": f"Z_A_{uuid4().hex[:6]}", "u": f"U_A_{uuid4().hex[:6]}"},
    )
    bid_b = conn.scalar(
        text(
            """
            INSERT INTO buildings (
                source_namespace, zhuang_id, unique_code,
                structure_type, build_year, floors_count, org_code
            )
            VALUES ('w04', :z, :u, '砖混结构', 1998, 5, '01029')
            RETURNING building_id
            """
        ),
        {"z": f"Z_B_{uuid4().hex[:6]}", "u": f"U_B_{uuid4().hex[:6]}"},
    )
    return {
        "analyst_a_id": int(analyst_a),
        "analyst_b_id": int(analyst_b),
        "batch_id": int(batch_id),
        "publish_id": int(publish_id),
        "building_a_id": int(bid_a),
        "building_b_id": int(bid_b),
    }


@contextmanager
def temporary_test_user(
    engine: Engine,
    *,
    org_code: str,
    role: str = "reviewer",
    active: bool = True,
) -> Iterator[dict[str, Any]]:
    """Insert a temporary user for a test and delete it (plus dependent field_reviews) on exit."""
    username = f"w04_tmp_{role}_{uuid4().hex[:8]}"
    password = f"TmpPass_{uuid4().hex[:8]}!"
    ph = make_password_hash(password, salt_seed=f"tmp:{username}")
    with engine.begin() as conn:
        user_id = int(
            conn.scalar(
                text(
                    """
                    INSERT INTO users (username, password_hash, org_code, role, active)
                    VALUES (:u, :ph, :org, :role, :active)
                    RETURNING user_id
                    """
                ),
                {"u": username, "ph": ph, "org": org_code, "role": role, "active": active},
            )
        )
    try:
        yield {
            "user_id": user_id,
            "username": username,
            "password": password,
            "org_code": org_code,
            "role": role,
        }
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM field_review WHERE reviewer_user_id = :uid"),
                {"uid": user_id},
            )
            conn.execute(text("DELETE FROM users WHERE user_id = :uid"), {"uid": user_id})


def cleanup_cases(engine: Engine, case_ids: list[int]) -> None:
    """Clean up synthetic test cases and cascading child rows from the DB."""
    if not case_ids:
        return
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM report_revision WHERE case_id = ANY(:ids)"),
            {"ids": case_ids},
        )
        conn.execute(
            text("DELETE FROM turn_snapshot WHERE case_id = ANY(:ids)"),
            {"ids": case_ids},
        )
        conn.execute(
            text("DELETE FROM assessment_case WHERE case_id = ANY(:ids)"),
            {"ids": case_ids},
        )


def wait_for_revision_ready(
    client: TestClient,
    revision_id: int,
    *,
    timeout_s: float = 45.0,
) -> dict[str, Any]:
    """Poll GET /api/v1/report-revisions/{id} until job_status is ready."""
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
        time.sleep(0.4)
    raise AssertionError(f"Timed out waiting for revision {revision_id}: {last_payload}")


def sha256_bytes(data: bytes) -> str:
    """Compute SHA-256 hex digest of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def load_json_canonical(obj: Any) -> str:
    """Serialize JSON canonically for assertion diagnostics."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


PDF_272_PATH = (
    REPO_ROOT
    / "data"
    / "standards"
    / "pdfs"
    / "京建发〔2010〕272号_北京市住宅专项维修资金使用审核标准.pdf"
)


def seed_s7_environment(conn: Connection) -> dict[str, Any]:
    """Seed standards, clauses, timeline snapshots, neighbor kb_chunk, and users into isolated PG."""
    base = seed_isolated_baseline(conn)
    publish_id = base["publish_id"]
    batch_id = base["batch_id"]
    bid_a = base["building_a_id"]
    bid_b = base["building_b_id"]

    u_01029 = f"w04_s7_a_{uuid4().hex[:6]}"
    p_01029 = "S7Pass01029!"
    conn.execute(
        text(
            """
            INSERT INTO users (username, password_hash, org_code, role, active)
            VALUES (:u, :ph, '01029', 'analyst', true)
            """
        ),
        {"u": u_01029, "ph": make_password_hash(p_01029)},
    )
    u_01047 = f"w04_s7_b_{uuid4().hex[:6]}"
    p_01047 = "S7Pass01047!"
    conn.execute(
        text(
            """
            INSERT INTO users (username, password_hash, org_code, role, active)
            VALUES (:u, :ph, '01047', 'analyst', true)
            """
        ),
        {"u": u_01047, "ph": make_password_hash(p_01047)},
    )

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
                    pdf_path = EXCLUDED.pdf_path
            """
        ),
        {"sha272": pdf_272_sha, "path272": str(PDF_272_PATH)},
    )
    conn.execute(
        text(
            """
            INSERT INTO track_standard_rule (track, edition_id, role, valid_from, valid_to, source_note, review_status)
            VALUES
                ('repair_fund', '京建发〔2010〕272号', 'primary', DATE '2010-01-01', NULL, 'S7 test', 'approved'),
                ('safety', 'DB11/T 637-2024', 'primary', DATE '2024-01-01', NULL, 'S7 test', 'approved'),
                ('safety', 'DB11/ 637-2015', 'primary', DATE '2015-01-01', DATE '2024-01-01', 'S7 test', 'approved')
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
                ('京建发〔2010〕272号', 4, 'readable')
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
                    'cl_272_4_5_1', '京建发〔2010〕272号', '4.5.1', 'L2',
                    '外墙面砖空鼓、开裂、脱落达到规定比例的，可申请使用维修资金。', '正文',
                    4, 4, true, false, 'verified'
                ),
                (
                    'cl_272_unverified', '京建发〔2010〕272号', '4.9.9', 'L2',
                    '未经人工抽查核验的条文内容（不应返回页码与PDF）。', '正文',
                    2, 2, true, false, 'unconfirmed'
                ),
                (
                    'cl_272_expl', '京建发〔2010〕272号', '4.5.2', 'L2',
                    '此条为条文说明内容，不得作为报告正文依据。', '条文说明',
                    4, 4, true, false, 'verified'
                ),
                (
                    'cl_637_2015_old', 'DB11/ 637-2015', '5.1.1', 'L2',
                    '废止标准旧条文示例（已废止，仅作历史说明）。', '正文',
                    1, 1, false, false, 'unconfirmed'
                )
            ON CONFLICT (clause_id) DO NOTHING
            """
        )
    )

    from tests.wave04.review_fixture import install_synthetic_clause_reviews
    install_synthetic_clause_reviews(conn, {"cl_272_4_5_1"})

    payload_a = [
        {"col_letter": "A", "header": "唯一标记", "value": "FORBIDDEN_UCODE_A"},
        {"col_letter": "B", "header": "幢id", "value": "FORBIDDEN_ZHUANG_A"},
        {"col_letter": "W", "header": "地址", "value": "FORBIDDEN_ADDR_A"},
        {"col_letter": "K", "header": "损坏部位", "value": "外墙"},
        {"col_letter": "AD", "header": "损坏描述", "value": "A楼独有记录：外墙面砖局部空鼓脱落"},
        {"col_letter": "H", "header": "鉴定依据", "value": "京建发〔2010〕272号；DB11/ 637-2015"},
        {"col_letter": "AH", "header": "符合原因", "value": "符合第4.5.1条"},
        {"col_letter": "AF", "header": "结论", "value": "符合维修条件"},
        {"col_letter": "AO", "header": "处理建议", "value": "建议对空鼓脱落部位进行局部维修"},
        {"col_letter": "C", "header": "检测时间", "value": "2023-11-16"},
    ]
    payload_b = [
        {"col_letter": "A", "header": "唯一标记", "value": "FORBIDDEN_UCODE_B"},
        {"col_letter": "B", "header": "幢id", "value": "FORBIDDEN_ZHUANG_B"},
        {"col_letter": "K", "header": "损坏部位", "value": "承重墙"},
        {"col_letter": "AD", "header": "损坏描述", "value": "B楼独有记录：B楼山墙斜向裂缝"},
        {"col_letter": "H", "header": "鉴定依据", "value": "DB11/ 637-2015"},
        {"col_letter": "AF", "header": "结论", "value": "Csu"},
        {"col_letter": "C", "header": "检测时间", "value": "2022-05-10"},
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
                    :pid, :bid_a, 'repair_fund', :insp_a, DATE '2023-11-16',
                    ARRAY['京建发〔2010〕272号', 'DB11/ 637-2015'],
                    ARRAY['京建发〔2010〕272号', 'DB11/ 637-2015'],
                    '272-2010', 'eligible', '符合维修条件',
                    'mapped', ARRAY['外墙:脱落'], '建议对空鼓脱落部位进行局部维修', 'w04-v1',
                    :batch, '01029', 'assigned', :raw_a, CAST(:pay_a AS JSONB),
                    'private_source.xlsx', :fsha, 'A楼独有记录：外墙面砖局部空鼓脱落', '符合维修条件', 'Sheet1', 9
                ),
                (
                    :pid, :bid_b, 'safety', :insp_b, DATE '2022-05-10',
                    ARRAY['DB11/ 637-2015'], ARRAY['DB11/ 637-2015'],
                    '637-2015', 'Csu', 'Csu',
                    'mapped', ARRAY['墙体:开裂'], '建议对邻楼裂缝进行加固', 'w04-v1',
                    :batch, '01029', 'assigned', :raw_b, CAST(:pay_b AS JSONB),
                    'private_source.xlsx', :fsha, 'B楼独有记录：B楼山墙斜向裂缝', 'Csu', 'Sheet1', 12
                )
            """
        ),
        {
            "pid": publish_id,
            "bid_a": bid_a,
            "bid_b": bid_b,
            "insp_a": f"insp_a_{publish_id}",
            "insp_b": f"insp_b_{publish_id}",
            "raw_a": f"FORBIDDEN_RAW_A_{publish_id}",
            "raw_b": f"FORBIDDEN_RAW_B_{publish_id}",
            "batch": batch_id,
            "pay_a": json.dumps(payload_a, ensure_ascii=False),
            "pay_b": json.dumps(payload_b, ensure_ascii=False),
            "fsha": "a" * 64,
        },
    )

    idx_ver = f"w04_idx_{publish_id}"
    fp = dict.fromkeys(("extractor", "dictionary", "clauses", "model", "manifest"), "a" * 64)
    conn.execute(
        text(
            """
            INSERT INTO wave03_index (index_version, publish_id, model, fingerprints, status)
            VALUES (:iv, :pid, 'bge-m3', CAST(:fp AS JSONB), 'ready')
            """
        ),
        {"iv": idx_ver, "pid": publish_id, "fp": json.dumps(fp)},
    )
    neighbor_content = "邻楼案例摘要：砖混结构1998年建造，外墙面砖空鼓开裂，历史评定参考。"
    neighbor_sha = hashlib.sha256(neighbor_content.encode("utf-8")).hexdigest()
    # 0012 replaced the snapshot FK with an inspections FK; case chunks now need
    # a real inspection identity even in fixture-only neighbor data.
    conn.execute(
        text(
            """
            INSERT INTO inspections (
                inspection_id, building_id, org_code, detection_date
            )
            VALUES (:insp_b, :bid_b, '01029', DATE '2022-05-10')
            ON CONFLICT (inspection_id) DO NOTHING
            """
        ),
        {"insp_b": f"insp_b_{publish_id}", "bid_b": bid_b},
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
                    :iv, :pid, 'case', :insp_b, 'summary', 0,
                    :insp_b, 'safety', :bid_b, '01029', DATE '2022-05-10',
                    '637-2015', '砖混结构', 1998, 5,
                    ARRAY['墙体:开裂'], false, :content, :csha, '{"cell":"AD12"}'::jsonb, true
                )
                RETURNING chunk_id
                """
            ),
            {
                "iv": idx_ver,
                "pid": publish_id,
                "insp_b": f"insp_b_{publish_id}",
                "bid_b": bid_b,
                "content": neighbor_content,
                "csha": neighbor_sha,
            },
        )
    )

    return {
        **base,
        "user_a": u_01029,
        "pass_a": p_01029,
        "user_b": u_01047,
        "pass_b": p_01047,
        "chunk_b_id": chunk_b_id,
    }


def create_case_turn_with_facts(
    conn: Connection,
    *,
    publish_id: int,
    building_id: int,
    tracks: list[str],
    workflow_version: str = "s7",
    fact_version: int = 1,
    facts_spec: list[tuple[str, str, str, str]] | None = None,
) -> dict[str, Any]:
    """Insert a case, conversation, message, confirmed/unknown facts, and turn_snapshot."""
    case_id = int(
        conn.scalar(
            text(
                """
                INSERT INTO assessment_case (
                    building_id, publish_id, tracks, status, fact_version,
                    org_code, created_by, workflow_version
                )
                VALUES (:bid, :pid, :tracks, 'asking', :fv, '01029', 'w04_s7', :wf)
                RETURNING case_id
                """
            ),
            {"bid": building_id, "pid": publish_id, "tracks": tracks, "fv": fact_version, "wf": workflow_version},
        )
    )
    from app.repo.case_repo import get_active_editions_for_tracks
    conn.execute(text("UPDATE assessment_case SET selected_editions=CAST(:editions AS JSONB) WHERE case_id=:cid"),
                 {"cid": case_id, "editions": json.dumps(get_active_editions_for_tracks(conn, tracks), default=str)})
    conv_id = int(
        conn.scalar(
            text("INSERT INTO conversation (case_id, created_by) VALUES (:cid, 'w04_s7') RETURNING conversation_id"),
            {"cid": case_id},
        )
    )
    msg_id = int(
        conn.scalar(
            text(
                """
                INSERT INTO message (conversation_id, client_msg_id, role, content, request_sha256)
                VALUES (:conv, :cmid, 'user', 'A楼外墙又脱落，去年只是报修', :sha)
                RETURNING message_id
                """
            ),
            {"conv": conv_id, "cmid": f"cm_{uuid4().hex}", "sha": "7" * 64},
        )
    )
    spec = facts_spec or [
        ("q_completion_or_review_record", "repair.completion_or_review_record", "无", "confirmed"),
        ("q_active_falling_risk", "repair.active_falling_risk", "否", "confirmed"),
        ("q_within_warranty", "repair.within_warranty", "不知道", "unknown"),
    ]
    fact_ids: dict[str, int] = {}
    for qid, fkey, val, vstatus in spec:
        fid = int(
            conn.scalar(
                text(
                    """
                    INSERT INTO case_fact (
                        case_id, question_id, fact_key, fact_value, source, verify_status, fact_version
                    )
                    VALUES (:cid, :qid, :fkey, CAST(:fval AS JSONB), 'user', :vs, :fv)
                    RETURNING fact_id
                    """
                ),
                {
                    "cid": case_id,
                    "qid": qid,
                    "fkey": fkey,
                    "fval": json.dumps({"value": val}, ensure_ascii=False),
                    "vs": vstatus,
                    "fv": fact_version,
                },
            )
        )
        fact_ids[fkey] = fid

    turn_id = int(
        conn.scalar(
            text(
                """
                INSERT INTO turn_snapshot (
                    conversation_id, message_id, case_id, publish_id, fact_version, response_json
                )
                VALUES (:conv, :mid, :cid, :pid, :fv, CAST(:rjson AS JSONB))
                RETURNING turn_id
                """
            ),
            {
                "conv": conv_id,
                "mid": msg_id,
                "cid": case_id,
                "pid": publish_id,
                "fv": fact_version,
                "rjson": json.dumps({"case_id": case_id, "conversation_id": conv_id,
                    "message_id": msg_id, "fact_version": fact_version, "status": "asking",
                    "answer": "合成测试事实确认快照", "intent": "recurrence_check", "emergency_active": False}),
            },
        )
    )
    return {
        "case_id": case_id,
        "conv_id": conv_id,
        "turn_id": turn_id,
        "fact_ids": fact_ids,
    }

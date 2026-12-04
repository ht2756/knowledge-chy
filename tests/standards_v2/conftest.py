"""v2 测试公共夹具：所有临时 PDF/PNG 都放在仓库内（tesseract 读不了 /tmp）。"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import fitz
import pytest
from sqlalchemy import Engine, create_engine, text

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture
def workdir() -> Path:
    base = REPO_ROOT / "data" / "standards_work" / "_pytest_tmp"
    base.mkdir(parents=True, exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix="case_", dir=base))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def make_pdf(workdir):
    """按行生成合成 PDF：pages = [[line, ...], ...]。"""

    def _make(name: str = "sample.pdf", pages=None, *, width: float = 595,
              height: float = 842, font: str = "china-s", size: float = 12,
              leading: float = 28, start_y: float = 90) -> Path:
        pages = pages or []
        path = workdir / name
        doc = fitz.open()
        for lines in pages:
            page = doc.new_page(width=width, height=height)
            y = start_y
            for line in lines:
                page.insert_text((72, y), line, fontname=font, fontsize=size)
                y += leading
        doc.save(str(path))
        doc.close()
        return path

    return _make


# --------------------------------------------------------------------------- #
# Plan 2 Phase 3.2: one-shot PostgreSQL container with fixed hybrid-search seed
# --------------------------------------------------------------------------- #
# These fixtures exist so the core hybrid-retrieval behaviours run in CI with a
# disposable database instead of silently skipping when no local index exists.
# Set STANDARDS_V2_CONTAINER_REQUIRED=1 to turn an unavailable Docker/image into
# a hard failure (CI gate) rather than a skip.

STANDARDS_DB_IMAGE = os.environ.get("STANDARDS_V2_DB_IMAGE", "house-safety-kb-db")
STANDARDS_CONTAINER_REQUIRED = os.environ.get("STANDARDS_V2_CONTAINER_REQUIRED") == "1"
STANDARDS_INDEX_VERSION = "test-standards-v1"
STANDARDS_MODEL = "test-model-1024"
STANDARDS_DIM = 1024


def _docker(*args: str) -> str:
    return subprocess.check_output(["docker", *args], text=True).strip()


def _wait_pg_ready(container_id: str) -> None:
    for _ in range(100):
        if subprocess.run(
            ["docker", "exec", container_id, "pg_isready", "-h", "127.0.0.1"],
            capture_output=True,
        ).returncode == 0:
            return
        time.sleep(0.2)
    raise RuntimeError("one-shot PostgreSQL container did not become ready in time")


def _alembic_upgrade(url: str) -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=REPO_ROOT,
        env={**os.environ, "DATABASE_URL": url},
        capture_output=True,
        text=True,
        check=True,
    )


def _require_container_prereqs() -> None:
    problem: str | None = None
    if not shutil.which("docker"):
        problem = "docker CLI not found"
    elif subprocess.run(
        ["docker", "image", "inspect", STANDARDS_DB_IMAGE], capture_output=True
    ).returncode != 0:
        problem = f"Docker image {STANDARDS_DB_IMAGE!r} is not built"
    if problem is None:
        return
    if STANDARDS_CONTAINER_REQUIRED:
        pytest.fail(f"STANDARDS_V2_CONTAINER_REQUIRED=1 but {problem}")
    pytest.skip(problem)


@pytest.fixture(scope="module")
def isolated_standards_pg() -> Iterator[Engine]:
    """Ephemeral PG16 container migrated to head (expects 0012)."""
    _require_container_prereqs()
    password = secrets.token_hex(16)
    container_id = _docker(
        "run",
        "--rm",
        "-d",
        "-p",
        "127.0.0.1::5432",
        "-e",
        "POSTGRES_DB=standards_v2_test",
        "-e",
        f"POSTGRES_PASSWORD={password}",
        STANDARDS_DB_IMAGE,
    )
    try:
        _wait_pg_ready(container_id)
        port = _docker("port", container_id, "5432/tcp").removeprefix("127.0.0.1:")
        assert port.isdecimal(), port
        url = (
            f"postgresql+psycopg://postgres:{password}@127.0.0.1:{port}"
            "/standards_v2_test"
        )
        _alembic_upgrade(url)
        engine = create_engine(url, pool_pre_ping=True, future=True)
        try:
            with engine.connect() as conn:
                revision = conn.scalar(text("SELECT version_num FROM alembic_version"))
                assert revision == "0012_case_5d_upgrade", revision
            yield engine
        finally:
            engine.dispose()
    finally:
        subprocess.run(["docker", "rm", "-f", container_id], capture_output=True)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _seed_vector(index: int) -> str:
    vector = [0.01] * STANDARDS_DIM
    vector[index % STANDARDS_DIM] = 1.0
    return json.dumps(vector)


def _insert_standard_chunk(
    conn,
    *,
    index_version: str,
    publish_id: int,
    source_id: str,
    view: str,
    edition_id: str,
    clause_id: str | None,
    clause_no: str | None,
    text_part: str,
    citable: bool,
    content: str,
    locator: dict[str, Any],
    fragment_no: int = 0,
) -> int:
    return int(
        conn.scalar(
            text(
                """
                INSERT INTO kb_chunk (
                    index_version, publish_id, corpus, source_id, view, fragment_no,
                    edition_id, clause_id, clause_no, text_part, citable,
                    content, content_sha256, locator, active
                ) VALUES (
                    :index_version, :publish_id, 'standard', :source_id, :view, :fragment_no,
                    :edition_id, :clause_id, :clause_no, :text_part, :citable,
                    :content, :content_sha256, CAST(:locator AS jsonb), true
                )
                RETURNING chunk_id
                """
            ),
            {
                "index_version": index_version,
                "publish_id": publish_id,
                "source_id": source_id,
                "view": view,
                "fragment_no": fragment_no,
                "edition_id": edition_id,
                "clause_id": clause_id,
                "clause_no": clause_no,
                "text_part": text_part,
                "citable": citable,
                "content": content,
                "content_sha256": _sha256(content),
                "locator": json.dumps(locator, ensure_ascii=False),
            },
        )
    )


@pytest.fixture(scope="module")
def seeded_standards_pg(isolated_standards_pg: Engine) -> dict[str, Any]:
    """Fixed standards corpus: 2 editions, 4 clauses, 4 table fragments, 8 vectors."""
    engine = isolated_standards_pg
    current_edition = "TEST-CUR-2020"
    abolished_edition = "TEST-OLD-2010"
    chunk_specs = [
        # source_id, view, edition, clause_id, clause_no, text_part, citable, content, locator
        (
            "C1", "clause", current_edition, "CLS-C1", "1.2", "正文", False,
            "外墙裂缝的评定应结合宽度、深度与发展趋势综合判定。",
            {"edition_id": current_edition, "clause_no": "1.2", "page_from": 1, "page_to": 2},
        ),
        (
            "C2", "clause", current_edition, "CLS-C2", "1.3", "正文", True,
            "混凝土结构裂缝宽度限值应满足本条规定。",
            {"edition_id": current_edition, "clause_no": "1.3", "page_from": 3, "page_to": 3},
        ),
        (
            "C3", "clause", abolished_edition, "CLS-C3", "2.1", "正文", True,
            "砌体结构裂缝评定按本条规定执行。",
            {"edition_id": abolished_edition, "clause_no": "2.1", "page_from": 4, "page_to": 4},
        ),
        (
            "C4", "clause", current_edition, "CLS-C4", "1.2", "条文说明", False,
            "本条说明裂缝评定的背景与适用范围。",
            {"edition_id": current_edition, "clause_no": "1.2", "page_from": 9, "page_to": 9},
        ),
        (
            "T1", "table", current_edition, None, None, "附表", False,
            "表1.2 裂缝宽度限值 等级 限值(mm) 一级 0.2 二级 0.3",
            {
                "edition_id": current_edition, "table_id": "TAB-1", "table_no": "表1.2",
                "parent_clause_no": "1.2", "page_from": 5, "page_to": 6,
            },
        ),
        (
            "T2", "table", abolished_edition, None, None, "附表", False,
            "表2.1 砌体裂缝限值 等级 限值(mm) 一级 0.3",
            {
                "edition_id": abolished_edition, "table_id": "TAB-2", "table_no": "表2.1",
                "parent_clause_no": "2.1", "page_from": 7, "page_to": 7,
            },
        ),
        (
            "T3", "table", current_edition, None, None, "附表", False,
            "表1.3 裂缝深度限值 第1片",
            {
                "edition_id": current_edition, "table_id": "TAB-3", "table_no": "表1.3",
                "parent_clause_no": "1.3", "page_from": 8, "page_to": 8,
            },
        ),
        (
            "T3", "table", current_edition, None, None, "附表", False,
            "表1.3 裂缝深度限值 第2片",
            {
                "edition_id": current_edition, "table_id": "TAB-3", "table_no": "表1.3",
                "parent_clause_no": "1.3", "page_from": 9, "page_to": 9,
            },
        ),
    ]

    with engine.begin() as conn:
        vec_schema = conn.scalar(
            text(
                """SELECT quote_ident(n.nspname)
                   FROM pg_extension e
                   JOIN pg_namespace n ON n.oid = e.extnamespace
                   WHERE e.extname = 'vector'"""
            )
        )
        assert vec_schema, "pgvector extension missing in one-shot container"
        conn.execute(
            text(
                """INSERT INTO standards (standard_id, code, name)
                   VALUES ('STD-TEST-A', 'GB/T 99001-2020', '测试标准A'),
                          ('STD-TEST-B', 'GB/T 99002-2010', '测试标准B')"""
            )
        )
        conn.execute(
            text(
                """INSERT INTO standard_edition
                       (edition_id, standard_id, version, status, review_status)
                   VALUES (:cur, 'STD-TEST-A', '2020版', '现行', 'pending'),
                          (:old, 'STD-TEST-B', '2010版', '废止', 'pending')"""
            ),
            {"cur": current_edition, "old": abolished_edition},
        )
        conn.execute(
            text(
                """INSERT INTO clauses
                       (clause_id, edition_id, clause_no, text_part, text, page_from, page_to,
                        download_verified, transcription_verified)
                   VALUES ('CLS-C1', :cur, '1.2', '正文', '外墙裂缝的评定应结合宽度、深度与发展趋势综合判定。', 1, 2, true, false),
                          ('CLS-C2', :cur, '1.3', '正文', '混凝土结构裂缝宽度限值应满足本条规定。', 3, 3, true, false),
                          ('CLS-C3', :old, '2.1', '正文', '砌体结构裂缝评定按本条规定执行。', 4, 4, true, false),
                          ('CLS-C4', :cur, '1.2', '条文说明', '本条说明裂缝评定的背景与适用范围。', 9, 9, true, false)"""
            ),
            {"cur": current_edition, "old": abolished_edition},
        )
        conn.execute(
            text(
                """INSERT INTO track_standard_rule
                       (track, edition_id, role, valid_from, source_note, review_status)
                   VALUES ('repair_fund', :cur, 'primary', DATE '2020-01-01',
                           'standards_v2 container seed', 'verified')"""
            ),
            {"cur": current_edition},
        )
        batch_id = int(
            conn.scalar(
                text(
                    """INSERT INTO import_batch
                           (source_file, source_namespace, source_sha256, status)
                       VALUES ('seed.xlsx', 'standards_v2_test', :sha, 'governed')
                       RETURNING batch_id"""
                ),
                {"sha": _sha256("standards-v2-container-seed")},
            )
        )
        publish_id = int(
            conn.scalar(
                text(
                    """INSERT INTO governance_publish
                           (batch_id, mapping_version, status)
                       VALUES (:batch_id, 'standards-v2-test', 'published')
                       RETURNING publish_id"""
                ),
                {"batch_id": batch_id},
            )
        )
        fingerprints = {
            key: "seed"
            for key in ("extractor", "dictionary", "clauses", "model", "manifest")
        }
        conn.execute(
            text(
                """INSERT INTO wave03_index
                       (index_version, publish_id, model, fingerprints, status)
                   VALUES (:index_version, :publish_id, :model,
                           CAST(:fingerprints AS jsonb), 'ready')"""
            ),
            {
                "index_version": STANDARDS_INDEX_VERSION,
                "publish_id": publish_id,
                "model": STANDARDS_MODEL,
                "fingerprints": json.dumps(fingerprints),
            },
        )

        chunk_ids: dict[str, list[int]] = {}
        fragment_no = {"T3": 0}
        for index, spec in enumerate(chunk_specs):
            (
                source_id, view, edition_id, clause_id, clause_no,
                text_part, citable, content, locator,
            ) = spec
            fragment = 0
            if source_id == "T3":
                fragment = fragment_no["T3"]
                fragment_no["T3"] += 1
            chunk_id = _insert_standard_chunk(
                conn,
                index_version=STANDARDS_INDEX_VERSION,
                publish_id=publish_id,
                source_id=source_id,
                view=view,
                edition_id=edition_id,
                clause_id=clause_id,
                clause_no=clause_no,
                text_part=text_part,
                citable=citable,
                content=content,
                locator=locator,
                fragment_no=fragment,
            )
            chunk_ids.setdefault(source_id, []).append(chunk_id)
            conn.execute(
                text(
                    f"""INSERT INTO kb_embedding (chunk_id, corpus, model, emb)
                        VALUES (:chunk_id, 'standard', :model,
                                CAST(:emb AS {vec_schema}.halfvec(1024)))"""
                ),
                {
                    "chunk_id": chunk_id,
                    "model": STANDARDS_MODEL,
                    "emb": _seed_vector(index),
                },
            )

    return {
        "engine": engine,
        "index_version": STANDARDS_INDEX_VERSION,
        "model": STANDARDS_MODEL,
        "publish_id": publish_id,
        "current_edition": current_edition,
        "abolished_edition": abolished_edition,
        "chunk_ids": chunk_ids,
    }

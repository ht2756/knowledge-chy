"""Isolated PG16 integration tests for ``pipeline.standards.ingest_v2``."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import create_engine, text

from pipeline.standards.build_ocr_handoff import select_full_scans
from pipeline.standards.clause_ledger import import_reviewed_ledger, new_ledger
from pipeline.standards.ingest_v2 import (
    DEFAULT_ELEMENTS_V2_REL,
    DEFAULT_INVENTORY_REL,
    _passes_l2,
    canonical_edition_id,
    ingest_v2,
    main as ingest_v2_main,
)
from pipeline.standards.seed_272 import EDITION_ID as ED_272, S0_REQUIRED_CLAUSES, seed_272
from pipeline.standards.v2 import schema

REPO_ROOT = Path(__file__).resolve().parents[2]


def _docker(*args: str) -> str:
    return subprocess.check_output(["docker", *args], text=True).strip()


def _wait_pg_ready(cid: str) -> None:
    for _ in range(100):
        if (
            subprocess.run(
                ["docker", "exec", cid, "pg_isready", "-h", "127.0.0.1"],
                capture_output=True,
            ).returncode
            == 0
        ):
            return
        time.sleep(0.2)
    raise RuntimeError("Ephemeral PG16 container did not become ready in time")


def _run_alembic_head(url: str) -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=REPO_ROOT,
        env={**os.environ, "DATABASE_URL": url},
        capture_output=True,
        text=True,
        check=True,
    )


def _table_counts(conn) -> dict[str, int]:
    tables = (
        "standards",
        "standard_edition",
        "standard_aliases",
        "clauses",
        "clause_tables",
        "standard_page_audit",
    )
    return {t: int(conn.scalar(text(f"SELECT count(*) FROM {t}")) or 0) for t in tables}


def _expected_v2_counts() -> dict[str, int]:
    """Compute expected counts dynamically from ``standards_inventory.json`` and ``elements_v2/``."""
    inv = json.loads((REPO_ROOT / DEFAULT_INVENTORY_REL).read_text(encoding="utf-8"))
    el_root = REPO_ROOT / DEFAULT_ELEMENTS_V2_REL
    editions = inv.get("editions") or []
    scan_ids = {canonical_edition_id(str(e["edition_id"])) for e, _ in select_full_scans(inv)}

    fileless_count = sum(1 for e in editions if not (e.get("files") or []))
    l2_editions = 0
    l2_clauses = 0
    l2_tables = 0
    l2_pages = 0
    scan_editions = 0
    scan_clauses = 0
    ed_272_clauses = 0
    ed_637_2015_tables = 0

    for ed in editions:
        raw_eid = str(ed["edition_id"])
        canon_eid = canonical_edition_id(raw_eid)
        ed_dir = el_root / schema.edition_slug(raw_eid)
        el_path = ed_dir / schema.ELEMENTS_FILE
        if not el_path.exists():
            continue
        el = json.loads(el_path.read_text(encoding="utf-8"))
        clauses = el.get("clauses") or []
        if not clauses:
            continue
        tables = el.get("tables") or []
        cov_path = ed_dir / schema.PAGE_COVERAGE_FILE
        pages = (
            json.loads(cov_path.read_text(encoding="utf-8")).get("pages") or []
            if cov_path.exists()
            else []
        )
        if canon_eid in scan_ids:
            scan_editions += 1
            scan_clauses += len(clauses)
        elif _passes_l2(ed_dir, el):
            l2_editions += 1
            l2_clauses += len(clauses)
            l2_tables += len(tables)
            l2_pages += len(pages)
            if canon_eid == ED_272:
                ed_272_clauses = len(clauses)
            if canon_eid == "DB11/ 637-2015":
                ed_637_2015_tables = len(tables)

    return {
        "editions": len(editions),
        "fileless": fileless_count,
        "l2_editions": l2_editions,
        "l2_clauses": l2_clauses,
        "l2_tables": l2_tables,
        "l2_pages": l2_pages,
        "scan_editions": scan_editions,
        "scan_clauses": scan_clauses,
        "ed_272_clauses": ed_272_clauses,
        "ed_637_2015_tables": ed_637_2015_tables,
    }


@pytest.fixture
def pg16_db():
    if (
        not shutil.which("docker")
        or subprocess.run(
            ["docker", "image", "inspect", "house-safety-kb-db"], capture_output=True
        ).returncode
        != 0
    ):
        pytest.skip("requires Docker and locally built house-safety-kb-db image")

    password = secrets.token_hex(16)
    cid = _docker(
        "run",
        "--rm",
        "-d",
        "-p",
        "127.0.0.1::5432",
        "-e",
        "POSTGRES_DB=ingest_v2_test",
        "-e",
        f"POSTGRES_PASSWORD={password}",
        "house-safety-kb-db",
    )
    engine = None
    try:
        _wait_pg_ready(cid)
        port = _docker("port", cid, "5432/tcp").removeprefix("127.0.0.1:")
        assert port.isdecimal()
        url = f"postgresql+psycopg://postgres:{password}@127.0.0.1:{port}/ingest_v2_test"
        _run_alembic_head(url)
        engine = create_engine(url, pool_pre_ping=True, future=True)
        yield engine, url
    finally:
        if engine is not None:
            engine.dispose()
        _docker("rm", "-f", cid)


def test_dry_run_and_only_and_seed_272_compatibility(pg16_db, capsys):
    engine, url = pg16_db
    exp = _expected_v2_counts()

    # 1. Dry-run makes zero DB writes
    dry = ingest_v2(engine, dry_run=True)
    assert dry["dry_run"] is True
    assert dry["editions_planned"] == exp["editions"]
    assert dry["content_editions_planned"] == exp["l2_editions"]
    assert dry["clauses_planned"] == exp["l2_clauses"]
    assert dry["tables_planned"] == exp["l2_tables"]
    assert dry["page_audit_planned"] == exp["l2_pages"]
    with engine.connect() as conn:
        assert all(v == 0 for v in _table_counts(conn).values())

    # 2. Seed 272 first, then run ingest_v2 --only 272 -> preserves JJF_2010_272:* clause_ids
    seed_272(engine)
    res_cli = ingest_v2_main(["--only", ED_272, "--database-url", url])
    assert res_cli == 0
    cli_payload = json.loads(capsys.readouterr().out)
    assert cli_payload["content_editions_ingested"] == 1

    with engine.connect() as conn:
        counts = _table_counts(conn)
        assert counts["standard_edition"] == exp["editions"]
        assert counts["clauses"] == exp["ed_272_clauses"]
        clause_ids = set(
            conn.scalars(
                text("SELECT clause_id FROM clauses WHERE edition_id = :ed"),
                {"ed": ED_272},
            ).all()
        )
        assert "JJF_2010_272:1.1" in clause_ids
        assert "JJF_2010_272:4.5.1" in clause_ids

        # Verify fileless editions exist with pdf_path IS NULL
        fileless_cnt = conn.scalar(
            text("SELECT count(*) FROM standard_edition WHERE pdf_path IS NULL")
        )
        assert fileless_cnt == exp["fileless"]

        # Verify basis codes, space/no-space, T/CECS, and yearless aliases
        alias_rows = dict(
            conn.execute(text("SELECT alias, edition_id FROM standard_aliases")).all()
        )
        assert alias_rows["111100"] == "GB 50023-2009"
        assert alias_rows["111101"] == "DB11/ 637-2015"
        assert alias_rows["111102"] == "GB 50011-2010"
        assert alias_rows["999999"] == "DB11/T 637-2024"
        assert alias_rows["DB11/ T637-2024"] == "DB11/T 637-2024"
        assert alias_rows["DB11/637-2015"] == "DB11/ 637-2015"
        assert alias_rows["GB50023-2009"] == "GB 50023-2009"
        assert alias_rows["CECS 252-2019"] == "T/CECS 252-2019"
        assert alias_rows["DB11/637"] is None

    # 3. --only DB11/637-2015 maps to canonical DB11/ 637-2015 & ingests its clauses + tables
    res_637 = ingest_v2(engine, only="DB11/637-2015")
    assert res_637["content_editions_ingested"] == 1
    assert res_637["tables_upserted"] == exp["ed_637_2015_tables"]
    with engine.connect() as conn:
        after_first = _table_counts(conn)
        assert after_first["clause_tables"] == exp["ed_637_2015_tables"]
        unverified = conn.scalar(
            text(
                """
                SELECT count(*) FROM clauses
                WHERE transcription_verified = false AND verification_tier = 'nav_only'
                """
            )
        )
        assert unverified == after_first["clauses"]

    # Second run of same --only produces 0 row growth
    ingest_v2(engine, only="DB11/ 637-2015")
    with engine.connect() as conn:
        assert _table_counts(conn) == after_first


def test_ingest_v2_before_seed_272_fresh_db_and_ledger_tier(pg16_db, tmp_path, monkeypatch):
    """Fresh PG16 DB: ingest_v2 --only 272 followed by seed_272 succeeds & preserves JJF_2010_272:*."""
    monkeypatch.setenv("APP_ENV", "test")
    engine, _ = pg16_db
    exp = _expected_v2_counts()

    # 1. Run ingest_v2 --only 272 FIRST on a completely empty DB
    res = ingest_v2(engine, only=ED_272)
    assert res["clauses_upserted"] == exp["ed_272_clauses"]
    with engine.connect() as conn:
        clause_ids = set(
            conn.scalars(
                text("SELECT clause_id FROM clauses WHERE edition_id = :ed"),
                {"ed": ED_272},
            ).all()
        )
        assert "JJF_2010_272:1.1" in clause_ids
        assert "JJF_2010_272:4.5.1" in clause_ids

    # 2. Run seed_272() AFTER ingest_v2 -> no uq_clauses_edition_no_part conflict, JJF_2010_272:* preserved
    seed_res = seed_272(engine)
    assert seed_res["total_clauses"] == exp["ed_272_clauses"]
    assert seed_res["verified_count"] == 0

    # 3. Also verify seed_272 + import_reviewed_ledger promotes verification_tier='verified_citable'
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    clauses = []
    for index, number in enumerate(S0_REQUIRED_CLAUSES, 1):
        body = f"SYNTHETIC ONLY clause {number} requires explicit review."
        page = writer.add_blank_page(width=600, height=200)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F"): font})}
        )
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F 10 Tf 20 80 Td ({number} {body}) Tj ET".encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
        clauses.append({"clause_id": number, "text": body, "page": index})

    pdf = tmp_path / "SYNTHETIC-272.pdf"
    writer.write(pdf)
    elements = tmp_path / "elements.json"
    elements.write_text(json.dumps({"clauses": clauses}), encoding="utf-8")

    draft = new_ledger(tmp_path, pdf.name, ED_272, ED_272).model_dump(mode="json")
    review = {
        "reviewed_by": "SYNTHETIC-reviewer",
        "reviewed_on": "2026-01-01",
        "differences": "none",
    }
    for p in draft["pages"]:
        p.update(state="readable", review=dict(review))
    draft["clauses"] = [
        {
            "number": c["clause_id"],
            "text_part": "正文",
            "parent": c["clause_id"].split(".")[0],
            "tables": [],
            "text": c["text"],
            "first": c["page"],
            "last": c["page"],
            "verified": True,
            "review": dict(review),
        }
        for c in clauses
    ]
    ledger_bytes = json.dumps(draft, ensure_ascii=False).encode("utf-8")
    ledger_path = tmp_path / "ledger.json"
    ledger_path.write_bytes(ledger_bytes)
    ledger_sha = hashlib.sha256(ledger_bytes).hexdigest()

    monkeypatch.setattr("pipeline.ingest.db.REPO_ROOT", tmp_path)
    seed_272(
        engine,
        pdf_path=pdf,
        elements_path=elements,
        review_ledger_path=ledger_path,
        review_ledger_sha256=ledger_sha,
        review_kind="synthetic",
    )
    with engine.connect() as conn:
        tiers = set(
            conn.scalars(
                text(
                    """
                    SELECT verification_tier FROM clauses
                    WHERE edition_id = :ed AND clause_no = ANY(:nos)
                    """
                ),
                {"ed": ED_272, "nos": list(S0_REQUIRED_CLAUSES)},
            ).all()
        )
        assert tiers == {"verified_citable"}


def test_full_ingest_idempotent_and_include_scans(pg16_db):
    engine, _ = pg16_db
    exp = _expected_v2_counts()

    r1 = ingest_v2(engine)
    assert r1["editions_upserted"] == exp["editions"]
    assert r1["content_editions_ingested"] == exp["l2_editions"]
    assert r1["clauses_upserted"] == exp["l2_clauses"]
    assert r1["tables_upserted"] == exp["l2_tables"]
    assert r1["page_audit_upserted"] == exp["l2_pages"]
    assert r1["db_counts"]["verified_clauses"] == 0

    with engine.connect() as conn:
        counts_run1 = _table_counts(conn)
        assert counts_run1["standard_edition"] == exp["editions"]
        assert counts_run1["clauses"] == exp["l2_clauses"]
        assert counts_run1["clause_tables"] == exp["l2_tables"]
        assert counts_run1["standard_page_audit"] == exp["l2_pages"]
        assert (
            conn.scalar(
                text(
                    "SELECT count(*) FROM clauses WHERE transcription_verified OR verification_tier <> 'nav_only'"
                )
            )
            == 0
        )
        # Disambiguated unnamed tables in GB 50009-2012 & GB/T 50621-2010 all persisted
        assert (
            conn.scalar(
                text("SELECT count(*) FROM clause_tables WHERE edition_id = 'GB/T 50621-2010'")
            )
            > 0
        )

    # Second run: 0 row growth across all tables
    r2 = ingest_v2(engine)
    with engine.connect() as conn:
        counts_run2 = _table_counts(conn)
    assert counts_run2 == counts_run1
    assert r2["db_counts"]["clauses"] == exp["l2_clauses"]

    # --include-scans ingests the scan placeholder dirs alongside L2 editions
    r_scans = ingest_v2(engine, include_scans=True)
    assert r_scans["content_editions_ingested"] == exp["l2_editions"] + exp["scan_editions"]
    assert r_scans["db_counts"]["clauses"] == exp["l2_clauses"] + exp["scan_clauses"]
    assert r_scans["db_counts"]["verified_clauses"] == 0


def test_sha256_invalidation_applicability_and_ledger_preservation(pg16_db, tmp_path, monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    engine, _ = pg16_db

    # Build isolated synthetic workspace with real PDF, inventory, and elements_v2
    pdf_dir = tmp_path / "data" / "standards" / "pdfs"
    pdf_dir.mkdir(parents=True)
    pdf_path = pdf_dir / "SYNTH_TEST-2024.pdf"

    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    clause_body = "SYNTHETIC clause 1.1 test body"
    page = writer.add_blank_page(width=600, height=200)
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F"): font})}
    )
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F 10 Tf 20 80 Td (1.1 {clause_body}) Tj ET".encode())
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.write(pdf_path)

    sha_v1 = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    edition_id = "SYNTH 100-2024"
    slug = "SYNTH_100-2024"

    inv_path = tmp_path / "inventory.json"
    inv_payload = {
        "editions": [
            {
                "edition_id": edition_id,
                "standard_code": "SYNTH 100",
                "name_zh": "合成测试标准",
                "version": "2024",
                "category": "国标",
                "status": "current",
                "replaces": [],
                "replaced_by": [],
                "excel_names": ["合成测试标准"],
                "files": [
                    {
                        "edition_id": edition_id,
                        "file_name": pdf_path.name,
                        "file_path": "data/standards/pdfs/SYNTH_TEST-2024.pdf",
                        "role": "primary_master",
                        "action": "reuse_and_audit",
                        "file_sha256": sha_v1,
                        "page_count": 1,
                        "text_layer_avg_chars": 200.0,
                        "text_layer_low_pages": 0,
                    }
                ],
            }
        ]
    }
    inv_path.write_text(json.dumps(inv_payload, ensure_ascii=False), encoding="utf-8")

    el_root = tmp_path / "elements_v2"
    ed_dir = el_root / slug
    ed_dir.mkdir(parents=True)
    (ed_dir / "elements.json").write_text(
        json.dumps(
            {
                "metadata": {
                    "edition_id": edition_id,
                    "source_pdf_sha256": sha_v1,
                    "page_count": 1,
                    "extractor_version": "v2.0.0",
                },
                "clauses": [
                    {
                        "clause_no": "1.1",
                        "part": "正文",
                        "parent_id": "1",
                        "clean_text": clause_body,
                        "text_sha256": hashlib.sha256(clause_body.encode("utf-8")).hexdigest(),
                        "page_from": 1,
                        "page_to": 1,
                        "book_page_from": "1",
                        "book_page_to": "1",
                        "page_spans": [{"page": 1, "bbox": [0, 0, 100, 20]}],
                        "synthetic_id": False,
                    }
                ],
                "tables": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (ed_dir / "page_coverage.json").write_text(
        json.dumps({"edition_id": edition_id, "page_count": 1, "pages": [{"page": 1, "readable": "readable"}]}),
        encoding="utf-8",
    )
    (ed_dir / "anomaly_queue.json").write_text(
        json.dumps({"edition_id": edition_id, "items": []}), encoding="utf-8"
    )

    # Initial ingest -> unapproved clause stays nav_only
    ingest_v2(
        engine,
        inventory_path=inv_path,
        elements_root=el_root,
        repo_root=tmp_path,
    )
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT transcription_verified, verification_tier, download_verified FROM clauses WHERE edition_id = :eid"
            ),
            {"eid": edition_id},
        ).mappings().one()
        assert row["transcription_verified"] is False
        assert row["verification_tier"] == "nav_only"
        assert row["download_verified"] is True

    # Approve synthetic review ledger & mark applicability_status='confirmed' and edition review_status='verified'
    draft = new_ledger(pdf_dir, pdf_path.name, edition_id, "SYNTH 100").model_dump(mode="json")
    review = {
        "reviewed_by": "SYNTHETIC-reviewer",
        "reviewed_on": "2026-01-01",
        "differences": "none",
    }
    draft["pages"][0].update(state="readable", review=dict(review))
    draft["clauses"] = [
        {
            "number": "1.1",
            "text_part": "正文",
            "parent": "1",
            "tables": [],
            "text": clause_body,
            "first": 1,
            "last": 1,
            "verified": True,
            "review": dict(review),
        }
    ]
    raw_ledger = json.dumps(draft, ensure_ascii=False).encode("utf-8")
    ledger_sha = hashlib.sha256(raw_ledger).hexdigest()

    with engine.begin() as conn:
        monkeypatch.setattr("pipeline.ingest.db.REPO_ROOT", tmp_path)
        import_reviewed_ledger(
            conn,
            raw=raw_ledger,
            expected_sha256=ledger_sha,
            pdf_root=pdf_dir,
            review_kind="synthetic",
        )
        conn.execute(
            text("UPDATE clauses SET applicability_status = 'confirmed' WHERE edition_id = :eid"),
            {"eid": edition_id},
        )
        conn.execute(
            text("UPDATE standard_edition SET review_status = 'verified' WHERE edition_id = :eid"),
            {"eid": edition_id},
        )

    # Re-ingest with unchanged PDF & matching text -> verified state + confirmed applicability preserved
    ingest_v2(
        engine,
        inventory_path=inv_path,
        elements_root=el_root,
        repo_root=tmp_path,
    )
    with engine.connect() as conn:
        row = conn.execute(
            text(
                """
                SELECT transcription_verified, verification_tier, review_ledger_sha256, applicability_status
                FROM clauses WHERE edition_id = :eid
                """
            ),
            {"eid": edition_id},
        ).mappings().one()
        assert row["transcription_verified"] is True
        assert row["verification_tier"] == "verified_citable"
        assert row["review_ledger_sha256"] == ledger_sha
        assert row["applicability_status"] == "confirmed"
        assert (
            conn.scalar(
                text("SELECT revoked_at FROM standard_review_ledger WHERE ledger_sha256 = :sha"),
                {"sha": ledger_sha},
            )
            is None
        )

    # Modify PDF bytes on disk -> doc_sha256 change auto-revokes ledger, resets clauses & edition review_status
    pdf_path.write_bytes(pdf_path.read_bytes() + b"\n% updated PDF bytes")
    sha_v2 = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    assert sha_v2 != sha_v1

    res_changed = ingest_v2(
        engine,
        inventory_path=inv_path,
        elements_root=el_root,
        repo_root=tmp_path,
    )
    assert res_changed["sha_invalidated_editions"] == 1

    with engine.connect() as conn:
        revoked_at = conn.scalar(
            text("SELECT revoked_at FROM standard_review_ledger WHERE ledger_sha256 = :sha"),
            {"sha": ledger_sha},
        )
        assert revoked_at is not None

        ed_row = conn.execute(
            text("SELECT doc_sha256, review_status FROM standard_edition WHERE edition_id = :eid"),
            {"eid": edition_id},
        ).mappings().one()
        assert ed_row["doc_sha256"] == sha_v2
        assert ed_row["review_status"] == "pending"

        row = conn.execute(
            text(
                """
                SELECT transcription_verified, verification_tier, review_ledger_sha256,
                       review_text_sha256, applicability_status
                FROM clauses WHERE edition_id = :eid
                """
            ),
            {"eid": edition_id},
        ).mappings().one()
        assert row["transcription_verified"] is False
        assert row["verification_tier"] == "nav_only"
        assert row["review_ledger_sha256"] is None
        assert row["review_text_sha256"] is None
        assert row["applicability_status"] == "confirmed"

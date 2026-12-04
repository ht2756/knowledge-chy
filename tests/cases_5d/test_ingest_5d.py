"""Isolated-PostgreSQL integration test for the M1b ``cases_5d_ingest`` CLI.

The test starts a throwaway PostgreSQL container, migrates it to ``head``, and
runs the real CLI in a subprocess three times:

1. the initial 4,000-row ingest;
2. an identical second run (idempotency);
3. a third run after rewriting one ``excluded_shell`` row's ``raw_rows.payload``
   (K/AD/AF filled in), which simulates a shell-refill workbook.

Every M1b hard gate is asserted on the resulting rows.  A single module-scoped
container keeps the runtime near the 2-4 minute mark.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from sqlalchemy import Connection, Engine, create_engine, text

from core.cases_5d.chunker import (
    MAX_BLOCK_CHARS,
    effective_len,
    has_label_leakage,
    pointer_residual,
)
from core.cases_5d.columns import COLUMN_SPECS, cell_value, validate_headers
from core.cases_5d.gates import classify_row
from pipeline.cases_5d_ingest import compute_row

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data" / "data_small.xlsx"
NAMESPACE = "legacy"
INDEX_VERSION = "case-5d-v1"
CASE_NAMESPACE = "case_5d_index"

TOTAL_ROWS = 4000
ACTIVE_ROWS = 3144
PARTITIONS: dict[str, int] = {
    "active": 3144,
    "excluded_shell": 552,
    "excluded_inactive": 304,
    "excluded_returned": 0,
}
AXIS_TOTALS: dict[str, int] = {
    "safety": 1026,
    "seismic": 743,
    "comprehensive": 906,
    "dangerous": 223,
    "repair_fund": 1114,
    "repair_scope": 671,
    "safety_assessment": 1839,
    "condition_grade": 30,
}
SEISMIC_MAPPED = 716

FIELD_COLUMNS = (
    "build_year",
    "floors_count",
    "structure_type",
    "building_area",
    "appraisal_area",
    "detection_end",
)

POINTER_RE = re.compile(r"(?:详见|参见|见报告|见附件|见正文)")
MULTI_AF_COUNT_RE = re.compile(r"计：\*\*(\d+)\*\* 个")


# ---------------------------------------------------------------------------
# Docker / CLI helpers
# ---------------------------------------------------------------------------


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


def _run_alembic(url: str) -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT,
        env={**os.environ, "DATABASE_URL": url},
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        pytest.fail(
            "alembic upgrade head failed\n"
            f"stdout:\n{proc.stdout[-4000:]}\nstderr:\n{proc.stderr[-4000:]}"
        )


def _run_cli(url: str, report_path: Path) -> None:
    """Run the CLI in a fresh process (the ingest engine is process-cached)."""
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pipeline.cases_5d_ingest",
            "--input",
            "data/data_small.xlsx",
            "--namespace",
            NAMESPACE,
            "--index-version",
            INDEX_VERSION,
            "--database-url",
            url,
            "--report",
            str(report_path),
            "--quiet",
        ],
        cwd=ROOT,
        # Belt-and-braces: also export DATABASE_URL so any loader fallback that
        # does not receive the explicit engine still targets the isolated DB.
        env={**os.environ, "DATABASE_URL": url},
        check=False,
        text=True,
        capture_output=True,
    )
    if proc.returncode != 0:
        pytest.fail(
            "cases_5d_ingest CLI failed\n"
            f"stdout:\n{proc.stdout[-4000:]}\nstderr:\n{proc.stderr[-4000:]}"
        )


# ---------------------------------------------------------------------------
# Row helpers
# ---------------------------------------------------------------------------


def _partition_counts(conn: Connection) -> dict[str, int]:
    rows = conn.execute(
        text(
            """
            SELECT ingest_status, count(*) AS n
            FROM inspections
            WHERE source_namespace = :ns
            GROUP BY ingest_status
            """
        ),
        {"ns": NAMESPACE},
    ).mappings()
    counts = {status: 0 for status in PARTITIONS}
    for row in rows:
        counts[row["ingest_status"]] = int(row["n"])
    return counts


def _idempotent_counts(engine: Engine) -> dict[str, int]:
    with engine.connect() as conn:
        return {
            "inspections": int(
                conn.scalar(
                    text(
                        "SELECT count(*) FROM inspections WHERE source_namespace = :ns"
                    ),
                    {"ns": NAMESPACE},
                )
            ),
            "inspection_conclusions": int(
                conn.scalar(
                    text(
                        """
                        SELECT count(*)
                        FROM inspection_conclusions c
                        JOIN inspections i ON i.inspection_id = c.inspection_id
                        WHERE i.source_namespace = :ns
                        """
                    ),
                    {"ns": NAMESPACE},
                )
            ),
            "kb_chunk_case": int(
                conn.scalar(
                    text(
                        """
                        SELECT count(*) FROM kb_chunk
                        WHERE corpus = 'case' AND index_version = :iv
                        """
                    ),
                    {"iv": INDEX_VERSION},
                )
            ),
            "case_conflict_audit": int(
                conn.scalar(text("SELECT count(*) FROM case_conflict_audit"))
            ),
            "inspection_source": int(
                conn.scalar(
                    text(
                        "SELECT count(*) FROM inspection_source WHERE source_namespace = :ns"
                    ),
                    {"ns": NAMESPACE},
                )
            ),
        }


def _workbook_area_pair() -> tuple[str, Decimal, Decimal]:
    """Return one active workbook row whose S (building) and J (appraisal) differ."""
    workbook = openpyxl.load_workbook(DATA, read_only=True, data_only=True)
    try:
        sheet = workbook[workbook.sheetnames[0]]
        rows = sheet.iter_rows(values_only=True)
        validate_headers(next(rows))
        for row in rows:
            if not row or not any(
                cell is not None and str(cell).strip() for cell in row
            ):
                continue
            source_id = cell_value(row, "id")
            if source_id is None or not str(source_id).strip():
                continue
            if not classify_row(row).is_active:
                continue
            try:
                building_area = Decimal(str(cell_value(row, "building_area")))
                appraisal_area = Decimal(str(cell_value(row, "appraisal_area")))
            except (InvalidOperation, TypeError, ValueError):
                continue
            if building_area != appraisal_area:
                return str(source_id).strip(), building_area, appraisal_area
        raise AssertionError("workbook has no active row with distinct S/J areas")
    finally:
        workbook.close()


def _payload_to_row(payload: list[dict[str, Any]]) -> list[Any]:
    """Mirror ``pipeline.cases_5d_ingest._row_from_payload`` for a stored payload."""
    width = max(spec.index for spec in COLUMN_SPECS) + 1
    row: list[Any] = [None] * width
    for item in payload:
        index = int(item.get("col_idx", 0)) - 1
        if 0 <= index < width:
            row[index] = item.get("value")
    return row


def _decode_payload(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, str):
        payload = json.loads(payload)
    assert isinstance(payload, list)
    return payload


def _patch_payload(
    payload: list[dict[str, Any]], values: dict[str, Any]
) -> list[dict[str, Any]]:
    patched: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in payload:
        letter = str(item.get("col_letter", "")).upper()
        if letter in values:
            item = {**item, "value": values[letter]}
            seen.add(letter)
        patched.append(item)
    assert seen == set(values), f"payload is missing columns: {set(values) - seen}"
    return patched


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def db_env(tmp_path_factory: pytest.TempPathFactory) -> Any:
    if not shutil.which("docker") or subprocess.run(
        ["docker", "image", "inspect", "house-safety-kb-db"],
        capture_output=True,
    ).returncode:
        pytest.skip("requires Docker and locally built house-safety-kb-db image")
    if not DATA.exists():
        pytest.skip("requires local data/data_small.xlsx")

    password = secrets.token_hex(16)
    cid = _docker(
        "run",
        "--rm",
        "-d",
        "-p",
        "127.0.0.1::5432",
        "-e",
        "POSTGRES_DB=cases5d_it",
        "-e",
        f"POSTGRES_PASSWORD={password}",
        "house-safety-kb-db",
    )
    engine: Engine | None = None
    try:
        _wait_pg_ready(cid)
        port = _docker("port", cid, "5432/tcp").removeprefix("127.0.0.1:")
        assert port.isdecimal()
        url = f"postgresql+psycopg://postgres:{password}@127.0.0.1:{port}/cases5d_it"
        _run_alembic(url)
        engine = create_engine(url)
        yield {
            "url": url,
            "engine": engine,
            "report": tmp_path_factory.mktemp("cases-5d-ingest")
            / "m1b_ingest_summary.md",
        }
    finally:
        if engine is not None:
            engine.dispose()
        _docker("rm", "-f", cid)


@pytest.fixture(scope="module")
def first_runs(db_env: dict[str, Any]) -> dict[str, Any]:
    """Run the CLI twice and capture the pre-reflow database state."""
    engine: Engine = db_env["engine"]
    report: Path = db_env["report"]

    _run_cli(db_env["url"], report)
    before_counts = _idempotent_counts(engine)

    _run_cli(db_env["url"], report)
    after_counts = _idempotent_counts(engine)
    report_text = report.read_text(encoding="utf-8") if report.exists() else ""

    return {
        **db_env,
        "before_counts": before_counts,
        "after_counts": after_counts,
        "report_text": report_text,
    }


@pytest.fixture(scope="module")
def shell_reflow(first_runs: dict[str, Any]) -> dict[str, Any]:
    """Refill one shell row in ``raw_rows.payload`` and run the CLI a third time."""
    engine: Engine = first_runs["engine"]
    filled = {
        "K": "2024-01-01",
        "AD": "外墙存在裂缝，宽度2mm。",
        "AF": "安全性鉴定评级为Bsu级。",
    }
    with engine.connect() as conn:
        shells = (
            conn.execute(
                text(
                    """
                    SELECT i.inspection_id, i.raw_id, r.payload
                    FROM inspections i
                    JOIN raw_rows r ON r.raw_id = i.raw_id
                    WHERE i.source_namespace = :ns
                      AND i.ingest_status = 'excluded_shell'
                    ORDER BY i.inspection_id
                    """
                ),
                {"ns": NAMESPACE},
            )
            .mappings()
            .all()
        )
    assert shells, "no excluded_shell row to refill"

    # Some shell rows cite only JGJ 125, whose AF safety label is deliberately
    # guarded.  Pick the first shell row where the refilled values actually map
    # a conclusion, using the CLI's own pure row computation.
    shell: dict[str, Any] | None = None
    patched: list[dict[str, Any]] | None = None
    for candidate in shells:
        payload = _decode_payload(candidate["payload"])
        candidate_payload = _patch_payload(payload, filled)
        computed = compute_row(
            _payload_to_row(candidate_payload),
            row_no=0,
            raw_id=str(candidate["raw_id"]),
            source_namespace=NAMESPACE,
            exclude_returned_status3=False,
        )
        if computed.decision.is_active and computed.fields["has_mapped_conclusion"]:
            shell = {
                "inspection_id": candidate["inspection_id"],
                "raw_id": candidate["raw_id"],
            }
            patched = candidate_payload
            break
    assert shell is not None and patched is not None, (
        "no excluded_shell row yields a mapped conclusion after refill"
    )
    assert shell["raw_id"], "excluded_shell row has no raw_id"

    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE raw_rows SET payload = CAST(:payload AS jsonb) WHERE raw_id = :raw_id"
            ),
            {
                "payload": json.dumps(patched, ensure_ascii=False),
                "raw_id": shell["raw_id"],
            },
        )

    _run_cli(first_runs["url"], first_runs["report"])

    with engine.connect() as conn:
        inspection = (
            conn.execute(
                text(
                    """
                    SELECT inspection_id, ingest_status, has_mapped_conclusion
                    FROM inspections
                    WHERE inspection_id = :iid
                    """
                ),
                {"iid": shell["inspection_id"]},
            )
            .mappings()
            .one()
        )
        total = int(
            conn.scalar(
                text(
                    "SELECT count(*) FROM inspections WHERE source_namespace = :ns"
                ),
                {"ns": NAMESPACE},
            )
        )
        conclusions = int(
            conn.scalar(
                text(
                    """
                    SELECT count(*) FROM inspection_conclusions
                    WHERE inspection_id = :iid
                    """
                ),
                {"iid": shell["inspection_id"]},
            )
        )
        profile_chunks = int(
            conn.scalar(
                text(
                    """
                    SELECT count(*) FROM kb_chunk
                    WHERE corpus = 'case' AND index_version = :iv
                      AND view = 'profile' AND inspection_id = :iid
                    """
                ),
                {"iv": INDEX_VERSION, "iid": shell["inspection_id"]},
            )
        )
        partitions = _partition_counts(conn)

    return {
        "before_counts": first_runs["before_counts"],
        "after_counts": first_runs["after_counts"],
        "shell": dict(shell),
        "after": {
            "inspection": dict(inspection),
            "total": total,
            "conclusions": conclusions,
            "profile_chunks": profile_chunks,
            "partitions": partitions,
        },
    }


# ---------------------------------------------------------------------------
# 1. Partition / no duplication
# ---------------------------------------------------------------------------


def test_partitions_are_mutually_exclusive_and_complete(
    first_runs: dict[str, Any],
) -> None:
    engine: Engine = first_runs["engine"]
    with engine.connect() as conn:
        total = int(
            conn.scalar(
                text(
                    "SELECT count(*) FROM inspections WHERE source_namespace = :ns"
                ),
                {"ns": NAMESPACE},
            )
        )
        assert total == TOTAL_ROWS

        assert _partition_counts(conn) == PARTITIONS

        distinct_ids = int(
            conn.scalar(
                text(
                    """
                    SELECT count(DISTINCT inspection_id)
                    FROM inspections
                    WHERE source_namespace = :ns
                    """
                ),
                {"ns": NAMESPACE},
            )
        )
        assert distinct_ids == TOTAL_ROWS

        source_rows = int(
            conn.scalar(
                text(
                    """
                    SELECT count(*) FROM inspection_source
                    WHERE source_namespace = :ns
                    """
                ),
                {"ns": NAMESPACE},
            )
        )
        assert source_rows == TOTAL_ROWS


# ---------------------------------------------------------------------------
# 2. Field dual-caliber report and area columns
# ---------------------------------------------------------------------------


def test_field_dual_caliber_report_and_area_columns(
    first_runs: dict[str, Any],
) -> None:
    report: Path = first_runs["report"]
    assert report.exists()
    report_text: str = first_runs["report_text"]
    assert "字段双口径" in report_text
    assert re.search(r"口径[:：]\s*3144 条 active 行", report_text)

    engine: Engine = first_runs["engine"]
    with engine.connect() as conn:
        row = (
            conn.execute(
                text(
                    """
                    SELECT count(build_year) AS build_year,
                           count(floors_count) AS floors_count,
                           count(structure_type) AS structure_type,
                           count(building_area) AS building_area,
                           count(appraisal_area) AS appraisal_area,
                           count(detection_end) AS detection_end
                    FROM inspections
                    WHERE source_namespace = :ns AND ingest_status = 'active'
                    """
                ),
                {"ns": NAMESPACE},
            )
            .mappings()
            .one()
        )
        for field in FIELD_COLUMNS:
            value = int(row[field])
            assert 0 < value <= ACTIVE_ROWS, field

        source_id, workbook_building, workbook_appraisal = _workbook_area_pair()
        db_row = (
            conn.execute(
                text(
                    """
                    SELECT building_area, appraisal_area
                    FROM inspections
                    WHERE inspection_id = :iid
                    """
                ),
                {"iid": f"{NAMESPACE}:{source_id}"},
            )
            .mappings()
            .first()
        )

    assert db_row is not None
    assert db_row["building_area"] == workbook_building
    assert db_row["appraisal_area"] == workbook_appraisal
    # S and J are distinct calibers and never copied from one another.
    assert db_row["building_area"] != db_row["appraisal_area"]
    assert db_row["building_area"] != workbook_appraisal
    assert db_row["appraisal_area"] != workbook_building


# ---------------------------------------------------------------------------
# 3. Eight axes / multi-value AF / edition freshness
# ---------------------------------------------------------------------------


def test_eight_axes_multi_value_and_edition_freshness(
    first_runs: dict[str, Any],
) -> None:
    engine: Engine = first_runs["engine"]
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT c.axis, count(*) AS n
                FROM inspection_conclusions c
                JOIN inspections i ON i.inspection_id = c.inspection_id
                WHERE i.source_namespace = :ns AND i.ingest_status = 'active'
                GROUP BY c.axis
                """
            ),
            {"ns": NAMESPACE},
        ).mappings()
        totals = {row["axis"]: int(row["n"]) for row in rows}
        assert totals == AXIS_TOTALS

        seismic_mapped = int(
            conn.scalar(
                text(
                    """
                    SELECT count(*)
                    FROM inspection_conclusions c
                    JOIN inspections i ON i.inspection_id = c.inspection_id
                    WHERE i.source_namespace = :ns AND i.ingest_status = 'active'
                      AND c.axis = 'seismic' AND c.status = 'mapped'
                    """
                ),
                {"ns": NAMESPACE},
            )
        )
        assert seismic_mapped == SEISMIC_MAPPED

        # H ∪ T: seismic basis lives in two columns; an unresolved edition must
        # stay ``unknown`` rather than being folded into ``legacy``.
        seismic_unknown = int(
            conn.scalar(
                text(
                    """
                    SELECT count(*)
                    FROM inspection_conclusions c
                    JOIN inspections i ON i.inspection_id = c.inspection_id
                    WHERE i.source_namespace = :ns AND i.ingest_status = 'active'
                      AND c.axis = 'seismic' AND c.status = 'mapped'
                      AND c.edition_freshness = 'unknown'
                    """
                ),
                {"ns": NAMESPACE},
            )
        )
        assert seismic_unknown > 0

        candidates = conn.execute(
            text(
                """
                SELECT inspection_id, conclusion_raw
                FROM inspections
                WHERE source_namespace = :ns AND ingest_status = 'active'
                  AND conclusion_raw ~* '[ABCD]su'
                  AND conclusion_raw ~* '[ABCD]se'
                  AND conclusion_raw ~* '[ABCD]eu'
                ORDER BY inspection_id
                """
            ),
            {"ns": NAMESPACE},
        ).mappings()

        mixed_axes_row: dict[str, Any] | None = None
        for candidate in candidates:
            mapped_axes = set(
                conn.execute(
                    text(
                        """
                        SELECT axis FROM inspection_conclusions
                        WHERE inspection_id = :iid AND status = 'mapped'
                          AND axis IN ('safety', 'seismic', 'comprehensive')
                        """
                    ),
                    {"iid": candidate["inspection_id"]},
                ).scalars()
            )
            if mapped_axes == {"safety", "seismic", "comprehensive"}:
                mixed_axes_row = dict(candidate)
                break

    assert mixed_axes_row is not None, (
        "no active row with a multi-axis AF cell (su/se/eu) maps all three axes"
    )

    report_text: str = first_runs["report_text"]
    assert "多值 AF 单元格" in report_text
    match = MULTI_AF_COUNT_RE.search(report_text)
    assert match is not None, "report is missing the multi-value AF count"
    assert int(match.group(1)) > 0


# ---------------------------------------------------------------------------
# 4. Same-day conflict audit
# ---------------------------------------------------------------------------


def test_conflict_audit_disables_only_the_conflicting_axis(
    first_runs: dict[str, Any],
) -> None:
    engine: Engine = first_runs["engine"]
    with engine.connect() as conn:
        groups = (
            conn.execute(
                text(
                    """
                    SELECT conflict_group_id, inspection_ids, axis, detection_date
                    FROM case_conflict_audit
                    WHERE conflict_type = 'same_day_axis_conflict'
                    ORDER BY conflict_group_id
                    """
                )
            )
            .mappings()
            .all()
        )
        assert groups, "expected at least one same-day conflict group"

        for group in groups:
            assert group["detection_date"] is not None
            assert group["axis"] is not None
            ids = list(group["inspection_ids"])
            assert ids

            disabled_ok = int(
                conn.scalar(
                    text(
                        """
                        SELECT count(*)
                        FROM inspection_conclusions
                        WHERE inspection_id = ANY(:ids)
                          AND axis = :axis
                          AND (
                              vote_eligible
                              OR conflict_group_id IS DISTINCT FROM :gid
                          )
                        """
                    ),
                    {
                        "ids": ids,
                        "axis": group["axis"],
                        "gid": group["conflict_group_id"],
                    },
                )
            )
            assert disabled_ok == 0, group["conflict_group_id"]

            present = int(
                conn.scalar(
                    text(
                        """
                        SELECT count(*)
                        FROM inspection_conclusions
                        WHERE inspection_id = ANY(:ids) AND axis = :axis
                        """
                    ),
                    {"ids": ids, "axis": group["axis"]},
                )
            )
            assert present == len(ids)

        # A conflict on one axis must not silence unrelated axes.
        other_axis_eligible = False
        for group in groups:
            for inspection_id in group["inspection_ids"]:
                eligible = int(
                    conn.scalar(
                        text(
                            """
                            SELECT count(*)
                            FROM inspection_conclusions
                            WHERE inspection_id = :iid
                              AND axis <> :axis
                              AND status = 'mapped'
                              AND vote_eligible
                            """
                        ),
                        {"iid": inspection_id, "axis": group["axis"]},
                    )
                )
                if eligible:
                    other_axis_eligible = True
                    break
            if other_axis_eligible:
                break
        assert other_axis_eligible, (
            "same-day conflict disabled every mapped axis on its inspections"
        )

        # Identity conflicts, when the reconciler flagged any, silence all axes.
        identity_buildings = int(
            conn.scalar(
                text(
                    """
                    SELECT count(*) FROM buildings
                    WHERE source_namespace = :ns AND identity_conflict = true
                    """
                ),
                {"ns": NAMESPACE},
            )
        )
        if identity_buildings:
            identity_groups = (
                conn.execute(
                    text(
                        """
                        SELECT conflict_group_id, inspection_ids
                        FROM case_conflict_audit
                        WHERE conflict_type = 'identity_conflict'
                        ORDER BY conflict_group_id
                        """
                    )
                )
                .mappings()
                .all()
            )
            assert identity_groups
            for group in identity_groups:
                eligible = int(
                    conn.scalar(
                        text(
                            """
                            SELECT count(*) FROM inspection_conclusions
                            WHERE inspection_id = ANY(:ids) AND vote_eligible
                            """
                        ),
                        {"ids": list(group["inspection_ids"])},
                    )
                )
                assert eligible == 0, group["conflict_group_id"]

        orphan_votes = int(
            conn.scalar(
                text(
                    """
                    SELECT count(*) FROM inspection_conclusions
                    WHERE vote_eligible AND conflict_group_id IS NOT NULL
                    """
                )
            )
        )
        assert orphan_votes == 0


# ---------------------------------------------------------------------------
# 5. Dual-cleaning scan
# ---------------------------------------------------------------------------


def test_dual_cleaning_chunk_scan(first_runs: dict[str, Any]) -> None:
    engine: Engine = first_runs["engine"]
    with engine.connect() as conn:
        chunks = (
            conn.execute(
                text(
                    """
                    SELECT chunk_id, view, inspection_id, content, display_content
                    FROM kb_chunk
                    WHERE corpus = 'case' AND index_version = :iv
                    """
                ),
                {"iv": INDEX_VERSION},
            )
            .mappings()
            .all()
        )
        assert chunks

        for chunk in chunks:
            assert chunk["display_content"] is not None
            assert len(chunk["display_content"]) <= MAX_BLOCK_CHARS
            assert not has_label_leakage(chunk["content"]), chunk["chunk_id"]
            for line in chunk["content"].splitlines():
                stripped = line.strip()
                if not stripped or not POINTER_RE.search(stripped):
                    continue
                residual = pointer_residual(stripped)
                assert effective_len(residual) >= 10, (chunk["chunk_id"], stripped)

        missing_profile = int(
            conn.scalar(
                text(
                    """
                    SELECT count(*)
                    FROM inspections i
                    WHERE i.source_namespace = :ns
                      AND i.ingest_status = 'active'
                      AND NOT EXISTS (
                          SELECT 1 FROM kb_chunk k
                          WHERE k.corpus = 'case'
                            AND k.index_version = :iv
                            AND k.view = 'profile'
                            AND k.inspection_id = i.inspection_id
                      )
                    """
                ),
                {"ns": NAMESPACE, "iv": INDEX_VERSION},
            )
        )
        assert missing_profile == 0

        observations_with_ad = int(
            conn.scalar(
                text(
                    """
                    SELECT count(*)
                    FROM kb_chunk k
                    JOIN inspections i ON i.inspection_id = k.inspection_id
                    WHERE k.corpus = 'case' AND k.index_version = :iv
                      AND k.view = 'observation'
                      AND i.damage_desc IS NOT NULL
                      AND btrim(i.damage_desc) <> ''
                    """
                ),
                {"iv": INDEX_VERSION},
            )
        )
        assert observations_with_ad > 0

        case_embeddings = int(
            conn.scalar(
                text("SELECT count(*) FROM kb_embedding WHERE corpus = 'case'")
            )
        )
        assert case_embeddings == 0


# ---------------------------------------------------------------------------
# 6. Idempotency + shell reflow
# ---------------------------------------------------------------------------


def test_idempotency_and_shell_reflow(shell_reflow: dict[str, Any]) -> None:
    # ``shell_reflow`` depends on ``first_runs``; counts were captured around
    # the second run, before the payload rewrite.
    before = shell_reflow["before_counts"]
    after_second = shell_reflow["after_counts"]
    assert after_second == before
    assert after_second["inspections"] == TOTAL_ROWS

    shell = shell_reflow["shell"]
    after = shell_reflow["after"]

    assert after["inspection"]["ingest_status"] == "active"
    assert after["inspection"]["has_mapped_conclusion"] is True
    assert after["total"] == TOTAL_ROWS
    assert after["partitions"]["excluded_shell"] == PARTITIONS["excluded_shell"] - 1
    assert after["partitions"]["active"] == PARTITIONS["active"] + 1
    assert after["conclusions"] >= 1, shell
    assert after["profile_chunks"] >= 1, shell


# ---------------------------------------------------------------------------
# Publish pointer must not move to the case-only publish
# ---------------------------------------------------------------------------


def test_case_publish_never_selected_as_active(first_runs: dict[str, Any]) -> None:
    from app.repo.building_repo import resolve_active_publish_id

    engine: Engine = first_runs["engine"]
    with engine.connect() as conn:
        case_publish = conn.scalar(
            text(
                """
                SELECT gp.publish_id
                FROM governance_publish gp
                JOIN import_batch b ON b.batch_id = gp.batch_id
                WHERE b.source_namespace = :ns
                  AND gp.mapping_version = :iv
                ORDER BY gp.publish_id DESC
                LIMIT 1
                """
            ),
            {"ns": CASE_NAMESPACE, "iv": INDEX_VERSION},
        )
        assert case_publish is not None

        status = conn.scalar(
            text("SELECT status FROM governance_publish WHERE publish_id = :pid"),
            {"pid": case_publish},
        )
        assert status == "superseded"

        snapshots = int(
            conn.scalar(
                text(
                    """
                    SELECT count(*) FROM published_timeline_snapshot
                    WHERE publish_id = :pid
                    """
                ),
                {"pid": case_publish},
            )
        )
        assert snapshots == 0

        selected = resolve_active_publish_id(conn)
        assert selected != case_publish

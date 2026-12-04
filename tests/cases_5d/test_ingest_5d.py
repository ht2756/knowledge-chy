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
import hashlib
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
    TAG_CLAUSE_SPLIT_RE,
    TAG_CONTRAST_RE,
    TAG_NEGATION_RE,
    effective_len,
    extract_defect_tags,
    has_label_leakage,
    pointer_residual,
)
from core.cases_5d.columns import COLUMN_SPECS, cell_value, validate_headers
from core.cases_5d.gates import classify_row
from pipeline.cases_5d_ingest import compute_row, main, run_ingest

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

# Full-run totals measured on the fixed corpus (see the independent review).
CASE_CHUNKS_PLANNED = 6613
ACTIVE_CONCLUSIONS = 6552  # sum(AXIS_TOTALS.values())
# P1-5: measured on this isolated, freshly-migrated database (run 1, two runs
# identical).  same_day=19 groups / 53 rows, identity=43 groups / 69 rows.
# The remediation plan's clone reported identity=47/73 (2 known + 45 pending)
# because that clone already carried Wave-01 buildings; a fresh DB has no
# pre-existing identity-conflict buildings, so every identity group here is a
# pending (building_id IS NULL) group.  Assert the first-run values and keep
# the >= invariant documented for corpus drift.
SAME_DAY_GROUPS_MEASURED = 19
SAME_DAY_ROWS_MEASURED = 53
IDENTITY_GROUPS_MEASURED = 43
IDENTITY_ROWS_MEASURED = 69
# P0-2: (zhuang_id, detection_date, axis) groups with a NULL-side row and a
# reconciled building whose grade differs (independent review: 15).
CROSS_IDENTITY_GROUPS = 15

# P1-6: five AD cells that the old directory-title rule swallowed, plus the
# one cell that legitimately splits into two observation blocks.  The ids come
# from the independent review and are asserted cell-by-cell below.
RECOVERED_OBSERVATION_IDS = (
    "legacy:2c90cef695adf6100195f50b03ae0d7a",
    "legacy:2c90cef67511f80e01766f8229581896",
    "legacy:2c90cef689b6592f018a2045dbca0853",
    "legacy:2c90cef697905d060197a12677560548",
    "legacy:2c90cef697905d0601984ef54f403fa8",
)
TWO_OBSERVATION_ID = "legacy:2c90cef68c6d554c018ccd0d85951751"
FALSE_TAG_SAMPLE_ID = "legacy:2c90cef696cea73901973856548a140c"
TRUE_POSITIVE_TAG_ID = "legacy:2c90cef69f5af50001a0a8ed01af5bc8"

# P0-1: the independent "real contrast word" set.  Using the production
# TAG_CONTRAST_RE here would make the regression check tautological, so the
# test spells out the fixed vocabulary and separately asserts production uses
# exactly that set.
P0_TRUE_CONTRAST_RE = re.compile(r"但|但是|然而|却|不过|唯独|仅见|仅局部|只是")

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


def _run_cli(
    url: str,
    report_path: Path,
    *,
    extra_args: tuple[str, ...] = (),
) -> None:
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
            *extra_args,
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
            # P1-1: reruns must not append duplicate building history rows or
            # touch ``buildings.updated_at`` for unchanged buildings.
            "building_attribute_history": int(
                conn.scalar(
                    text(
                        """
                        SELECT count(*)
                        FROM building_attribute_history h
                        JOIN buildings b ON b.building_id = h.building_id
                        WHERE b.source_namespace = :ns
                        """
                    ),
                    {"ns": NAMESPACE},
                )
            ),
            "buildings_updated_at_checksum": str(
                conn.scalar(
                    text(
                        """
                        SELECT md5(coalesce(
                            string_agg(
                                building_id::text || ':' ||
                                extract(epoch FROM updated_at)::text,
                                ',' ORDER BY building_id
                            ),
                            ''
                        ))
                        FROM buildings
                        WHERE source_namespace = :ns
                        """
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
    original_payload: list[dict[str, Any]] | None = None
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
            original_payload = payload
            break
    assert shell is not None and patched is not None, (
        "no excluded_shell row yields a mapped conclusion after refill"
    )
    assert original_payload is not None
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
        "original_payload": original_payload,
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
# 6. P0-1: negation scope must not manufacture defect tags
# ---------------------------------------------------------------------------


def test_negated_damage_does_not_emit_false_defect_tags(
    first_runs: dict[str, Any],
) -> None:
    engine: Engine = first_runs["engine"]
    # The bare existence/occurrence verbs must never be contrast cues again.
    assert TAG_CONTRAST_RE.pattern == P0_TRUE_CONTRAST_RE.pattern
    with engine.connect() as conn:
        sample = (
            conn.execute(
                text(
                    """
                    SELECT damage_desc, defect_tags
                    FROM inspections
                    WHERE inspection_id = :iid
                    """
                ),
                {"iid": FALSE_TAG_SAMPLE_ID},
            )
            .mappings()
            .one()
        )
        assert list(sample["defect_tags"]) == []
        profile = conn.scalar(
            text(
                """
                SELECT content FROM kb_chunk
                WHERE corpus = 'case' AND index_version = :iv
                  AND view = 'profile' AND inspection_id = :iid
                """
            ),
            {"iv": INDEX_VERSION, "iid": FALSE_TAG_SAMPLE_ID},
        )
        assert profile is not None
        assert "主要病害包括" not in profile

        # A genuine post-negation positive term must survive: 仅发现…锈蚀.
        true_positive = (
            conn.execute(
                text(
                    """
                    SELECT damage_desc, defect_tags
                    FROM inspections
                    WHERE inspection_id = :iid
                    """
                ),
                {"iid": TRUE_POSITIVE_TAG_ID},
            )
            .mappings()
            .one()
        )
        assert "仅发现" in true_positive["damage_desc"]
        assert "锈蚀" in list(true_positive["defect_tags"])

        active_damage = conn.execute(
            text(
                """
                SELECT inspection_id, damage_desc
                FROM inspections
                WHERE source_namespace = :ns AND ingest_status = 'active'
                  AND damage_desc IS NOT NULL AND btrim(damage_desc) <> ''
                ORDER BY inspection_id
                """
            ),
            {"ns": NAMESPACE},
        ).mappings()

        offenders: list[tuple[str, str, list[str]]] = []
        active_ad_rows = 0
        for row in active_damage:
            active_ad_rows += 1
            for clause in TAG_CLAUSE_SPLIT_RE.split(row["damage_desc"]):
                if not clause:
                    continue
                clause_tags = set(extract_defect_tags(clause))
                if not clause_tags:
                    continue
                # A negation cue only governs the terms that follow it.  A tag
                # already emitted from text before the cue (e.g. a leading
                # "变形与损伤：" directory label) is out of that scope; a real
                # contrast word after the cue flips the scope back to positive.
                for cue in TAG_NEGATION_RE.finditer(clause):
                    if P0_TRUE_CONTRAST_RE.search(clause[cue.end() :]):
                        continue
                    before = set(extract_defect_tags(clause[: cue.start()]))
                    leaked = clause_tags - before
                    if leaked:
                        offenders.append(
                            (row["inspection_id"], clause, sorted(leaked))
                        )
                        break

    assert active_ad_rows >= 3000
    assert offenders == [], offenders[:10]


# ---------------------------------------------------------------------------
# 7. P0-2: cross-identity same-day isolation + pending rows never vote
# ---------------------------------------------------------------------------


def test_cross_identity_conflicts_disable_both_sides(
    first_runs: dict[str, Any],
) -> None:
    engine: Engine = first_runs["engine"]
    cross_sql = text(
        """
        WITH mapped AS (
            SELECT i.zhuang_id, i.detection_date, c.axis, c.grade_code,
                   i.building_id, i.inspection_id, c.vote_eligible
            FROM inspections i
            JOIN inspection_conclusions c ON c.inspection_id = i.inspection_id
            WHERE i.source_namespace = :ns
              AND i.ingest_status = 'active'
              AND c.status = 'mapped'
              AND i.detection_date IS NOT NULL
              AND i.zhuang_id IS NOT NULL
        )
        SELECT a.zhuang_id, a.detection_date, a.axis,
               array_agg(DISTINCT b.inspection_id) AS known_ids
        FROM mapped a
        JOIN mapped b
          ON b.zhuang_id = a.zhuang_id
         AND b.detection_date = a.detection_date
         AND b.axis = a.axis
         AND a.building_id IS NULL
         AND b.building_id IS NOT NULL
         AND a.grade_code <> b.grade_code
        GROUP BY a.zhuang_id, a.detection_date, a.axis
        ORDER BY a.zhuang_id, a.detection_date, a.axis
        """
    )

    with engine.connect() as conn:
        # Original review SQL: both sides still vote-eligible.  Must be empty.
        double_eligible = int(
            conn.scalar(
                text(
                    """
                    WITH mapped AS (
                        SELECT i.zhuang_id, i.detection_date, c.axis, c.grade_code,
                               i.building_id, c.vote_eligible
                        FROM inspections i
                        JOIN inspection_conclusions c ON c.inspection_id = i.inspection_id
                        WHERE i.source_namespace = :ns
                          AND i.ingest_status = 'active'
                          AND c.status = 'mapped'
                          AND i.detection_date IS NOT NULL
                          AND i.zhuang_id IS NOT NULL
                    )
                    SELECT count(*)
                    FROM mapped a
                    JOIN mapped b
                      ON b.zhuang_id = a.zhuang_id
                     AND b.detection_date = a.detection_date
                     AND b.axis = a.axis
                     AND a.building_id IS NULL
                     AND b.building_id IS NOT NULL
                     AND a.grade_code <> b.grade_code
                    WHERE a.vote_eligible AND b.vote_eligible
                    """
                ),
                {"ns": NAMESPACE},
            )
        )
        assert double_eligible == 0

        cross_groups = conn.execute(cross_sql, {"ns": NAMESPACE}).mappings().all()
        # Independent review measured 15 cross-identity groups on the 4k corpus.
        assert len(cross_groups) == CROSS_IDENTITY_GROUPS

        groups_with_other_axis = 0
        total_other_axis_eligible = 0
        for group in cross_groups:
            known_ids = list(group["known_ids"])
            conflict_axis = group["axis"]
            known_eligible = int(
                conn.scalar(
                    text(
                        """
                        SELECT count(*) FROM inspection_conclusions
                        WHERE inspection_id = ANY(:ids) AND axis = :axis
                          AND vote_eligible
                        """
                    ),
                    {"ids": known_ids, "axis": conflict_axis},
                )
            )
            assert known_eligible == 0, (group["zhuang_id"], conflict_axis)

            audited = int(
                conn.scalar(
                    text(
                        """
                        SELECT count(*) FROM case_conflict_audit
                        WHERE conflict_type = 'same_day_axis_conflict'
                          AND detection_date = :d AND axis = :axis
                          AND inspection_ids && CAST(:ids AS text[])
                        """
                    ),
                    {
                        "d": group["detection_date"],
                        "axis": conflict_axis,
                        "ids": known_ids,
                    },
                )
            )
            assert audited >= 1, (group["zhuang_id"], conflict_axis)

            other_axis_eligible = int(
                conn.scalar(
                    text(
                        """
                        SELECT count(*) FROM inspection_conclusions
                        WHERE inspection_id = ANY(:ids) AND axis <> :axis
                          AND status = 'mapped' AND vote_eligible
                        """
                    ),
                    {"ids": known_ids, "axis": conflict_axis},
                )
            )
            if other_axis_eligible:
                groups_with_other_axis += 1
                total_other_axis_eligible += other_axis_eligible

        # Disabling the conflicting axis must not silence every other axis:
        # measured 9/15 groups (11 eligible conclusions) keep a non-conflict axis.
        assert groups_with_other_axis > 0
        assert total_other_axis_eligible > 0

        # Every unresolved active row is barred from voting on every axis.
        null_active_rows = int(
            conn.scalar(
                text(
                    """
                    SELECT count(*) FROM inspections
                    WHERE source_namespace = :ns AND ingest_status = 'active'
                      AND building_id IS NULL
                    """
                ),
                {"ns": NAMESPACE},
            )
        )
        assert null_active_rows > 0
        null_eligible = int(
            conn.scalar(
                text(
                    """
                    SELECT count(*) FROM inspection_conclusions c
                    JOIN inspections i ON i.inspection_id = c.inspection_id
                    WHERE i.source_namespace = :ns AND i.ingest_status = 'active'
                      AND i.building_id IS NULL AND c.vote_eligible
                    """
                ),
                {"ns": NAMESPACE},
            )
        )
        assert null_eligible == 0

        identity_groups = conn.execute(
            text(
                """
                SELECT conflict_group_id, inspection_ids,
                       coalesce(detail->>'reason', '') AS reason
                FROM case_conflict_audit
                WHERE conflict_type = 'identity_conflict'
                ORDER BY conflict_group_id
                """
            )
        ).mappings().all()
        same_day_groups = int(
            conn.scalar(
                text(
                    """
                    SELECT count(*) FROM case_conflict_audit
                    WHERE conflict_type = 'same_day_axis_conflict'
                    """
                )
            )
        )
        same_day_rows = int(
            conn.scalar(
                text(
                    """
                    SELECT coalesce(sum(cardinality(inspection_ids)), 0)
                    FROM case_conflict_audit
                    WHERE conflict_type = 'same_day_axis_conflict'
                    """
                )
            )
        )
        # First-run measurements (see module constants); the clone report had
        # identity=47/73, this fresh database has 43/69.  Keep the floor form
        # so a legitimate corpus expansion does not make the gate brittle.
        assert same_day_groups >= SAME_DAY_GROUPS_MEASURED
        assert same_day_groups == SAME_DAY_GROUPS_MEASURED
        assert same_day_rows == SAME_DAY_ROWS_MEASURED
        assert len(identity_groups) >= IDENTITY_GROUPS_MEASURED
        assert len(identity_groups) == IDENTITY_GROUPS_MEASURED

        same_day_audits = (
            conn.execute(
                text(
                    """
                    SELECT conflict_group_id, inspection_ids, axis
                    FROM case_conflict_audit
                    WHERE conflict_type = 'same_day_axis_conflict'
                    """
                )
            )
            .mappings()
            .all()
        )
        for group in same_day_audits:
            eligible = int(
                conn.scalar(
                    text(
                        """
                        SELECT count(*) FROM inspection_conclusions
                        WHERE inspection_id = ANY(:ids) AND axis = :axis
                          AND vote_eligible
                        """
                    ),
                    {"ids": list(group["inspection_ids"]), "axis": group["axis"]},
                )
            )
            assert eligible == 0, group["conflict_group_id"]

        for group in identity_groups:
            ids = list(group["inspection_ids"])
            # Known and pending members are never folded into one group.
            mixed = int(
                conn.scalar(
                    text(
                        """
                        SELECT count(*) FROM (
                            SELECT count(*) FILTER (WHERE building_id IS NULL) AS nulls,
                                   count(*) FILTER (WHERE building_id IS NOT NULL) AS knowns
                            FROM inspections WHERE inspection_id = ANY(:ids)
                            HAVING count(*) > 0
                        ) s
                        WHERE s.nulls > 0 AND s.knowns > 0
                        """
                    ),
                    {"ids": ids},
                )
            )
            assert mixed == 0, group["conflict_group_id"]
            eligible = int(
                conn.scalar(
                    text(
                        """
                        SELECT count(*) FROM inspection_conclusions
                        WHERE inspection_id = ANY(:ids) AND vote_eligible
                        """
                    ),
                    {"ids": ids},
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
# 8. P1-6: recovered observations survive directory-title filtering
# ---------------------------------------------------------------------------


def test_directory_title_recovery_keeps_observation_chunks(
    first_runs: dict[str, Any],
) -> None:
    engine: Engine = first_runs["engine"]
    with engine.connect() as conn:
        for inspection_id in RECOVERED_OBSERVATION_IDS:
            row = (
                conn.execute(
                    text(
                        """
                        SELECT damage_desc FROM inspections
                        WHERE inspection_id = :iid
                        """
                    ),
                    {"iid": inspection_id},
                )
                .mappings()
                .one()
            )
            observations = (
                conn.execute(
                    text(
                        """
                        SELECT display_content, content
                        FROM kb_chunk
                        WHERE corpus = 'case' AND index_version = :iv
                          AND view = 'observation' AND inspection_id = :iid
                        ORDER BY fragment_no
                        """
                    ),
                    {"iv": INDEX_VERSION, "iid": inspection_id},
                )
                .mappings()
                .all()
            )
            assert len(observations) == 1, inspection_id
            assert observations[0]["display_content"] == row["damage_desc"]
            assert not has_label_leakage(observations[0]["content"])
            for line in observations[0]["content"].splitlines():
                stripped = line.strip()
                if not stripped or not POINTER_RE.search(stripped):
                    continue
                residual = pointer_residual(stripped)
                assert effective_len(residual) >= 10, (inspection_id, stripped)

        row = (
            conn.execute(
                text(
                    """
                    SELECT damage_desc FROM inspections WHERE inspection_id = :iid
                    """
                ),
                {"iid": TWO_OBSERVATION_ID},
            )
            .mappings()
            .one()
        )
        observations = (
            conn.execute(
                text(
                    """
                    SELECT display_content, content
                    FROM kb_chunk
                    WHERE corpus = 'case' AND index_version = :iv
                      AND view = 'observation' AND inspection_id = :iid
                    ORDER BY fragment_no
                    """
                ),
                {"iv": INDEX_VERSION, "iid": TWO_OBSERVATION_ID},
            )
            .mappings()
            .all()
        )

    assert len(observations) == 2
    displays = [item["display_content"] for item in observations]
    # The two semantic blocks together reproduce the original AD cell.  The
    # block splitter joins at a sentence boundary and drops that one newline,
    # so coverage is asserted after whitespace normalization.
    assert re.sub(r"\s+", "", "".join(displays)) == re.sub(
        r"\s+", "", row["damage_desc"]
    )
    for item in observations:
        assert not has_label_leakage(item["content"])


# ---------------------------------------------------------------------------
# 9. P1-1: history rows and buildings.updated_at are rerun-idempotent
# ---------------------------------------------------------------------------


def test_history_and_building_timestamps_are_rerun_idempotent(
    first_runs: dict[str, Any],
) -> None:
    before = first_runs["before_counts"]
    after = first_runs["after_counts"]
    # P1-1 targets the history ledger and building timestamps.  The conflict
    # queue is a separate ledger: the first run may add one legitimate
    # ``multi_entity`` row once a null-code building is backfilled, then stays
    # stable.  Its unique ``(raw_id, conflict_type)`` index still rules out
    # duplicate queue rows, which is asserted separately below.
    for key in (
        "building_attribute_history",
        "buildings_updated_at_checksum",
    ):
        assert key in before
        assert after[key] == before[key], key
    assert after == before
    assert before["building_attribute_history"] > 0

    engine: Engine = first_runs["engine"]
    with engine.connect() as conn:
        duplicate_queue_keys = int(
            conn.scalar(
                text(
                    """
                    SELECT count(*)
                    FROM (
                        SELECT 1
                        FROM building_conflict_queue
                        GROUP BY raw_id, conflict_type
                        HAVING count(*) > 1
                    ) AS duplicates
                    """
                )
            )
        )
    assert duplicate_queue_keys == 0


# ---------------------------------------------------------------------------
# 10. P1-2: index-version validation and fail-closed publish reuse
# ---------------------------------------------------------------------------


def _insert_ready_case_index(engine: Engine, index_version: str) -> tuple[int, int]:
    """Create a governance publish + wave03_index row in ``ready`` state."""
    sha = hashlib.sha256(
        f"case-5d-index:{index_version}".encode("utf-8")
    ).hexdigest()
    fingerprints = {
        key: hashlib.sha256(f"{index_version}:{key}".encode("utf-8")).hexdigest()
        for key in ("extractor", "dictionary", "clauses", "model", "manifest")
    }
    with engine.begin() as conn:
        batch_id = int(
            conn.scalar(
                text(
                    """
                    INSERT INTO import_batch (
                        source_file, source_namespace, source_sha256,
                        source_size, row_count, mapping_version, status, imported_by
                    )
                    VALUES (
                        'case-5d-index', :ns, :sha, 0, 0, :mv, 'governed',
                        'cases_5d_ingest_test'
                    )
                    RETURNING batch_id
                    """
                ),
                {
                    "ns": CASE_NAMESPACE,
                    "sha": sha,
                    "mv": index_version,
                },
            )
        )
        publish_id = int(
            conn.scalar(
                text(
                    """
                    INSERT INTO governance_publish (
                        batch_id, mapping_version, status, stats
                    )
                    VALUES (:bid, :mv, 'superseded', '{}'::jsonb)
                    RETURNING publish_id
                    """
                ),
                {"bid": batch_id, "mv": index_version},
            )
        )
        conn.execute(
            text(
                """
                INSERT INTO wave03_index (
                    index_version, publish_id, model, fingerprints, status
                )
                VALUES (:iv, :pid, 'bge-m3', CAST(:fp AS jsonb), 'ready')
                """
            ),
            {
                "iv": index_version,
                "pid": publish_id,
                "fp": json.dumps(fingerprints),
            },
        )
    return batch_id, publish_id


def _cleanup_case_index(engine: Engine, index_version: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM wave03_index WHERE index_version = :iv"),
            {"iv": index_version},
        )
        conn.execute(
            text(
                """
                DELETE FROM governance_publish p
                USING import_batch b
                WHERE p.batch_id = b.batch_id
                  AND b.source_namespace = :ns
                  AND b.mapping_version = :mv
                """
            ),
            {"ns": CASE_NAMESPACE, "mv": index_version},
        )
        conn.execute(
            text(
                """
                DELETE FROM import_batch
                WHERE source_namespace = :ns AND mapping_version = :mv
                """
            ),
            {"ns": CASE_NAMESPACE, "mv": index_version},
        )


def test_index_version_validation_and_fail_closed_reuse(
    first_runs: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    engine: Engine = first_runs["engine"]
    before = _idempotent_counts(engine)

    # (a) A non-case version is rejected before any DB work.
    with pytest.raises(ValueError, match="invalid --index-version"):
        run_ingest(
            DATA,
            source_namespace=NAMESPACE,
            index_version="wave02-standards-v1",
            engine=engine,
        )
    assert _idempotent_counts(engine) == before

    # ``main`` must surface the failure as a non-zero exit (P2).
    exit_code = main(
        [
            "--input",
            str(DATA),
            "--namespace",
            NAMESPACE,
            "--index-version",
            "wave02-standards-v1",
            "--database-url",
            "postgresql+psycopg://invalid:invalid@127.0.0.1:1/none",
            "--quiet",
        ]
    )
    assert exit_code != 0
    capsys.readouterr()

    # (b) An existing ready case index is never rewritten.
    ready_version = "case-5d-readytest"
    _insert_ready_case_index(engine, ready_version)
    try:
        before = _idempotent_counts(engine)
        with pytest.raises(ValueError, match="refusing to reuse existing wave03_index"):
            run_ingest(
                DATA,
                source_namespace=NAMESPACE,
                index_version=ready_version,
                engine=engine,
            )
        assert _idempotent_counts(engine) == before
        with engine.connect() as conn:
            assert (
                int(
                    conn.scalar(
                        text(
                            """
                            SELECT count(*) FROM kb_chunk
                            WHERE index_version = :iv AND corpus = 'standard'
                            """
                        ),
                        {"iv": ready_version},
                    )
                )
                == 0
            )
            assert (
                int(
                    conn.scalar(
                        text(
                            """
                            SELECT count(*) FROM kb_chunk WHERE index_version = :iv
                            """
                        ),
                        {"iv": ready_version},
                    )
                )
                == 0
            )
    finally:
        _cleanup_case_index(engine, ready_version)
    assert _idempotent_counts(engine) == before


# ---------------------------------------------------------------------------
# 11. P1-3: a mid-batch failure rolls the whole ingest back
# ---------------------------------------------------------------------------


def test_mid_batch_failure_rolls_back_everything(
    first_runs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    engine: Engine = first_runs["engine"]
    namespace = "rollback_test"
    index_version = "case-5d-rollbacktest"

    def counts() -> dict[str, int]:
        with engine.connect() as conn:
            return {
                "import_batch": int(
                    conn.scalar(
                        text(
                            """
                            SELECT count(*) FROM import_batch
                            WHERE source_namespace = :ns
                            """
                        ),
                        {"ns": namespace},
                    )
                ),
                "raw_rows": int(
                    conn.scalar(
                        text(
                            """
                            SELECT count(*) FROM raw_rows r
                            JOIN import_batch b ON b.batch_id = r.batch_id
                            WHERE b.source_namespace = :ns
                            """
                        ),
                        {"ns": namespace},
                    )
                ),
                "inspections": int(
                    conn.scalar(
                        text(
                            """
                            SELECT count(*) FROM inspections
                            WHERE source_namespace = :ns
                            """
                        ),
                        {"ns": namespace},
                    )
                ),
                "conclusions": int(
                    conn.scalar(
                        text(
                            """
                            SELECT count(*) FROM inspection_conclusions c
                            JOIN inspections i ON i.inspection_id = c.inspection_id
                            WHERE i.source_namespace = :ns
                            """
                        ),
                        {"ns": namespace},
                    )
                ),
                "case_chunks": int(
                    conn.scalar(
                        text(
                            """
                            SELECT count(*) FROM kb_chunk WHERE index_version = :iv
                            """
                        ),
                        {"iv": index_version},
                    )
                ),
                "case_batches": int(
                    conn.scalar(
                        text(
                            """
                            SELECT count(*) FROM import_batch
                            WHERE source_namespace = :ns AND mapping_version = :iv
                            """
                        ),
                        {"ns": CASE_NAMESPACE, "iv": index_version},
                    )
                ),
                "wave03_index": int(
                    conn.scalar(
                        text(
                            """
                            SELECT count(*) FROM wave03_index
                            WHERE index_version = :iv
                            """
                        ),
                        {"iv": index_version},
                    )
                ),
                "audits": int(
                    conn.scalar(
                        text(
                            """
                            SELECT count(*) FROM case_conflict_audit a
                            JOIN import_batch b ON b.batch_id = a.batch_id
                            WHERE b.source_namespace = :ns AND b.mapping_version = :iv
                            """
                        ),
                        {"ns": CASE_NAMESPACE, "iv": index_version},
                    )
                ),
            }

    assert counts() == {key: 0 for key in counts()}
    # P1-3 is about atomicity: the failed attempt must leave the pre-attempt
    # state byte-for-byte intact.  The run1 -> run2 reconciler convergence is
    # asserted separately by the P1-1 idempotency tests.
    legacy_before = _idempotent_counts(engine)

    import pipeline.cases_5d_ingest as ingest_module

    original = ingest_module._upsert_inspection
    calls = {"n": 0}

    def failing_upsert(*args: Any, **kwargs: Any) -> None:
        calls["n"] += 1
        if calls["n"] == 201:
            raise RuntimeError("injected failure on row 201")
        original(*args, **kwargs)

    monkeypatch.setattr(ingest_module, "_upsert_inspection", failing_upsert)

    with pytest.raises(RuntimeError, match="injected failure on row 201"):
        ingest_module.run_ingest(
            DATA,
            source_namespace=namespace,
            index_version=index_version,
            engine=engine,
        )

    assert calls["n"] >= 201
    assert counts() == {key: 0 for key in counts()}
    # Existing legacy corpus is exactly as it was immediately before the run.
    assert _idempotent_counts(engine) == legacy_before


# ---------------------------------------------------------------------------
# 12. Dry run: zero writes, stable plan counts
# ---------------------------------------------------------------------------


def test_dry_run_plans_the_fixed_corpus_without_writing(
    first_runs: dict[str, Any],
) -> None:
    engine: Engine = first_runs["engine"]
    before = _idempotent_counts(engine)

    summary = run_ingest(
        DATA,
        source_namespace=NAMESPACE,
        index_version=INDEX_VERSION,
        dry_run=True,
        database_url="postgresql+psycopg://invalid:invalid@127.0.0.1:1/none",
    )

    assert summary["rows"] == TOTAL_ROWS
    partitions = summary["partitions"]
    assert partitions["active"] == 3144
    assert partitions["excluded_shell"] == 552
    assert partitions["excluded_inactive"] == 304
    assert partitions.get("excluded_returned", 0) == 0
    assert summary["case_chunks_planned"] == CASE_CHUNKS_PLANNED
    assert _idempotent_counts(engine) == before


# ---------------------------------------------------------------------------
# 13. Idempotency + shell reflow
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


# ---------------------------------------------------------------------------
# 14. --exclude-returned-status3 switch: flip, isolate, and restore
# ---------------------------------------------------------------------------


def test_exclude_returned_status3_switch_flips_and_restores(
    first_runs: dict[str, Any], shell_reflow: dict[str, Any]
) -> None:
    """Last test on purpose: it reruns the CLI three times.

    ``shell_reflow`` left one shell row active.  Restore its original payload
    first so the switch baseline is the canonical 3,144-active corpus.
    """
    engine: Engine = first_runs["engine"]
    url: str = first_runs["url"]
    report: Path = first_runs["report"]
    shell = shell_reflow["shell"]

    with engine.begin() as conn:
        conn.execute(
            text(
                """
                UPDATE raw_rows SET payload = CAST(:payload AS jsonb)
                WHERE raw_id = :raw_id
                """
            ),
            {
                "payload": json.dumps(
                    shell_reflow["original_payload"], ensure_ascii=False
                ),
                "raw_id": shell["raw_id"],
            },
        )
    _run_cli(url, report)

    with engine.connect() as conn:
        assert _partition_counts(conn) == PARTITIONS
        flipped_ids = [
            row["inspection_id"]
            for row in conn.execute(
                text(
                    """
                    SELECT inspection_id FROM inspections
                    WHERE source_namespace = :ns AND ingest_status = 'active'
                      AND usage_status = '3' AND return_date IS NOT NULL
                    ORDER BY inspection_id
                    """
                ),
                {"ns": NAMESPACE},
            ).mappings()
        ]
        baseline_conclusions = int(
            conn.scalar(
                text(
                    """
                    SELECT count(*) FROM inspection_conclusions c
                    JOIN inspections i ON i.inspection_id = c.inspection_id
                    WHERE i.source_namespace = :ns AND i.ingest_status = 'active'
                    """
                ),
                {"ns": NAMESPACE},
            )
        )
        baseline_chunks = int(
            conn.scalar(
                text(
                    """
                    SELECT count(*) FROM kb_chunk
                    WHERE corpus = 'case' AND index_version = :iv
                    """
                ),
                {"iv": INDEX_VERSION},
            )
        )

    # usage_status=3 with a return_date is the opt-in business switch; the
    # 4,000-row sample flips exactly 149 currently-active rows.
    assert len(flipped_ids) == 149
    assert baseline_conclusions == ACTIVE_CONCLUSIONS
    assert baseline_chunks == CASE_CHUNKS_PLANNED

    _run_cli(url, report, extra_args=("--exclude-returned-status3",))

    with engine.connect() as conn:
        switched = _partition_counts(conn)
        assert switched["active"] == PARTITIONS["active"] - 149
        assert switched["excluded_returned"] == 149
        assert switched["excluded_shell"] == PARTITIONS["excluded_shell"]
        assert switched["excluded_inactive"] == PARTITIONS["excluded_inactive"]

        switched_conclusions = int(
            conn.scalar(
                text(
                    """
                    SELECT count(*) FROM inspection_conclusions c
                    JOIN inspections i ON i.inspection_id = c.inspection_id
                    WHERE i.source_namespace = :ns AND i.ingest_status = 'active'
                    """
                ),
                {"ns": NAMESPACE},
            )
        )
        switched_chunks = int(
            conn.scalar(
                text(
                    """
                    SELECT count(*) FROM kb_chunk
                    WHERE corpus = 'case' AND index_version = :iv
                    """
                ),
                {"iv": INDEX_VERSION},
            )
        )
        # Measured: conclusions 6,552 -> 6,210 (-342), chunks 6,613 -> 6,301
        # (-312), matching the independent review's per-row delta.
        assert switched_conclusions == baseline_conclusions - 342
        assert switched_chunks == baseline_chunks - 312

        still_active = int(
            conn.scalar(
                text(
                    """
                    SELECT count(*) FROM inspections
                    WHERE inspection_id = ANY(:ids) AND ingest_status = 'active'
                    """
                ),
                {"ids": flipped_ids},
            )
        )
        assert still_active == 0

        audit_refs = int(
            conn.scalar(
                text(
                    """
                    SELECT count(*) FROM case_conflict_audit
                    WHERE inspection_ids && CAST(:ids AS text[])
                    """
                ),
                {"ids": flipped_ids},
            )
        )
        assert audit_refs == 0

    # Flow back: no switch restores the canonical corpus exactly.
    _run_cli(url, report)
    with engine.connect() as conn:
        restored = _partition_counts(conn)
        assert restored == PARTITIONS
        assert (
            int(
                conn.scalar(
                    text(
                        """
                        SELECT count(*) FROM inspection_conclusions c
                        JOIN inspections i ON i.inspection_id = c.inspection_id
                        WHERE i.source_namespace = :ns
                          AND i.ingest_status = 'active'
                        """
                    ),
                    {"ns": NAMESPACE},
                )
            )
            == ACTIVE_CONCLUSIONS
        )
        assert (
            int(
                conn.scalar(
                    text(
                        """
                        SELECT count(*) FROM kb_chunk
                        WHERE corpus = 'case' AND index_version = :iv
                        """
                    ),
                    {"iv": INDEX_VERSION},
                )
            )
            == CASE_CHUNKS_PLANNED
        )

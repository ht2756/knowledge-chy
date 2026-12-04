"""Published building track timeline query with strict ``inspections.org_code`` isolation."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, text

from .db import REPO_ROOT, get_engine

DEFAULT_S0_FIXTURE_PATH = REPO_ROOT / "tests" / "wave01" / "golden" / "s0_fixture.json"
from core.evidence_cells import is_safe_excel_cell

# The active timeline publish is the newest published governance publish that
# actually carries timeline rows. Standards-index publishes (e.g. publish 43)
# have zero snapshot rows and must not shadow the case timeline baseline.
LATEST_TIMELINE_PUBLISH_SQL = """
    SELECT max(gp.publish_id)
    FROM governance_publish gp
    WHERE gp.status = 'published'
      AND EXISTS (
          SELECT 1 FROM published_timeline_snapshot pts
          WHERE pts.publish_id = gp.publish_id
      )
"""


@dataclass
class TimelineEvent:
    """Single timeline event with raw Excel traceability."""

    inspection_id: str | None
    detection_date: str | None
    track: str
    grade_code: str | None
    grade_raw: str | None
    source_column: str | None
    mapping_status: str
    editions_raw: list[str]
    editions: list[str]
    edition_era: str | None
    edition_matches_matrix: bool | None
    defect_tags: list[str]
    suggestion: str | None
    org_scope: str
    mapping_version: str
    sheet: str
    row_no: int
    source_file: str
    source_sha256: str
    raw_id: str | None
    cells: dict[str, dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TimelineResult:
    """Structured result for ``query_timeline``."""

    building_id: int | None
    building_alias: str | None
    case_fixture: str | None
    track: str
    org_filter: str | None
    audit_role: bool
    redacted: bool
    total_events: int
    known_date_events: list[TimelineEvent]
    unknown_date_events: list[TimelineEvent]

    def to_dict(self) -> dict[str, Any]:
        return {
            "building_id": self.building_id,
            "building_alias": self.building_alias,
            "case_fixture": self.case_fixture,
            "track": self.track,
            "org_filter": self.org_filter,
            "audit_role": self.audit_role,
            "redacted": self.redacted,
            "total_events": self.total_events,
            "known_date_events": [e.to_dict() for e in self.known_date_events],
            "unknown_date_events": [e.to_dict() for e in self.unknown_date_events],
        }


def _resolve_case_fixture(
    conn: Any,
    case_fixture: str,
    fixture_path: Path = DEFAULT_S0_FIXTURE_PATH,
) -> tuple[int, str]:
    if not fixture_path.exists():
        raise FileNotFoundError(f"Golden fixture file not found: {fixture_path}")
    data = json.loads(fixture_path.read_text(encoding="utf-8"))
    if data.get("fixture_id") != case_fixture:
        raise ValueError(
            f"Unknown case_fixture '{case_fixture}' (available: {data.get('fixture_id')})"
        )
    src = data["source"]
    row = conn.execute(
        text(
            """
            SELECT i.building_id
            FROM raw_rows r
            JOIN import_batch ib ON ib.batch_id = r.batch_id
            JOIN inspections i ON i.raw_id = r.raw_id
            WHERE ib.source_sha256 = :sha
              AND r.sheet = :sheet
              AND r.row_no = :row_no
              AND i.building_id IS NOT NULL
            ORDER BY ib.batch_id DESC
            LIMIT 1
            """
        ),
        {
            "sha": src["file_sha256"],
            "sheet": src["sheet_name"],
            "row_no": int(src["row_no"]),
        },
    ).first()
    if row is None or row[0] is None:
        raise ValueError(
            f"Fixture '{case_fixture}' has not been loaded/reconciled into the database yet"
        )
    return int(row[0]), str(data.get("building_alias") or "A 楼")


def _extract_cells(
    payload: list[dict[str, Any]],
    row_no: int,
    *,
    redacted: bool,
) -> dict[str, dict[str, Any]]:
    cells: dict[str, dict[str, Any]] = {}
    for item in payload:
        col_letter = str(item.get("col_letter", "")).upper()
        if not col_letter:
            continue
        coord = f"{col_letter}{row_no}"
        if redacted and not is_safe_excel_cell(col_letter, item.get('header')):
            cells[coord] = {
                "cell": coord,
                "col_idx": item.get("col_idx"),
                "col_letter": col_letter,
                "header": item.get("header"),
                "redacted": True,
            }
        else:
            val = item.get("value")
            if val is not None and str(val).strip() != "":
                cells[coord] = {
                    "cell": coord,
                    "col_idx": item.get("col_idx"),
                    "col_letter": col_letter,
                    "header": item.get("header"),
                    "value": val,
                }
    return cells


def query_timeline(
    *,
    track: str,
    org_code: str | None = None,
    building_id: int | None = None,
    case_fixture: str | None = None,
    audit_role: bool = False,
    redacted: bool | None = None,
    engine: Engine | None = None,
    database_url: str | None = None,
) -> TimelineResult:
    """Query published ``building_track_timeline`` with ``inspections.org_code`` isolation.

    Security boundary:
    - Non-audit callers MUST pass a concrete ``org_code``; missing, empty, ``NULL``,
      or ``'unassigned'`` raises ``PermissionError``.
    - Non-audit callers ONLY see rows where ``inspections.org_scope = 'assigned'``
      and ``inspections.org_code = :org_code``; other orgs and ``unassigned``
      (``org_code IS NULL``) are strictly hidden.
    - Known dates are sorted chronologically (``detection_date ASC, inspection_id ASC``);
      unknown dates (``detection_date IS NULL``) are returned separately.
    """
    if (building_id is None and not case_fixture) or (
        building_id is not None and case_fixture is not None
    ):
        raise ValueError("Specify exactly one of building_id or case_fixture")

    org_clean = None if org_code is None else str(org_code).strip()
    if not audit_role:
        if not org_clean or org_clean.lower() in {"null", "none", "unassigned"}:
            raise PermissionError(
                "Caller org_code is required and cannot be NULL/unassigned without --audit-role"
            )

    db_engine = engine or get_engine(database_url)
    use_redacted = (case_fixture is not None) if redacted is None else redacted
    building_alias: str | None = None

    with db_engine.connect() as conn:
        if case_fixture is not None:
            resolved_bid, building_alias = _resolve_case_fixture(conn, case_fixture)
        else:
            resolved_bid = int(building_id)  # type: ignore[arg-type]

        where_parts = [
            "t.building_id = :building_id",
            "t.track = :track",
        ]
        params: dict[str, Any] = {"building_id": resolved_bid, "track": track}

        if not audit_role:
            where_parts.append("t.org_scope = 'assigned'")
            where_parts.append("t.org_code = :org_code")
            params["org_code"] = org_clean
        elif org_clean:
            if org_clean.lower() == "unassigned":
                where_parts.append("t.org_scope = 'unassigned'")
            else:
                where_parts.append("t.org_code = :org_code")
                params["org_code"] = org_clean

        where_sql = " AND ".join(where_parts)
        rows = conn.execute(
            text(
                f"""
                SELECT
                    t.building_id,
                    t.track,
                    t.inspection_id,
                    t.detection_date,
                    t.editions_raw,
                    t.editions,
                    t.edition_era,
                    t.grade_code,
                    t.grade_raw,
                    t.source_column,
                    t.mapping_status,
                    t.defect_tags,
                    t.suggestion,
                    t.edition_matches_matrix,
                    t.mapping_version,
                    t.org_code,
                    t.org_scope,
                    t.raw_id,
                    t.sheet, t.row_no, t.payload, t.source_file, t.source_sha256
                FROM published_timeline_snapshot t
                WHERE t.publish_id = ({LATEST_TIMELINE_PUBLISH_SQL})
                  AND {where_sql}
                ORDER BY
                    (t.detection_date IS NULL) ASC,
                    t.detection_date ASC,
                    t.inspection_id ASC
                """
            ),
            params,
        ).mappings().all()

    known_events: list[TimelineEvent] = []
    unknown_events: list[TimelineEvent] = []

    for r in rows:
        det_date = r["detection_date"]
        row_no = int(r["row_no"])
        ev = TimelineEvent(
            inspection_id=None if use_redacted else str(r["inspection_id"]),
            detection_date=det_date.isoformat() if det_date is not None else None,
            track=str(r["track"]),
            grade_code=r["grade_code"],
            grade_raw=r["grade_raw"],
            source_column=r["source_column"],
            mapping_status=str(r["mapping_status"]),
            editions_raw=list(r["editions_raw"] or []),
            editions=list(r["editions"] or []),
            edition_era=r["edition_era"],
            edition_matches_matrix=r["edition_matches_matrix"],
            defect_tags=list(r["defect_tags"] or []),
            suggestion=r["suggestion"],
            org_scope=str(r["org_scope"]),
            mapping_version=str(r["mapping_version"]),
            sheet=str(r["sheet"]),
            row_no=row_no,
            source_file=str(r["source_file"]),
            source_sha256=str(r["source_sha256"]),
            raw_id=None if use_redacted else str(r["raw_id"]),
            cells=_extract_cells(r["payload"], row_no, redacted=use_redacted),
        )
        if det_date is not None:
            known_events.append(ev)
        else:
            unknown_events.append(ev)

    return TimelineResult(
        building_id=None if use_redacted else resolved_bid,
        building_alias=building_alias,
        case_fixture=case_fixture,
        track=track,
        org_filter="audit:all" if (audit_role and not org_clean) else org_clean,
        audit_role=audit_role,
        redacted=use_redacted,
        total_events=len(known_events) + len(unknown_events),
        known_date_events=known_events,
        unknown_date_events=unknown_events,
    )

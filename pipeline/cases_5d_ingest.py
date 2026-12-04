"""M1b: ingest the 4,000-row five-dimension case corpus in place.

The command is intentionally additive: it reuses the Wave-01 raw loader and
building reconciler, then enriches the existing ``inspections`` rows with the
5D profile, per-axis conclusions, conflict audits, and case chunks.  It never
truncates and never writes ``kb_embedding`` (that is M2).

Usage::

    python -m pipeline.cases_5d_ingest \
        --input data/data_small.xlsx --namespace legacy \
        --index-version case-5d-v1 [--exclude-returned-status3] [--dry-run]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import traceback
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Sequence

from sqlalchemy import Connection, Engine, text

from core.cases_5d.chunker import (
    MAX_BLOCK_CHARS,
    build_observations,
    classify_boilerplate,
    effective_len,
    extract_defect_tags,
    has_label_leakage,
    pointer_residual,
    strip_rating_clauses,
)
from core.cases_5d.columns import (
    COLUMN_SPECS,
    cell_value,
    validate_headers,
)
from core.cases_5d.conclusions import (
    AXES,
    DEFAULT_CASE_MAPPING_VERSION,
    FRESHNESS_VALUES,
    AxisConclusion,
    ConclusionInput,
    extract_conclusions,
    summarize_row_editions,
)
from core.cases_5d.gates import GateDecision, classify_row
from core.cases_5d.profile import ProfileInput, build_profile
from core.tracks.normalize import normalize_building_attrs
from pipeline.ingest.db import get_engine
from pipeline.ingest.excel import (
    inspect_excel_preflight,
    iter_excel_payload_rows,
    make_raw_id,
)
from pipeline.ingest.loader import load_excel
from pipeline.ingest.reconciler import _reconcile_building_for_row

DEFAULT_INPUT = Path("data/data_small.xlsx")
DEFAULT_REPORT = Path("data/reports/m1b_4k_ingest_summary.md")
DEFAULT_NAMESPACE = "legacy"
DEFAULT_INDEX_VERSION = "case-5d-v1"
CASE_INDEX_NAMESPACE = "case_5d_index"
CASE_INDEX_MODEL = "bge-m3"
CHUNK_BATCH_SIZE = 200
CASE_INDEX_VERSION_RE = re.compile(r"^case-5d-[a-z0-9._-]+$")

_MULTI_AF_RE = re.compile(r"[ABCD](su|se|eu)(?![A-Za-z])", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Small parsing helpers
# ---------------------------------------------------------------------------


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).replace("\ufeff", "").strip()
    if not text or text.lower() in {"nan", "none", "null", "nat", "<none>"}:
        return None
    return text


def _clean_code(value: Any) -> str | None:
    text = _clean(value)
    if text is None:
        return None
    if re.fullmatch(r"-?\d+\.0+", text):
        text = text.split(".", 1)[0]
    if text in {"-1", "/", "//", "////"}:
        return None
    return text


def _parse_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _clean(value)
    if not text:
        return None
    try:
        return datetime.fromisoformat(text[:10]).date()
    except ValueError:
        return None


def _parse_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return Decimal(str(value))
    text = _clean(value)
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _parse_area(value: Any) -> Decimal | None:
    """Areas are usable only when strictly positive; ``0`` is source noise."""
    parsed = _parse_decimal(value)
    if parsed is None or parsed <= 0:
        return None
    return parsed


def _sha256(text_value: str) -> str:
    return hashlib.sha256(text_value.encode("utf-8")).hexdigest()


def _row_from_payload(payload: Sequence[dict[str, Any]]) -> list[Any]:
    width = max(spec.index for spec in COLUMN_SPECS) + 1
    row: list[Any] = [None] * width
    for item in payload:
        index = int(item.get("col_idx", 0)) - 1
        if 0 <= index < width:
            row[index] = item.get("value")
    return row


def _building_key(
    building_id: Any,
    zhuang_id: Any,
    inspection_id: str,
    candidate_building_id: Any = None,
) -> str:
    if building_id is not None:
        return f"bldg:{building_id}"
    if candidate_building_id is not None:
        return f"bldg:{candidate_building_id}"
    if _clean(zhuang_id):
        return f"zhuang:{zhuang_id}"
    return f"insp:{inspection_id}"


# ---------------------------------------------------------------------------
# Per-row computation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ComputedRow:
    row_no: int
    raw_id: str | None
    inspection_id: str
    source_record_id: str
    decision: GateDecision
    fields: dict[str, Any]
    conclusions: dict[str, AxisConclusion]
    profile_text: str
    observations: tuple[Any, ...]
    row_tags: tuple[str, ...]
    damage_clean: str | None
    damage_leakage_stripped: bool
    damage_pointer_stripped: bool
    intercepted: bool


def _conclusion_input(row: Sequence[Any]) -> ConclusionInput:
    return ConclusionInput(
        appraisal_name=_clean(cell_value(row, "appraisal_type_name")),
        appraisal_slug=_clean(cell_value(row, "appraisal_slug")),
        project_type_name=_clean(cell_value(row, "project_type_name")),
        basis_name=_clean(cell_value(row, "basis_name")),
        basis_code=_clean_code(cell_value(row, "basis_code")),
        seismic_basis=_clean(cell_value(row, "seismic_basis")),
        conclusion_code=_clean_code(cell_value(row, "conclusion_code")),
        conclusion_name=_clean(cell_value(row, "conclusion_name")),
        conclusion_explain=_clean(cell_value(row, "conclusion_explain")),
        check_rating=_clean(cell_value(row, "check_rating_raw")),
        safety_conclusion_name=_clean(cell_value(row, "safety_conclusion_name")),
        safety_conclusion_code=_clean_code(cell_value(row, "safety_conclusion_code")),
        comprehensive_name=_clean(cell_value(row, "comprehensive_name")),
        comprehensive_code=_clean_code(cell_value(row, "comprehensive_code")),
        dangerous_name=_clean(cell_value(row, "dangerous_name")),
        dangerous_code=_clean_code(cell_value(row, "dangerous_code")),
        detection_date=_parse_date(cell_value(row, "detection_date")),
    )


def compute_row(
    row: Sequence[Any],
    *,
    row_no: int,
    raw_id: str | None,
    source_namespace: str,
    exclude_returned_status3: bool,
) -> ComputedRow:
    source_record_id = _clean(cell_value(row, "id")) or ""
    inspection_id = f"{source_namespace}:{source_record_id}"
    decision = classify_row(
        row, exclude_returned_status3=exclude_returned_status3
    )

    detection_date = _parse_date(cell_value(row, "detection_date"))
    detection_end = _parse_date(cell_value(row, "detection_end"))
    effective_date = detection_end or detection_date
    detection_year = effective_date.year if effective_date else None

    attrs = normalize_building_attrs(
        structure_type_name=cell_value(row, "structure_type_name"),
        structure_type_code=cell_value(row, "structure_type_code"),
        build_year_raw=cell_value(row, "build_year_raw"),
        floors_raw=cell_value(row, "floors_raw"),
    )
    structure_type = attrs.structure_type or _clean(
        cell_value(row, "structure_type_name")
    ) or _clean(cell_value(row, "structure_type_code"))

    basis_name = _clean(cell_value(row, "basis_name"))
    basis_code = _clean_code(cell_value(row, "basis_code"))
    seismic_basis = _clean(cell_value(row, "seismic_basis"))
    edition_summary = summarize_row_editions(
        basis_name,
        basis_code,
        seismic_basis,
        detection_date=detection_date,
    )

    conclusion_input = _conclusion_input(row)
    conclusions = extract_conclusions(conclusion_input)
    has_conclusion_wave01 = bool(
        conclusion_input.conclusion_name
        or conclusion_input.conclusion_code
        or conclusion_input.safety_conclusion_name
        or conclusion_input.safety_conclusion_code
    )
    appraisal_area = _parse_area(cell_value(row, "appraisal_area"))
    building_area = _parse_area(cell_value(row, "building_area"))
    org_code = _clean(cell_value(row, "org_code"))
    usage_status = _clean_code(cell_value(row, "usage_status"))
    return_date = _parse_date(cell_value(row, "return_date"))

    damage = _clean(cell_value(row, "damage_desc"))
    intercepted = False
    guard_saved = False
    if damage:
        intercepted, guard_saved, _, _ = classify_boilerplate(damage)
    cleaning_applies = bool(damage) and (not intercepted or guard_saved)

    damage_clean: str | None = None
    leakage_stripped = bool(damage and has_label_leakage(damage))
    pointer_stripped = False
    if cleaning_applies:
        stripped, had_rating = strip_rating_clauses(damage or "")
        before = stripped
        stripped = pointer_residual(stripped)
        pointer_stripped = effective_len(stripped) < effective_len(before)
        leakage_stripped = had_rating
        damage_clean = stripped or None

    row_tags = tuple(extract_defect_tags(damage))
    observations = tuple(
        build_observations(
            damage,
            structure_type=structure_type,
            floors_count=attrs.floors_count,
            build_year=attrs.build_year,
            build_year_era=attrs.build_year_era,
        )
    )
    profile = build_profile(
        ProfileInput(
            structure_type=structure_type,
            floors_count=attrs.floors_count,
            build_year=attrs.build_year,
            build_year_era=attrs.build_year_era,
            building_area=building_area,
            building_category=_clean(cell_value(row, "building_category_name")),
            actual_use=_clean(cell_value(row, "actual_use_name")),
            design_use=_clean(cell_value(row, "design_use")),
            appraisal_name=_clean(cell_value(row, "appraisal_type_name")),
            appraisal_slug=_clean(cell_value(row, "appraisal_slug")),
            detection_date=detection_date,
            damage_desc=damage,
        ),
        defect_tags=row_tags,
    )

    fields: dict[str, Any] = {
        "inspection_id": inspection_id,
        "source_record_id": source_record_id,
        "zhuang_id": _clean(cell_value(row, "zhuang_id")),
        "unique_code": _clean(cell_value(row, "unique_code")),
        "org_code": org_code,
        "org_scope": "assigned" if org_code else "unassigned",
        "usage_status": usage_status,
        "return_date": return_date,
        "detection_date": detection_date,
        "detection_end": detection_end,
        "effective_date": effective_date,
        "detection_year": detection_year,
        "appraisal_type": _clean(cell_value(row, "appraisal_type_code")),
        "appraisal_name": _clean(cell_value(row, "appraisal_type_name")),
        "project_type": _clean(cell_value(row, "project_type_name")),
        "appraisal_slug": _clean(cell_value(row, "appraisal_slug")),
        "appraisal_area": appraisal_area,
        "building_area": building_area,
        "damage_desc": damage,
        "conclusion_raw": _clean(cell_value(row, "conclusion_name")),
        "structure_type": structure_type,
        "build_year": attrs.build_year,
        "build_year_era": attrs.build_year_era,
        "floors_count": attrs.floors_count,
        "building_category": _clean(cell_value(row, "building_category_name")),
        "actual_use": _clean(cell_value(row, "actual_use_name")),
        "design_use": _clean(cell_value(row, "design_use")),
        "history_status": _clean(cell_value(row, "history_status")),
        "basis_raw": basis_name,
        "seismic_basis_raw": seismic_basis,
        "standard_edition_ids": list(edition_summary.edition_ids),
        "edition_era": edition_summary.edition_era,
        "damage_desc_clean": damage_clean,
        "damage_leakage_stripped": leakage_stripped,
        "damage_pointer_stripped": pointer_stripped,
        "defect_tags": list(row_tags),
        "suggestion_text": _suggestion_text(row),
        "conclusion_explain": _clean(cell_value(row, "conclusion_explain")),
        "check_rating_raw": _clean(cell_value(row, "check_rating_raw")),
        "has_mapped_conclusion": any(
            conclusion.status == "mapped" for conclusion in conclusions.values()
        ),
        "has_conclusion_wave01": has_conclusion_wave01,
    }
    return ComputedRow(
        row_no=row_no,
        raw_id=raw_id,
        inspection_id=inspection_id,
        source_record_id=source_record_id,
        decision=decision,
        fields=fields,
        conclusions=conclusions,
        profile_text=profile.text,
        observations=observations,
        row_tags=row_tags,
        damage_clean=damage_clean,
        damage_leakage_stripped=leakage_stripped,
        damage_pointer_stripped=pointer_stripped,
        intercepted=intercepted,
    )


def _suggestion_text(row: Sequence[Any]) -> str | None:
    parts = [
        _clean(cell_value(row, key))
        for key in ("suggestion_conclusion", "suggestion", "suggestion_name")
    ]
    text = "；".join(part for part in parts if part)
    return text or None


# ---------------------------------------------------------------------------
# Write layer
# ---------------------------------------------------------------------------


def _assert_case_publish_safe(
    conn: Connection,
    *,
    index_version: str,
    publish_id: int,
    status: str,
) -> None:
    """Fail closed before reusing an existing case index version.

    A case index may only be rewritten while it is still ``draft`` and still
    points at the case-only publish namespace; otherwise the caller must bump
    ``--index-version`` instead of silently mutating a published corpus.
    """
    if status != "draft":
        raise ValueError(
            "refusing to reuse existing wave03_index: "
            f"index_version={index_version!r} publish_id={publish_id} "
            f"status={status!r} (required 'draft')"
        )

    namespace = conn.scalar(
        text(
            """
            SELECT b.source_namespace
            FROM governance_publish p
            JOIN import_batch b ON b.batch_id = p.batch_id
            WHERE p.publish_id = :pid
            """
        ),
        {"pid": publish_id},
    )
    if namespace != CASE_INDEX_NAMESPACE:
        raise ValueError(
            "refusing to reuse existing wave03_index: "
            f"index_version={index_version!r} publish_id={publish_id} "
            f"governance_publish.import_batch.source_namespace={namespace!r} "
            f"(required {CASE_INDEX_NAMESPACE!r})"
        )

    standard_chunks = conn.scalar(
        text(
            """
            SELECT count(*) FROM kb_chunk
            WHERE index_version = :iv AND corpus = 'standard'
            """
        ),
        {"iv": index_version},
    )
    if standard_chunks:
        raise ValueError(
            "refusing to reuse existing wave03_index: "
            f"index_version={index_version!r} publish_id={publish_id} "
            f"has {int(standard_chunks)} kb_chunk rows with corpus='standard' "
            "(required 0)"
        )

    snapshot_rows = conn.scalar(
        text(
            """
            SELECT count(*) FROM published_timeline_snapshot
            WHERE publish_id = :pid
            """
        ),
        {"pid": publish_id},
    )
    if snapshot_rows:
        raise ValueError(
            "refusing to reuse existing wave03_index: "
            f"index_version={index_version!r} publish_id={publish_id} "
            f"has {int(snapshot_rows)} published_timeline_snapshot rows "
            "(required 0)"
        )


def _ensure_case_publish(
    conn: Connection, index_version: str
) -> tuple[int, int]:
    """Return ``(case_batch_id, publish_id)`` for the case-only index.

    The publish is deliberately ``superseded`` (the schema has no ``draft``
    status): it has no ``published_timeline_snapshot`` rows, so
    ``resolve_active_publish_id`` can never select it.  ``wave03_index`` carries
    the real ``draft`` lifecycle.
    """
    sha = _sha256(f"case-5d-index:{index_version}")
    batch_id = conn.scalar(
        text(
            """
            SELECT batch_id FROM import_batch
            WHERE source_namespace = :ns
              AND source_sha256 = :sha
              AND COALESCE(mapping_version, '') = :mv
            ORDER BY batch_id ASC LIMIT 1
            """
        ),
        {"ns": CASE_INDEX_NAMESPACE, "sha": sha, "mv": index_version},
    )
    if batch_id is None:
        batch_id = conn.scalar(
            text(
                """
                INSERT INTO import_batch (
                    source_file, source_namespace, source_sha256,
                    source_size, row_count, mapping_version, status, imported_by
                )
                VALUES (
                    'case-5d-index', :ns, :sha, 0, 0, :mv, 'governed',
                    'cases_5d_ingest'
                )
                RETURNING batch_id
                """
            ),
            {"ns": CASE_INDEX_NAMESPACE, "sha": sha, "mv": index_version},
        )
    batch_id = int(batch_id)

    publish_id = conn.scalar(
        text(
            """
            SELECT publish_id FROM governance_publish
            WHERE batch_id = :bid AND mapping_version = :mv
            ORDER BY publish_id DESC LIMIT 1
            """
        ),
        {"bid": batch_id, "mv": index_version},
    )
    if publish_id is None:
        publish_id = conn.scalar(
            text(
                """
                INSERT INTO governance_publish (
                    batch_id, mapping_version, status, stats
                )
                VALUES (
                    :bid, :mv, 'superseded', CAST(:stats AS jsonb)
                )
                RETURNING publish_id
                """
            ),
            {
                "bid": batch_id,
                "mv": index_version,
                "stats": json.dumps(
                    {"corpus": "case", "index_version": index_version}
                ),
            },
        )
    publish_id = int(publish_id)

    index_row = conn.execute(
        text(
            """
            SELECT publish_id, status FROM wave03_index
            WHERE index_version = :iv
            ORDER BY publish_id DESC LIMIT 1
            """
        ),
        {"iv": index_version},
    ).mappings().first()
    if index_row is not None:
        existing_publish_id = int(index_row["publish_id"])
        _assert_case_publish_safe(
            conn,
            index_version=index_version,
            publish_id=existing_publish_id,
            status=str(index_row["status"]),
        )
        return batch_id, existing_publish_id

    fingerprints = {
        key: _sha256(f"{index_version}:{key}")
        for key in ("extractor", "dictionary", "clauses", "model", "manifest")
    }
    conn.execute(
        text(
            """
            INSERT INTO wave03_index (
                index_version, publish_id, model, fingerprints, status
            )
            VALUES (
                :iv, :pid, :model, CAST(:fp AS jsonb), 'draft'
            )
            """
        ),
        {
            "iv": index_version,
            "pid": publish_id,
            "model": CASE_INDEX_MODEL,
            "fp": json.dumps(fingerprints),
        },
    )
    return batch_id, publish_id


def _upsert_inspection(
    conn: Connection,
    *,
    computed: ComputedRow,
    raw_batch_id: int,
    raw_id: str | None,
    source_namespace: str,
    building_id: int | None,
) -> None:
    f = computed.fields
    conn.execute(
        text(
            """
            INSERT INTO inspections (
                inspection_id, building_id, batch_id, source_namespace, source_record_id,
                detection_date, detection_end, appraisal_type, appraisal_name, project_type,
                appraisal_area, damage_desc, damage_boilerplate, conclusion_raw, has_conclusion,
                status, org_code, org_scope, raw_id,
                ingest_status, usage_status, return_date, zhuang_id, unique_code,
                structure_type, build_year, build_year_era, floors_count,
                building_category, building_area, actual_use, design_use, history_status,
                appraisal_slug, effective_date, detection_year,
                basis_raw, seismic_basis_raw, standard_edition_ids, edition_era,
                has_mapped_conclusion, damage_desc_clean, damage_leakage_stripped,
                damage_pointer_stripped, defect_tags, suggestion_text,
                conclusion_explain, check_rating_raw
            )
            VALUES (
                :inspection_id, :building_id, :batch_id, :source_namespace, :source_record_id,
                :detection_date, :detection_end, :appraisal_type, :appraisal_name, :project_type,
                :appraisal_area, :damage_desc, :damage_boilerplate, :conclusion_raw, :has_conclusion,
                'active', :org_code, :org_scope, :raw_id,
                :ingest_status, :usage_status, :return_date, :zhuang_id, :unique_code,
                :structure_type, :build_year, :build_year_era, :floors_count,
                :building_category, :building_area, :actual_use, :design_use, :history_status,
                :appraisal_slug, :effective_date, :detection_year,
                :basis_raw, :seismic_basis_raw, CAST(:standard_edition_ids AS text[]), :edition_era,
                :has_mapped_conclusion, :damage_desc_clean, :damage_leakage_stripped,
                :damage_pointer_stripped, CAST(:defect_tags AS text[]), :suggestion_text,
                :conclusion_explain, :check_rating_raw
            )
            ON CONFLICT (inspection_id) DO UPDATE SET
                building_id = COALESCE(EXCLUDED.building_id, inspections.building_id),
                batch_id = EXCLUDED.batch_id,
                detection_date = EXCLUDED.detection_date,
                detection_end = EXCLUDED.detection_end,
                appraisal_type = EXCLUDED.appraisal_type,
                appraisal_name = EXCLUDED.appraisal_name,
                project_type = EXCLUDED.project_type,
                appraisal_area = EXCLUDED.appraisal_area,
                damage_desc = EXCLUDED.damage_desc,
                damage_boilerplate = EXCLUDED.damage_boilerplate,
                conclusion_raw = EXCLUDED.conclusion_raw,
                has_conclusion = EXCLUDED.has_conclusion,
                org_code = EXCLUDED.org_code,
                org_scope = EXCLUDED.org_scope,
                raw_id = EXCLUDED.raw_id,
                ingest_status = EXCLUDED.ingest_status,
                usage_status = EXCLUDED.usage_status,
                return_date = EXCLUDED.return_date,
                zhuang_id = EXCLUDED.zhuang_id,
                unique_code = EXCLUDED.unique_code,
                structure_type = EXCLUDED.structure_type,
                build_year = EXCLUDED.build_year,
                build_year_era = EXCLUDED.build_year_era,
                floors_count = EXCLUDED.floors_count,
                building_category = EXCLUDED.building_category,
                building_area = EXCLUDED.building_area,
                actual_use = EXCLUDED.actual_use,
                design_use = EXCLUDED.design_use,
                history_status = EXCLUDED.history_status,
                appraisal_slug = EXCLUDED.appraisal_slug,
                effective_date = EXCLUDED.effective_date,
                detection_year = EXCLUDED.detection_year,
                basis_raw = EXCLUDED.basis_raw,
                seismic_basis_raw = EXCLUDED.seismic_basis_raw,
                standard_edition_ids = EXCLUDED.standard_edition_ids,
                edition_era = EXCLUDED.edition_era,
                has_mapped_conclusion = EXCLUDED.has_mapped_conclusion,
                damage_desc_clean = EXCLUDED.damage_desc_clean,
                damage_leakage_stripped = EXCLUDED.damage_leakage_stripped,
                damage_pointer_stripped = EXCLUDED.damage_pointer_stripped,
                defect_tags = EXCLUDED.defect_tags,
                suggestion_text = EXCLUDED.suggestion_text,
                conclusion_explain = EXCLUDED.conclusion_explain,
                check_rating_raw = EXCLUDED.check_rating_raw,
                updated_at = now()
            """
        ),
        {
            **f,
            "building_id": building_id,
            "batch_id": raw_batch_id,
            "source_namespace": source_namespace,
            "raw_id": raw_id,
            "ingest_status": computed.decision.ingest_status,
            "damage_boilerplate": computed.intercepted,
            "has_conclusion": f["has_conclusion_wave01"],
        },
    )

    # One provenance row per (namespace, record); a replacement workbook moves
    # the raw_id/batch pointer instead of inserting a duplicate.
    updated = conn.execute(
        text(
            """
            UPDATE inspection_source
            SET raw_id = :raw_id, batch_id = :batch_id
            WHERE source_namespace = :ns AND source_record_id = :rec
            """
        ),
        {
            "raw_id": raw_id,
            "batch_id": raw_batch_id,
            "ns": source_namespace,
            "rec": computed.source_record_id,
        },
    ).rowcount
    if not updated:
        conn.execute(
            text(
                """
                INSERT INTO inspection_source (
                    source_namespace, source_record_id, inspection_id, raw_id, batch_id
                )
                VALUES (:ns, :rec, :iid, :raw_id, :batch_id)
                ON CONFLICT (inspection_id, raw_id) DO NOTHING
                """
            ),
            {
                "ns": source_namespace,
                "rec": computed.source_record_id,
                "iid": computed.inspection_id,
                "raw_id": raw_id,
                "batch_id": raw_batch_id,
            },
        )

    revision_blob = json.dumps(
        {
            "inspection_id": computed.inspection_id,
            "ingest_status": computed.decision.ingest_status,
            "conclusions": {
                axis: (item.status, item.grade_code)
                for axis, item in computed.conclusions.items()
            },
            "defect_tags": list(computed.row_tags),
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    conn.execute(
        text(
            """
            INSERT INTO inspection_revision (
                inspection_id, batch_id, raw_id, content_sha256, diff_summary
            )
            VALUES (:iid, :batch_id, :raw_id, :sha, CAST(:diff AS jsonb))
            ON CONFLICT (inspection_id, batch_id, content_sha256) DO NOTHING
            """
        ),
        {
            "iid": computed.inspection_id,
            "batch_id": raw_batch_id,
            "raw_id": raw_id,
            "sha": _sha256(revision_blob),
            "diff": json.dumps(
                {"event": "cases_5d_ingest", "status": computed.decision.ingest_status}
            ),
        },
    )


def _write_conclusions(
    conn: Connection,
    computed: ComputedRow,
    *,
    mapping_version: str,
) -> None:
    conn.execute(
        text("DELETE FROM inspection_conclusions WHERE inspection_id = :iid"),
        {"iid": computed.inspection_id},
    )
    for axis in AXES:
        conclusion = computed.conclusions.get(axis)
        if conclusion is None:
            continue
        conn.execute(
            text(
                """
                INSERT INTO inspection_conclusions (
                    inspection_id, axis, status, grade_code, grade_level, grade_raw,
                    source_column, edition_id, edition_freshness, vote_eligible,
                    conflict_group_id, mapping_version, updated_at
                )
                VALUES (
                    :iid, :axis, :status, :grade_code, :grade_level, :grade_raw,
                    :source_column, :edition_id, :freshness, :vote_eligible,
                    NULL, :mapping_version, now()
                )
                """
            ),
            {
                "iid": computed.inspection_id,
                "axis": axis,
                "status": conclusion.status,
                "grade_code": conclusion.grade_code,
                "grade_level": conclusion.grade_level,
                "grade_raw": conclusion.grade_raw,
                "source_column": conclusion.source_column,
                "edition_id": conclusion.edition_id,
                "freshness": conclusion.edition_freshness,
                "vote_eligible": conclusion.status == "mapped",
                "mapping_version": mapping_version,
            },
        )


def _chunk_rows(
    computed: ComputedRow,
    *,
    publish_id: int,
    index_version: str,
) -> list[dict[str, Any]]:
    f = computed.fields
    building_id = f.get("building_id")
    common = {
        "index_version": index_version,
        "publish_id": publish_id,
        "corpus": "case",
        "source_id": computed.inspection_id,
        "inspection_id": computed.inspection_id,
        "track": None,
        "building_id": building_id,
        "org_code": f.get("org_code"),
        "org_scope": f.get("org_scope"),
        "detection_date": f.get("detection_date"),
        "effective_date": f.get("effective_date"),
        "detection_year": f.get("detection_year"),
        "edition_era": f.get("edition_era"),
        "structure_type": f.get("structure_type"),
        "build_year": f.get("build_year"),
        "floors_count": f.get("floors_count"),
        "appraisal_slug": f.get("appraisal_slug"),
        "citable": False,
        "active": True,
    }
    rows: list[dict[str, Any]] = []

    profile_text = computed.profile_text
    rows.append(
        {
            **common,
            "view": "profile",
            "fragment_no": 0,
            "content": profile_text,
            "display_content": profile_text,
            "defect_tags": list(computed.row_tags),
            "locator": json.dumps(
                {
                    "inspection_id": computed.inspection_id,
                    "source_column": "profile",
                    "block_index": 0,
                    "raw_id": computed.raw_id,
                    "row_no": computed.row_no,
                },
                ensure_ascii=False,
            ),
        }
    )
    for index, observation in enumerate(computed.observations):
        rows.append(
            {
                **common,
                "view": "observation",
                "fragment_no": index,
                "content": observation.content,
                "display_content": observation.display_content,
                "defect_tags": extract_defect_tags(observation.display_content),
                "locator": json.dumps(
                    {
                        "inspection_id": computed.inspection_id,
                        "source_column": "AD",
                        "block_index": observation.block_index,
                        "raw_id": computed.raw_id,
                        "row_no": computed.row_no,
                    },
                    ensure_ascii=False,
                ),
            }
        )
    for row in rows:
        row["content_sha256"] = _sha256(row["content"])
    return rows


def _write_chunks(
    conn: Connection,
    computed: ComputedRow,
    *,
    publish_id: int,
    index_version: str,
) -> int:
    conn.execute(
        text(
            """
            DELETE FROM kb_chunk
            WHERE corpus = 'case'
              AND index_version = :iv
              AND inspection_id = :iid
            """
        ),
        {"iv": index_version, "iid": computed.inspection_id},
    )
    rows = _chunk_rows(
        computed, publish_id=publish_id, index_version=index_version
    )
    for row in rows:
        conn.execute(
            text(
                """
                INSERT INTO kb_chunk (
                    index_version, publish_id, corpus, source_id, view, fragment_no,
                    inspection_id, track, building_id, org_code, org_scope,
                    detection_date, effective_date, detection_year, edition_era,
                    structure_type, build_year, floors_count, defect_tags,
                    appraisal_slug, display_content, citable, content,
                    content_sha256, locator, active
                )
                VALUES (
                    :index_version, :publish_id, :corpus, :source_id, :view, :fragment_no,
                    :inspection_id, :track, :building_id, :org_code, :org_scope,
                    :detection_date, :effective_date, :detection_year, :edition_era,
                    :structure_type, :build_year, :floors_count,
                    CAST(:defect_tags AS text[]),
                    :appraisal_slug, :display_content, :citable, :content,
                    :content_sha256, CAST(:locator AS jsonb), :active
                )
                """
            ),
            row,
        )
    return len(rows)


def _delete_case_artifacts(
    conn: Connection, inspection_id: str, index_version: str
) -> None:
    conn.execute(
        text("DELETE FROM inspection_conclusions WHERE inspection_id = :iid"),
        {"iid": inspection_id},
    )
    conn.execute(
        text(
            """
            DELETE FROM kb_chunk
            WHERE corpus = 'case'
              AND index_version = :iv
              AND inspection_id = :iid
            """
        ),
        {"iv": index_version, "iid": inspection_id},
    )


# ---------------------------------------------------------------------------
# Conflict audit
# ---------------------------------------------------------------------------


def _reconcile_one_building(
    conn: Connection,
    *,
    computed: ComputedRow,
    row: Sequence[Any],
    raw_batch_id: int,
    raw_id: str | None,
    source_namespace: str,
    existing_building_id: int | None,
) -> int | None:
    zhuang_id = computed.fields.get("zhuang_id")
    if not zhuang_id:
        return existing_building_id
    attrs = normalize_building_attrs(
        structure_type_name=cell_value(row, "structure_type_name"),
        structure_type_code=cell_value(row, "structure_type_code"),
        build_year_raw=cell_value(row, "build_year_raw"),
        floors_raw=cell_value(row, "floors_raw"),
    )
    meta = {
        "building_category": computed.fields.get("building_category"),
        "building_area": computed.fields.get("building_area"),
        "design_use": computed.fields.get("design_use"),
        "actual_use": computed.fields.get("actual_use"),
        "seismic_intensity": _clean(cell_value(row, "seismic_intensity")),
        "seismic_category": _clean(cell_value(row, "seismic_category")),
    }
    building_id, _status, _reason, _conflict_id, _new, _backfill, _cnew = (
        _reconcile_building_for_row(
            conn,
            raw_id=raw_id or computed.inspection_id,
            batch_id=raw_batch_id,
            source_namespace=source_namespace,
            zhuang_id=str(zhuang_id),
            unique_code=computed.fields.get("unique_code"),
            org_code=computed.fields.get("org_code"),
            attrs=attrs,
            meta=meta,
            detection_date=computed.fields.get("detection_date"),
        )
    )
    return building_id or existing_building_id


def _detect_conflicts(
    conn: Connection,
    *,
    source_namespace: str,
    case_batch_id: int,
) -> dict[str, Any]:
    """Rebuild identity and same-day audits for the namespace deterministically."""
    conn.execute(
        text("DELETE FROM case_conflict_audit WHERE batch_id = :bid"),
        {"bid": case_batch_id},
    )

    active_rows = conn.execute(
        text(
            """
            SELECT i.inspection_id, i.building_id, i.zhuang_id, i.detection_date,
                   i.raw_id,
                   CAST(NULLIF(q.detail->>'candidate_building_id', '') AS bigint)
                       AS candidate_building_id
            FROM inspections i
            LEFT JOIN building_conflict_queue q
              ON q.raw_id = i.raw_id
             AND q.conflict_type = 'attr_mismatch'
            WHERE i.source_namespace = :ns AND i.ingest_status = 'active'
            ORDER BY i.inspection_id
            """
        ),
        {"ns": source_namespace},
    ).mappings().all()
    by_key = {
        row["inspection_id"]: _building_key(
            row["building_id"],
            row["zhuang_id"],
            row["inspection_id"],
            row["candidate_building_id"],
        )
        for row in active_rows
    }

    conflict_ids = {
        int(row["building_id"])
        for row in conn.execute(
            text(
                """
                SELECT building_id
                FROM buildings
                WHERE source_namespace = :ns AND identity_conflict = true
                """
            ),
            {"ns": source_namespace},
        ).mappings()
    }

    # Identity groups keep two member sets strictly separate: known buildings
    # already flagged identity_conflict, and every unresolved (building_id IS
    # NULL) active row.  A pending row is never folded into a known building's
    # group, so the pending update cannot disable a reconciled building's axes.
    identity_groups_known: dict[str, list[str]] = defaultdict(list)
    identity_groups_pending: dict[str, list[str]] = defaultdict(list)
    for row in active_rows:
        building_id = row["building_id"]
        inspection_id = row["inspection_id"]
        building_key = by_key[inspection_id]
        if building_id is None:
            if inspection_id not in identity_groups_pending[building_key]:
                identity_groups_pending[building_key].append(inspection_id)
        elif int(building_id) in conflict_ids:
            if inspection_id not in identity_groups_known[building_key]:
                identity_groups_known[building_key].append(inspection_id)

    identity_groups_written = 0
    for reason, identity_groups in (
        ("buildings.identity_conflict", identity_groups_known),
        ("building_id IS NULL", identity_groups_pending),
    ):
        for building_key, inspection_ids in sorted(identity_groups.items()):
            group_id = conn.scalar(
                text(
                    """
                    INSERT INTO case_conflict_audit (
                        batch_id, conflict_type, building_key, detection_date, axis,
                        inspection_ids, grades, detail, review_status
                    )
                    VALUES (
                        :bid, 'identity_conflict', :building_key, NULL, NULL,
                        CAST(:ids AS text[]), '{}'::text[], CAST(:detail AS jsonb), 'pending'
                    )
                    RETURNING conflict_group_id
                    """
                ),
                {
                    "bid": case_batch_id,
                    "building_key": building_key,
                    "ids": inspection_ids,
                    "detail": json.dumps(
                        {
                            "reason": reason,
                            "inspection_count": len(inspection_ids),
                        },
                        ensure_ascii=False,
                    ),
                },
            )
            conn.execute(
                text(
                    """
                    UPDATE inspection_conclusions
                    SET vote_eligible = false, conflict_group_id = :gid, updated_at = now()
                    WHERE inspection_id = ANY(CAST(:ids AS text[]))
                    """
                ),
                {"gid": group_id, "ids": inspection_ids},
            )
            identity_groups_written += 1

    mapped = conn.execute(
        text(
            """
            SELECT i.inspection_id, i.building_id, i.zhuang_id, i.detection_date,
                   i.raw_id,
                   CAST(NULLIF(q.detail->>'candidate_building_id', '') AS bigint)
                       AS candidate_building_id,
                   c.axis, c.grade_code
            FROM inspections i
            JOIN inspection_conclusions c ON c.inspection_id = i.inspection_id
            LEFT JOIN building_conflict_queue q
              ON q.raw_id = i.raw_id
             AND q.conflict_type = 'attr_mismatch'
            WHERE i.source_namespace = :ns
              AND i.ingest_status = 'active'
              AND c.status = 'mapped'
              AND i.detection_date IS NOT NULL
            ORDER BY i.inspection_id, c.axis
            """
        ),
        {"ns": source_namespace},
    ).mappings().all()

    groups: dict[tuple[str, date, str], set[str]] = defaultdict(set)
    members: dict[tuple[str, date, str], list[str]] = defaultdict(list)
    zhuang_groups: dict[tuple[str, date, str], set[str]] = defaultdict(set)
    zhuang_members: dict[tuple[str, date, str], list[str]] = defaultdict(list)
    for row in mapped:
        key = (
            _building_key(
                row["building_id"],
                row["zhuang_id"],
                row["inspection_id"],
                row["candidate_building_id"],
            ),
            row["detection_date"],
            row["axis"],
        )
        if row["grade_code"]:
            groups[key].add(row["grade_code"])
        if row["inspection_id"] not in members[key]:
            members[key].append(row["inspection_id"])
        if row["zhuang_id"]:
            zkey = (str(row["zhuang_id"]), row["detection_date"], row["axis"])
            if row["grade_code"]:
                zhuang_groups[zkey].add(row["grade_code"])
            if row["inspection_id"] not in zhuang_members[zkey]:
                zhuang_members[zkey].append(row["inspection_id"])

    zhuang_conflict_groups = sum(
        1
        for key, grades in zhuang_groups.items()
        if len(grades) >= 2 and len(zhuang_members[key]) >= 2
    )
    zhuang_date_counts: Counter = Counter(
        (str(row["zhuang_id"]), row["detection_date"])
        for row in active_rows
        if row["zhuang_id"] is not None and row["detection_date"] is not None
    )
    all_zhuang_date_groups = sum(
        1 for count in zhuang_date_counts.values() if count >= 2
    )
    all_zhuang_date_rows = sum(
        count for count in zhuang_date_counts.values() if count >= 2
    )

    same_day_written = 0
    affected_axes: Counter = Counter()
    for (building_key, detection_date, axis), grades in sorted(
        groups.items(), key=lambda item: (item[0][0], item[0][1], item[0][2])
    ):
        if len(grades) < 2 or len(members[(building_key, detection_date, axis)]) < 2:
            continue
        inspection_ids = sorted(members[(building_key, detection_date, axis)])
        grade_list = sorted(grades)
        group_id = conn.scalar(
            text(
                """
                INSERT INTO case_conflict_audit (
                    batch_id, conflict_type, building_key, detection_date, axis,
                    inspection_ids, grades, detail, review_status
                )
                VALUES (
                    :bid, 'same_day_axis_conflict', :building_key, :detection_date, :axis,
                    CAST(:ids AS text[]), CAST(:grades AS text[]),
                    CAST(:detail AS jsonb), 'pending'
                )
                RETURNING conflict_group_id
                """
            ),
            {
                "bid": case_batch_id,
                "building_key": building_key,
                "detection_date": detection_date,
                "axis": axis,
                "ids": inspection_ids,
                "grades": grade_list,
                "detail": json.dumps(
                    {
                        "grades": grade_list,
                        "inspection_ids": inspection_ids,
                        "grouping_key": "detection_date(K)",
                    },
                    ensure_ascii=False,
                ),
            },
        )
        conn.execute(
            text(
                """
                UPDATE inspection_conclusions
                SET vote_eligible = false, conflict_group_id = :gid, updated_at = now()
                WHERE inspection_id = ANY(CAST(:ids AS text[]))
                  AND axis = :axis
                """
            ),
            {"gid": group_id, "ids": inspection_ids, "axis": axis},
        )
        same_day_written += 1
        affected_axes[axis] += 1

    return {
        "identity_groups": identity_groups_written,
        "pending_identity": len(identity_groups_pending),
        "same_day_groups": same_day_written,
        "same_day_groups_by_zhuang": zhuang_conflict_groups,
        "same_day_groups_all_zhuang": all_zhuang_date_groups,
        "same_day_rows_all_zhuang": all_zhuang_date_rows,
        "same_day_axes": dict(affected_axes),
        "active_rows": len(active_rows),
        "conflict_buildings": len(conflict_ids),
    }


# ---------------------------------------------------------------------------
# Report / statistics
# ---------------------------------------------------------------------------


@dataclass
class RunStats:
    rows: int = 0
    partitions: Counter = field(default_factory=Counter)
    raw_nonempty: Counter = field(default_factory=Counter)
    normalized_usable: Counter = field(default_factory=Counter)
    plan_reference: Counter = field(default_factory=Counter)
    multi_value_af: list[dict[str, Any]] = field(default_factory=list)
    axis_status: Counter = field(default_factory=Counter)
    freshness: Counter = field(default_factory=Counter)
    chunks_written: int = 0

    def observe_row(self, computed: ComputedRow, row: Sequence[Any]) -> None:
        self.rows += 1
        self.partitions[computed.decision.ingest_status] += 1
        if not computed.decision.is_active:
            return
        raw_checks = {
            "build_year": cell_value(row, "build_year_raw"),
            "floors_count": cell_value(row, "floors_raw"),
            "structure_type": cell_value(row, "structure_type_name")
            or cell_value(row, "structure_type_code"),
            "building_area_S": cell_value(row, "building_area"),
            "appraisal_area_J": cell_value(row, "appraisal_area"),
            "detection_end_BS": cell_value(row, "detection_end"),
        }
        for key, value in raw_checks.items():
            if _clean(value) is not None:
                self.raw_nonempty[key] += 1
        normalized = {
            "build_year": computed.fields.get("build_year"),
            "floors_count": computed.fields.get("floors_count"),
            "structure_type": computed.fields.get("structure_type"),
            "building_area_S": computed.fields.get("building_area"),
            "appraisal_area_J": computed.fields.get("appraisal_area"),
            "detection_end_BS": computed.fields.get("detection_end"),
        }
        for key, value in normalized.items():
            if value is not None:
                self.normalized_usable[key] += 1
        # Reference counts matching the plan's earlier measurement口径.
        floors_raw = str(cell_value(row, "floors_raw") or "").strip()
        if re.fullmatch(r"\d+(?:\.0+)?", floors_raw):
            numeric = int(float(floors_raw))
            if 1 <= numeric <= 150:
                self.plan_reference["floors_count"] += 1
        year_raw = str(cell_value(row, "build_year_raw") or "")
        if re.search(r"(?<!\d)(1[89]\d{2}|20[0-3]\d)(?!\d)", year_raw):
            self.plan_reference["build_year"] += 1
        for axis, conclusion in computed.conclusions.items():
            self.axis_status[(axis, conclusion.status)] += 1
            if conclusion.status == "mapped":
                self.freshness[(axis, conclusion.edition_freshness)] += 1
        af_text = _clean(cell_value(row, "conclusion_name")) or ""
        axes = {match[0].lower() for match in _MULTI_AF_RE.findall(af_text)}
        if len(axes) >= 2:
            self.multi_value_af.append(
                {
                    "inspection_id": computed.inspection_id,
                    "axes": sorted(axes),
                    "decision": computed.decision.ingest_status,
                    "mapped": {
                        axis: item.grade_code
                        for axis, item in computed.conclusions.items()
                        if item.status == "mapped"
                    },
                    "conflict": [
                        axis
                        for axis, item in computed.conclusions.items()
                        if item.status == "conflict"
                    ],
                    "text": af_text[:240],
                }
            )


def _percent(numerator: int, denominator: int) -> str:
    if not denominator:
        return "-"
    return f"{100.0 * numerator / denominator:.2f}%"


def _scan_chunks(conn: Connection, index_version: str) -> dict[str, int]:
    rows = conn.execute(
        text(
            """
            SELECT chunk_id, content, display_content
            FROM kb_chunk
            WHERE corpus = 'case' AND index_version = :iv
            """
        ),
        {"iv": index_version},
    ).mappings().all()
    leakage = 0
    pointer_only = 0
    overlong = 0
    display_missing = 0
    for row in rows:
        content = str(row["content"] or "")
        display = str(row["display_content"] or "")
        if has_label_leakage(content):
            leakage += 1
        # The semantic block is display_content; the index body may add a short
        # house header.  A source block over 450 chars is the real violation.
        if len(display) > MAX_BLOCK_CHARS:
            overlong += 1
        if not row["display_content"]:
            display_missing += 1
        for line in content.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if re.search(r"(?:详见|参见|见报告|见附件|见正文)", stripped):
                residual = pointer_residual(stripped)
                if effective_len(residual) < 10:
                    pointer_only += 1
    return {
        "chunks": len(rows),
        "rating_leakage": leakage,
        "pointer_only": pointer_only,
        "overlong": overlong,
        "display_missing": display_missing,
    }


def _axis_report(conn: Connection, source_namespace: str) -> dict[str, Any]:
    rows = conn.execute(
        text(
            """
            SELECT c.axis, c.status, c.edition_freshness,
                   count(*) AS n,
                   count(*) FILTER (WHERE c.vote_eligible) AS votes
            FROM inspection_conclusions c
            JOIN inspections i ON i.inspection_id = c.inspection_id
            WHERE i.source_namespace = :ns AND i.ingest_status = 'active'
            GROUP BY c.axis, c.status, c.edition_freshness
            ORDER BY c.axis, c.status, c.edition_freshness
            """
        ),
        {"ns": source_namespace},
    ).mappings().all()
    per_axis: dict[str, dict[str, Any]] = {
        axis: {
            "mapped": 0,
            "unmapped": 0,
            "missing": 0,
            "conflict": 0,
            "vote_eligible": 0,
            "current": 0,
            "legacy": 0,
            "unknown": 0,
        }
        for axis in AXES
    }
    for row in rows:
        bucket = per_axis[row["axis"]]
        bucket[row["status"]] = bucket.get(row["status"], 0) + int(row["n"])
        if row["status"] == "mapped":
            bucket["vote_eligible"] += int(row["votes"])
            bucket[row["edition_freshness"]] += int(row["n"])
    for bucket in per_axis.values():
        total = bucket["current"] + bucket["legacy"] + bucket["unknown"]
        bucket["mapped_total"] = total
    return per_axis


def _conflict_report(conn: Connection, case_batch_id: int) -> dict[str, Any]:
    rows = conn.execute(
        text(
            """
            SELECT conflict_type, count(*) AS groups,
                   count(*) FILTER (WHERE review_status = 'pending') AS pending,
                   coalesce(sum(cardinality(inspection_ids)), 0) AS rows
            FROM case_conflict_audit
            WHERE batch_id = :bid
            GROUP BY conflict_type
            ORDER BY conflict_type
            """
        ),
        {"bid": case_batch_id},
    ).mappings().all()
    return {row["conflict_type"]: dict(row) for row in rows}


def _write_report(
    path: Path,
    *,
    input_path: Path,
    source_namespace: str,
    index_version: str,
    raw_batch_id: int,
    case_batch_id: int,
    publish_id: int,
    stats: RunStats,
    partitions: dict[str, int],
    axis_stats: dict[str, Any],
    conflicts: dict[str, Any],
    conflict_stats: dict[str, Any],
    chunk_scan: dict[str, int],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    lines.append("# M1b 4,000 条五维案例入库核验报告")
    lines.append("")
    lines.append(f"- 输入：`{input_path}`")
    lines.append(f"- 命名空间：`{source_namespace}`")
    lines.append(f"- 案例索引：`{index_version}`")
    lines.append(f"- raw batch：`{raw_batch_id}`；案例发布 batch：`{case_batch_id}`；publish_id：`{publish_id}`")
    lines.append("")
    lines.append("## 1. 互斥分区")
    lines.append("")
    lines.append("| ingest_status | 行数 |")
    lines.append("|---|---:|")
    for status in (
        "active",
        "excluded_shell",
        "excluded_inactive",
        "excluded_returned",
    ):
        lines.append(f"| {status} | {partitions.get(status, 0)} |")
    lines.append(f"| **合计** | **{sum(partitions.values())}** |")
    lines.append("")
    lines.append("## 2. 字段双口径")
    lines.append("")
    lines.append("| 字段 | 原始非空 | 原始非空率 | 归一化可用 | 归一化可用率 | 方案口径参考 | 参考率 |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    labels = {
        "build_year": "建造年代（P）",
        "floors_count": "层数（I）",
        "structure_type": "结构类型（N/O）",
        "building_area_S": "建筑面积（S）",
        "appraisal_area_J": "鉴定面积（J）",
        "detection_end_BS": "检测结束日期（BS）",
    }
    active_rows = partitions.get("active", 0)
    lines.append(f"口径：{active_rows} 条 active 行；原始非空率与归一化可用率均以此为分母。")
    lines.append("")
    for key, label in labels.items():
        raw = stats.raw_nonempty.get(key, 0)
        usable = stats.normalized_usable.get(key, 0)
        reference = stats.plan_reference.get(key, usable)
        lines.append(
            f"| {label} | {raw} | {_percent(raw, active_rows)} | "
            f"{usable} | {_percent(usable, active_rows)} | "
            f"{reference} | {_percent(reference, active_rows)} |"
        )
    lines.append("")
    lines.append(
        "归一化口径：使用 `core.tracks.normalize`（层数包含“2层/地上三层/地下一层、地上五层”等写法），"
        "因此层数可用率高于方案早期仅纯数字口径的 90.4% 参考值；建造年代对年代/区间/多值保持不可解析，"
        "不做猜测；面积类以 >0 为可用（S 13 行、J 168 行的源值 0 计为不可用）。"
    )
    lines.append("")
    lines.append("## 3. 8 轴结论")
    lines.append("")
    lines.append("| 轴 | mapped | unmapped | missing | conflict | vote_eligible | current | legacy | unknown |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for axis in AXES:
        bucket = axis_stats[axis]
        lines.append(
            f"| {axis} | {bucket['mapped']} | {bucket['unmapped']} | "
            f"{bucket['missing']} | {bucket['conflict']} | {bucket['vote_eligible']} | "
            f"{bucket['current']} | {bucket['legacy']} | {bucket['unknown']} |"
        )
    lines.append("")
    lines.append("## 4. 多值 AF 单元格")
    lines.append("")
    lines.append(
        f"按“AF 中出现 ≥2 个不同轴后缀（su/se/eu）”计：**{len(stats.multi_value_af)}** 个。"
    )
    lines.append("")
    lines.append(
        "方案早期记录为 47 个；本次在 3,144 条 active 池按可复现的轴后缀口径复算为 "
        f"{len(stats.multi_value_af)} 个。差异来自早期统计的严格子集/列组合，"
        "本报告保留完整明细供逐条复核。"
    )
    lines.append("")
    lines.append("| inspection_id | axes | mapped | conflict | AF 摘要 |")
    lines.append("|---|---|---|---|---|")
    for item in stats.multi_value_af[:60]:
        text = str(item["text"]).replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| {item['inspection_id']} | {','.join(item['axes'])} | "
            f"{json.dumps(item['mapped'], ensure_ascii=False)} | "
            f"{','.join(item['conflict']) or '-'} | {text[:100]} |"
        )
    if len(stats.multi_value_af) > 60:
        lines.append(f"| ... | 其余 {len(stats.multi_value_af) - 60} 个见库内明细 | | | |")
    lines.append("")
    lines.append("## 5. 冲突审计")
    lines.append("")
    lines.append("| conflict_type | 组数 | 涉及行数 | pending |")
    lines.append("|---|---:|---:|---:|")
    for conflict_type in ("identity_conflict", "same_day_axis_conflict"):
        row = conflicts.get(conflict_type, {})
        lines.append(
            f"| {conflict_type} | {row.get('groups', 0)} | "
            f"{row.get('rows', 0)} | {row.get('pending', 0)} |"
        )
    lines.append("")
    lines.append(
        "同日分组键严格为 `detection_date (K)`；冲突轴 `vote_eligible=false`，同日一致轴不受影响。"
    )
    lines.append(
        f"锁定口径按 `conflict_building_key`"
        f"（`building_id` → `building_conflict_queue.candidate_building_id` → `zhuang_id`）"
        f"为 **{conflict_stats.get('same_day_groups', 0)}** 组；"
        f"按幢id 对照口径为 **{conflict_stats.get('same_day_groups_by_zhuang', 0)}** 组"
        "（方案早期的 87 组是“同幢同日全部组”，含结论一致者，不是冲突组数）。"
    )
    lines.append(
        f"同幢同日全部组：**{conflict_stats.get('same_day_groups_all_zhuang', 0)}** 组 / "
        f"**{conflict_stats.get('same_day_rows_all_zhuang', 0)}** 行；"
        "其中满足“≥2 条 mapped 且 grade 不一致”的按幢id 为 "
        f"{conflict_stats.get('same_day_groups_by_zhuang', 0)} 组。"
        "幢id 口径与 `conflict_building_key` 口径的差异同时来自两种情况："
        "pending 行按唯一候选楼栋归并（可能减少组数），"
        "以及已确认的不同 `building_id`（多塔/多单体）保持分离（可能增加组数）；"
        "不能再简单解释为“全部是不同单体”。"
    )
    lines.append("")
    lines.append("## 6. 双清洗复扫")
    lines.append("")
    lines.append(f"- case chunks：{chunk_scan['chunks']}")
    lines.append(f"- 评级词泄露：{chunk_scan['rating_leakage']}")
    lines.append(f"- 纯指针残留：{chunk_scan['pointer_only']}")
    lines.append(f"- >450 字源块：{chunk_scan['overlong']}")
    lines.append(f"- display_content 缺失：{chunk_scan['display_missing']}")
    lines.append("")
    lines.append("## 7. 幂等说明")
    lines.append("")
    lines.append(
        "本命令按 `inspection_id = {namespace}:{excel_id}` 原地 Upsert；"
        "重跑前删除当前 `index_version` 下的旧 case chunks 与结论，并按案例 batch 重建冲突审计。"
        "`case_conflict_audit` 使用专属案例 batch，不会触碰标准侧或时间线发布指针。"
    )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def _iter_raw_rows(
    conn: Connection, raw_batch_id: int
) -> list[dict[str, Any]]:
    return conn.execute(
        text(
            """
            SELECT raw_id, row_no, payload
            FROM raw_rows
            WHERE batch_id = :bid
            ORDER BY row_no ASC
            """
        ),
        {"bid": raw_batch_id},
    ).mappings().all()


def _dry_run(
    input_path: Path,
    *,
    source_namespace: str,
    index_version: str,
    exclude_returned_status3: bool,
) -> dict[str, Any]:
    pf = inspect_excel_preflight(input_path)
    validate_headers([header.header for header in pf.headers])
    stats = RunStats()
    chunk_total = 0
    for row_no, payload in iter_excel_payload_rows(
        input_path, sheet_name=pf.sheet, headers=pf.headers
    ):
        row = _row_from_payload(payload)
        raw_id = make_raw_id(source_namespace, pf.source_sha256, pf.sheet, row_no)
        computed = compute_row(
            row,
            row_no=row_no,
            raw_id=raw_id,
            source_namespace=source_namespace,
            exclude_returned_status3=exclude_returned_status3,
        )
        stats.observe_row(computed, row)
        if computed.decision.is_active:
            chunk_total += 1 + len(computed.observations)
    return {
        "dry_run": True,
        "input": str(input_path),
        "namespace": source_namespace,
        "index_version": index_version,
        "rows": stats.rows,
        "partitions": dict(stats.partitions),
        "multi_value_af": len(stats.multi_value_af),
        "case_chunks_planned": chunk_total,
    }


def run_ingest(
    input_path: str | Path,
    *,
    source_namespace: str,
    index_version: str,
    exclude_returned_status3: bool = False,
    dry_run: bool = False,
    report_path: str | Path | None = None,
    engine: Engine | None = None,
    database_url: str | None = None,
) -> dict[str, Any]:
    if not CASE_INDEX_VERSION_RE.fullmatch(index_version or ""):
        raise ValueError(
            "invalid --index-version: "
            f"{index_version!r} (must match {CASE_INDEX_VERSION_RE.pattern})"
        )

    path = Path(input_path)
    if dry_run:
        return _dry_run(
            path,
            source_namespace=source_namespace,
            index_version=index_version,
            exclude_returned_status3=exclude_returned_status3,
        )

    pf = inspect_excel_preflight(path)
    validate_headers([header.header for header in pf.headers])
    db_engine = engine or get_engine(database_url)
    stats = RunStats()

    # One transaction owns the whole batch so any failure rolls back loader,
    # inspections, conclusions, chunks, publish rows and conflict audits.
    with db_engine.begin() as conn:
        load_result = load_excel(
            path,
            source_namespace=source_namespace,
            conn=conn,
        )
        raw_batch_id = load_result.batch_id
        case_batch_id, publish_id = _ensure_case_publish(conn, index_version)

        raw_rows = _iter_raw_rows(conn, raw_batch_id)
        if not raw_rows:
            raise RuntimeError(
                f"no raw_rows found for batch_id={raw_batch_id}; "
                "load_excel did not persist rows"
            )

        existing: dict[str, dict[str, Any]] = {}
        for row in conn.execute(
            text(
                """
                SELECT inspection_id, building_id
                FROM inspections
                WHERE source_namespace = :ns
                """
            ),
            {"ns": source_namespace},
        ).mappings():
            existing[row["inspection_id"]] = dict(row)

        computed_rows: list[tuple[ComputedRow, list[Any]]] = []
        for index in range(0, len(raw_rows), CHUNK_BATCH_SIZE):
            batch = raw_rows[index:index + CHUNK_BATCH_SIZE]
            for raw in batch:
                row = _row_from_payload(raw["payload"])
                raw_id = str(raw["raw_id"])
                computed = compute_row(
                    row,
                    row_no=int(raw["row_no"]),
                    raw_id=raw_id,
                    source_namespace=source_namespace,
                    exclude_returned_status3=exclude_returned_status3,
                )
                computed_rows.append((computed, row))
                stats.observe_row(computed, row)

                existing_building_id = existing.get(
                    computed.inspection_id, {}
                ).get("building_id")
                building_id = existing_building_id
                if computed.decision.is_active and (
                    existing_building_id is None
                    or computed.inspection_id not in existing
                ):
                    building_id = _reconcile_one_building(
                        conn,
                        computed=computed,
                        row=row,
                        raw_batch_id=raw_batch_id,
                        raw_id=raw_id,
                        source_namespace=source_namespace,
                        existing_building_id=existing_building_id,
                    )
                computed.fields["building_id"] = building_id

                _upsert_inspection(
                    conn,
                    computed=computed,
                    raw_batch_id=raw_batch_id,
                    raw_id=raw_id,
                    source_namespace=source_namespace,
                    building_id=building_id,
                )
                if computed.decision.is_active:
                    _write_conclusions(
                        conn,
                        computed,
                        mapping_version=DEFAULT_CASE_MAPPING_VERSION,
                    )
                    stats.chunks_written += _write_chunks(
                        conn,
                        computed,
                        publish_id=publish_id,
                        index_version=index_version,
                    )
                else:
                    _delete_case_artifacts(
                        conn, computed.inspection_id, index_version
                    )
                    conn.execute(
                        text(
                            """
                            UPDATE inspections
                            SET has_conclusion = :hc, has_mapped_conclusion = false,
                                updated_at = now()
                            WHERE inspection_id = :iid
                            """
                        ),
                        {
                            "iid": computed.inspection_id,
                            "hc": computed.fields["has_conclusion_wave01"],
                        },
                    )

        conn.execute(
            text(
                """
                UPDATE import_batch
                SET status = 'governed', governed_at = now()
                WHERE batch_id = :bid AND status <> 'governed'
                """
            ),
            {"bid": raw_batch_id},
        )
        conflict_stats = _detect_conflicts(
            conn,
            source_namespace=source_namespace,
            case_batch_id=case_batch_id,
        )

    with db_engine.connect() as conn:
        partition_rows = conn.execute(
            text(
                """
                SELECT ingest_status, count(*) AS n
                FROM inspections
                WHERE source_namespace = :ns
                GROUP BY ingest_status
                """
            ),
            {"ns": source_namespace},
        ).mappings().all()
        partitions = {row["ingest_status"]: int(row["n"]) for row in partition_rows}
        axis_stats = _axis_report(conn, source_namespace)
        conflicts = _conflict_report(conn, case_batch_id)
        chunk_scan = _scan_chunks(conn, index_version)

    summary = {
        "input": str(path),
        "namespace": source_namespace,
        "index_version": index_version,
        "raw_batch_id": raw_batch_id,
        "case_batch_id": case_batch_id,
        "publish_id": publish_id,
        "rows": stats.rows,
        "partitions": partitions,
        "axis_status": axis_stats,
        "freshness_counts": {
            axis: {
                value: axis_stats[axis][value] for value in FRESHNESS_VALUES
            }
            for axis in AXES
        },
        "multi_value_af": len(stats.multi_value_af),
        "conflicts": conflicts,
        "chunk_scan": chunk_scan,
        "chunks_written": stats.chunks_written,
    }

    if report_path is not None:
        _write_report(
            Path(report_path),
            input_path=path,
            source_namespace=source_namespace,
            index_version=index_version,
            raw_batch_id=raw_batch_id,
            case_batch_id=case_batch_id,
            publish_id=publish_id,
            stats=stats,
            partitions=partitions,
            axis_stats=axis_stats,
            conflicts=conflicts,
            conflict_stats=conflict_stats,
            chunk_scan=chunk_scan,
        )
        summary["report"] = str(report_path)

    return summary


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="M1b five-dimension case corpus ingest (no embeddings)."
    )
    parser.add_argument("--input", default=str(DEFAULT_INPUT))
    parser.add_argument("--namespace", default=DEFAULT_NAMESPACE)
    parser.add_argument("--index-version", default=DEFAULT_INDEX_VERSION)
    parser.add_argument("--exclude-returned-status3", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report", default=str(DEFAULT_REPORT))
    parser.add_argument("--database-url", default=None)
    parser.add_argument("--quiet", action="store_true")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        summary = run_ingest(
            args.input,
            source_namespace=args.namespace,
            index_version=args.index_version,
            exclude_returned_status3=args.exclude_returned_status3,
            dry_run=args.dry_run,
            report_path=None if args.dry_run else args.report,
            database_url=args.database_url,
        )
    except Exception:
        traceback.print_exc(file=sys.stderr)
        return 1
    if not args.quiet:
        print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())

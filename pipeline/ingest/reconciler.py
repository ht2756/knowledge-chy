"""Deterministic 4-step building identity reconciliation and inspection ingestion."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import Connection, Engine, text

from core.tracks import (
    NormalizedBuildingAttrs,
    are_attributes_compatible,
    normalize_building_attrs,
)

from .db import get_engine
from .excel import PayloadAccessor


@dataclass
class ReconcileResult:
    """Summary returned by ``reconcile_batch``."""

    batch_id: int
    source_namespace: str
    total_rows: int
    processed_rows: int
    linked_count: int
    pending_review_count: int
    rejected_count: int
    buildings_created: int
    buildings_backfilled: int
    conflicts_created: int
    inspections_created: int
    inspections_updated: int
    status: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _clean_str(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.lower() in {"nan", "none", "null", "<none>"}:
        return None
    return s


def _parse_date(val: Any) -> date | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = _clean_str(val)
    if not s:
        return None
    try:
        return datetime.fromisoformat(s[:10]).date()
    except ValueError:
        return None


def _parse_decimal(val: Any) -> Decimal | None:
    if val is None:
        return None
    if isinstance(val, Decimal):
        return val
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return Decimal(str(val))
    s = _clean_str(val)
    if not s:
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _attrs_from_building_row(row: Any) -> NormalizedBuildingAttrs:
    return NormalizedBuildingAttrs(
        structure_type=row["structure_type"],
        structure_type_raw=row["structure_type"],
        build_year=row["build_year"],
        build_year_raw=row["build_year_raw"],
        floors_count=row["floors_count"],
        floors_raw=row["floors_raw"],
    )


def _record_attr_history(
    conn: Connection,
    *,
    building_id: int,
    field: str,
    old_value: Any,
    value: Any,
    change_type: str,
    observed_at: date | None,
    source_raw_id: str,
) -> None:
    params = {
        "building_id": building_id,
        "field": field,
        "old_value": None if old_value is None else str(old_value),
        "value": None if value is None else str(value),
        "change_type": change_type,
        "observed_at": observed_at,
        "source_raw_id": source_raw_id,
    }
    # Idempotent rerun guard: re-ingesting the same source event must not append
    # a second identical history row.
    already_recorded = conn.execute(
        text(
            """
            SELECT 1 FROM building_attribute_history
            WHERE building_id = :building_id
              AND field = :field
              AND change_type = :change_type
              AND observed_at IS NOT DISTINCT FROM :observed_at
              AND source_raw_id IS NOT DISTINCT FROM :source_raw_id
              AND old_value IS NOT DISTINCT FROM :old_value
              AND value IS NOT DISTINCT FROM :value
            LIMIT 1
            """
        ),
        params,
    ).first()
    if already_recorded is not None:
        return

    conn.execute(
        text(
            """
            INSERT INTO building_attribute_history (
                building_id, field, old_value, value, change_type, observed_at, source_raw_id
            )
            VALUES (
                :building_id, :field, :old_value, :value, :change_type, :observed_at, :source_raw_id
            )
            """
        ),
        params,
    )


def _upsert_conflict(
    conn: Connection,
    *,
    raw_id: str,
    batch_id: int,
    zhuang_id: str,
    unique_code: str | None,
    conflict_type: str,
    detail: dict[str, Any],
) -> tuple[int, bool]:
    existing = conn.execute(
        text(
            """
            SELECT id FROM building_conflict_queue
            WHERE raw_id = :raw_id AND conflict_type = :conflict_type
            """
        ),
        {"raw_id": raw_id, "conflict_type": conflict_type},
    ).first()
    if existing is not None:
        conn.execute(
            text(
                """
                UPDATE building_conflict_queue
                SET detail = CAST(:detail AS jsonb), unique_code = :unique_code
                WHERE id = :id
                """
            ),
            {
                "id": int(existing[0]),
                "detail": json.dumps(detail, ensure_ascii=False),
                "unique_code": unique_code,
            },
        )
        return int(existing[0]), False

    row = conn.execute(
        text(
            """
            INSERT INTO building_conflict_queue (
                raw_id, batch_id, zhuang_id, unique_code, conflict_type, detail, status
            )
            VALUES (
                :raw_id, :batch_id, :zhuang_id, :unique_code, :conflict_type,
                CAST(:detail AS jsonb), 'pending'
            )
            RETURNING id
            """
        ),
        {
            "raw_id": raw_id,
            "batch_id": batch_id,
            "zhuang_id": zhuang_id,
            "unique_code": unique_code,
            "conflict_type": conflict_type,
            "detail": json.dumps(detail, ensure_ascii=False),
        },
    ).first()
    return int(row[0]), True


def _backfill_compatible_building_fields(
    conn: Connection,
    *,
    building_row: Any,
    attrs: NormalizedBuildingAttrs,
    meta: dict[str, Any],
    detection_date: date | None,
    raw_id: str,
) -> None:
    """Fill NULL attributes on an existing building without overwriting existing values."""
    building_id = int(building_row["building_id"])
    updates: dict[str, Any] = {}
    core_pairs = [
        ("structure_type", attrs.structure_type),
        ("build_year", attrs.build_year),
        ("floors_count", attrs.floors_count),
    ]
    for col, new_val in core_pairs:
        if building_row[col] is None and new_val is not None:
            updates[col] = new_val
            _record_attr_history(
                conn,
                building_id=building_id,
                field=col,
                old_value=None,
                value=new_val,
                change_type="backfill",
                observed_at=detection_date,
                source_raw_id=raw_id,
            )

    raw_pairs = [
        ("build_year_raw", attrs.build_year_raw),
        ("floors_raw", attrs.floors_raw),
        ("building_category", meta.get("building_category")),
        ("building_area", meta.get("building_area")),
        ("design_use", meta.get("design_use")),
        ("actual_use", meta.get("actual_use")),
        ("seismic_intensity", meta.get("seismic_intensity")),
        ("seismic_category", meta.get("seismic_category")),
    ]
    for col, new_val in raw_pairs:
        if building_row[col] is None and new_val is not None:
            updates[col] = new_val

    first_seen = building_row["first_seen_at"]
    last_seen = building_row["last_seen_at"]
    if detection_date is not None:
        if first_seen is None or detection_date < first_seen:
            updates["first_seen_at"] = detection_date
        if last_seen is None or detection_date > last_seen:
            updates["last_seen_at"] = detection_date

    if updates:
        set_clauses = ", ".join(f"{k} = :{k}" for k in updates)
        updates["building_id"] = building_id
        conn.execute(
            text(f"UPDATE buildings SET {set_clauses}, updated_at = now() WHERE building_id = :building_id"),
            updates,
        )


def _create_building(
    conn: Connection,
    *,
    zhuang_id: str,
    unique_code: str | None,
    source_namespace: str,
    org_code: str | None,
    attrs: NormalizedBuildingAttrs,
    meta: dict[str, Any],
    detection_date: date | None,
    raw_id: str,
) -> int:
    row = conn.execute(
        text(
            """
            INSERT INTO buildings (
                zhuang_id, unique_code, source_namespace, org_code,
                structure_type, build_year, build_year_raw,
                floors_count, floors_raw,
                building_category, building_area, design_use, actual_use,
                seismic_intensity, seismic_category,
                identity_conflict, first_seen_at, last_seen_at
            )
            VALUES (
                :zhuang_id, :unique_code, :source_namespace, :org_code,
                :structure_type, :build_year, :build_year_raw,
                :floors_count, :floors_raw,
                :building_category, :building_area, :design_use, :actual_use,
                :seismic_intensity, :seismic_category,
                false, :detection_date, :detection_date
            )
            RETURNING building_id
            """
        ),
        {
            "zhuang_id": zhuang_id,
            "unique_code": unique_code,
            "source_namespace": source_namespace,
            "org_code": org_code,
            "structure_type": attrs.structure_type,
            "build_year": attrs.build_year,
            "build_year_raw": attrs.build_year_raw,
            "floors_count": attrs.floors_count,
            "floors_raw": attrs.floors_raw,
            "building_category": meta.get("building_category"),
            "building_area": meta.get("building_area"),
            "design_use": meta.get("design_use"),
            "actual_use": meta.get("actual_use"),
            "seismic_intensity": meta.get("seismic_intensity"),
            "seismic_category": meta.get("seismic_category"),
            "detection_date": detection_date,
        },
    ).first()
    building_id = int(row[0])
    _record_attr_history(
        conn,
        building_id=building_id,
        field="unique_code" if unique_code is not None else "zhuang_id",
        old_value=None,
        value=unique_code if unique_code is not None else zhuang_id,
        change_type="created",
        observed_at=detection_date,
        source_raw_id=raw_id,
    )
    return building_id


def _attrs_dict(attrs: NormalizedBuildingAttrs) -> dict[str, Any]:
    return {
        "structure_type": attrs.structure_type,
        "build_year": attrs.build_year,
        "floors_count": attrs.floors_count,
    }


def _reconcile_building_for_row(
    conn: Connection,
    *,
    raw_id: str,
    batch_id: int,
    source_namespace: str,
    zhuang_id: str,
    unique_code: str | None,
    org_code: str | None,
    attrs: NormalizedBuildingAttrs,
    meta: dict[str, Any],
    detection_date: date | None,
) -> tuple[int | None, str, str, int | None, bool, bool, bool]:
    """Run deterministic 4-step identity resolution.

    Returns ``(building_id, reconcile_status, reconcile_reason, conflict_id,
    created_bldg, backfilled_code, created_conflict)``.
    """
    if unique_code is not None:
        # Step 1: Exact hit (A, X) scoped to source_namespace
        exact = conn.execute(
            text(
                """
                SELECT * FROM buildings
                WHERE source_namespace = :ns
                  AND zhuang_id = :zhuang_id
                  AND unique_code = :unique_code
                  AND deleted_at IS NULL
                LIMIT 1
                """
            ),
            {"ns": source_namespace, "zhuang_id": zhuang_id, "unique_code": unique_code},
        ).mappings().first()

        if exact is not None:
            b_id = int(exact["building_id"])
            existing_attrs = _attrs_from_building_row(exact)
            ok, mismatches = are_attributes_compatible(existing_attrs, attrs)
            if ok:
                _backfill_compatible_building_fields(
                    conn,
                    building_row=exact,
                    attrs=attrs,
                    meta=meta,
                    detection_date=detection_date,
                    raw_id=raw_id,
                )
                return b_id, "linked", "exact_hit", None, False, False, False

            # Exact (A, X) with attribute conflict: flag building & enqueue conflict,
            # but keep inspection pending_review (building_id=NULL) so conflicted events
            # never enter published_building_track_timeline.
            conn.execute(
                text(
                    "UPDATE buildings SET identity_conflict = true, updated_at = now() "
                    "WHERE building_id = :bid AND identity_conflict = false"
                ),
                {"bid": b_id},
            )
            for field in mismatches:
                _record_attr_history(
                    conn,
                    building_id=b_id,
                    field=field,
                    old_value=getattr(existing_attrs, field),
                    value=getattr(attrs, field),
                    change_type="conflict",
                    observed_at=detection_date,
                    source_raw_id=raw_id,
                )
            conflict_id, c_new = _upsert_conflict(
                conn,
                raw_id=raw_id,
                batch_id=batch_id,
                zhuang_id=zhuang_id,
                unique_code=unique_code,
                conflict_type="attr_mismatch",
                detail={
                    "step": "exact_hit",
                    "building_id": b_id,
                    "mismatched_fields": mismatches,
                    "existing_attrs": _attrs_dict(existing_attrs),
                    "incoming_attrs": _attrs_dict(attrs),
                },
            )
            return None, "pending_review", "exact_hit_attr_conflict", conflict_id, False, False, c_new

        # Step 2: Null-code backfill (A, NULL) -> (A, X) within same source_namespace
        null_cands = conn.execute(
            text(
                """
                SELECT * FROM buildings
                WHERE zhuang_id = :zhuang_id
                  AND unique_code IS NULL
                  AND source_namespace = :ns
                  AND deleted_at IS NULL
                ORDER BY building_id ASC
                """
            ),
            {"zhuang_id": zhuang_id, "ns": source_namespace},
        ).mappings().all()

        if len(null_cands) == 1:
            cand = null_cands[0]
            b_id = int(cand["building_id"])
            existing_attrs = _attrs_from_building_row(cand)
            ok, mismatches = are_attributes_compatible(existing_attrs, attrs)
            if ok:
                conn.execute(
                    text(
                        "UPDATE buildings SET unique_code = :unique_code, updated_at = now() WHERE building_id = :bid"
                    ),
                    {"unique_code": unique_code, "bid": b_id},
                )
                _record_attr_history(
                    conn,
                    building_id=b_id,
                    field="unique_code",
                    old_value=None,
                    value=unique_code,
                    change_type="backfill",
                    observed_at=detection_date,
                    source_raw_id=raw_id,
                )
                _backfill_compatible_building_fields(
                    conn,
                    building_row=cand,
                    attrs=attrs,
                    meta=meta,
                    detection_date=detection_date,
                    raw_id=raw_id,
                )
                return b_id, "linked", "null_code_backfill", None, False, True, False

            conflict_id, c_new = _upsert_conflict(
                conn,
                raw_id=raw_id,
                batch_id=batch_id,
                zhuang_id=zhuang_id,
                unique_code=unique_code,
                conflict_type="attr_mismatch",
                detail={
                    "step": "null_code_backfill",
                    "candidate_building_id": b_id,
                    "mismatched_fields": mismatches,
                    "existing_attrs": _attrs_dict(existing_attrs),
                    "incoming_attrs": _attrs_dict(attrs),
                },
            )
            return None, "pending_review", "backfill_attr_mismatch", conflict_id, False, False, c_new

        if len(null_cands) > 1:
            conflict_id, c_new = _upsert_conflict(
                conn,
                raw_id=raw_id,
                batch_id=batch_id,
                zhuang_id=zhuang_id,
                unique_code=unique_code,
                conflict_type="null_code_ambiguous",
                detail={
                    "step": "null_code_backfill",
                    "candidate_building_ids": [int(c["building_id"]) for c in null_cands],
                },
            )
            return None, "pending_review", "null_code_ambiguous", conflict_id, False, False, c_new

        # No (A, X) and no (A, NULL) candidate -> create new (A, X)
        b_id = _create_building(
            conn,
            zhuang_id=zhuang_id,
            unique_code=unique_code,
            source_namespace=source_namespace,
            org_code=org_code,
            attrs=attrs,
            meta=meta,
            detection_date=detection_date,
            raw_id=raw_id,
        )
        return b_id, "linked", "new_with_code", None, True, False, False

    # Step 3: Null-code attachment (A, NULL) scoped to source_namespace
    cands = conn.execute(
        text(
            """
            SELECT * FROM buildings
            WHERE source_namespace = :ns AND zhuang_id = :zhuang_id AND deleted_at IS NULL
            ORDER BY building_id ASC
            """
        ),
        {"ns": source_namespace, "zhuang_id": zhuang_id},
    ).mappings().all()

    if len(cands) == 0:
        b_id = _create_building(
            conn,
            zhuang_id=zhuang_id,
            unique_code=None,
            source_namespace=source_namespace,
            org_code=org_code,
            attrs=attrs,
            meta=meta,
            detection_date=detection_date,
            raw_id=raw_id,
        )
        return b_id, "linked", "new_null_code", None, True, False, False

    if len(cands) == 1:
        cand = cands[0]
        b_id = int(cand["building_id"])
        existing_attrs = _attrs_from_building_row(cand)
        ok, mismatches = are_attributes_compatible(existing_attrs, attrs)
        if ok:
            _backfill_compatible_building_fields(
                conn,
                building_row=cand,
                attrs=attrs,
                meta=meta,
                detection_date=detection_date,
                raw_id=raw_id,
            )
            return b_id, "linked", "null_code_attach", None, False, False, False

        conflict_id, c_new = _upsert_conflict(
            conn,
            raw_id=raw_id,
            batch_id=batch_id,
            zhuang_id=zhuang_id,
            unique_code=None,
            conflict_type="attr_mismatch",
            detail={
                "step": "null_code_attach",
                "candidate_building_id": b_id,
                "mismatched_fields": mismatches,
                "existing_attrs": _attrs_dict(existing_attrs),
                "incoming_attrs": _attrs_dict(attrs),
            },
        )
        return None, "pending_review", "attr_mismatch", conflict_id, False, False, c_new

    conflict_id, c_new = _upsert_conflict(
        conn,
        raw_id=raw_id,
        batch_id=batch_id,
        zhuang_id=zhuang_id,
        unique_code=None,
        conflict_type="multi_entity",
        detail={
            "step": "null_code_attach",
            "candidate_building_ids": [int(c["building_id"]) for c in cands],
            "incoming_attrs": _attrs_dict(attrs),
        },
    )
    return None, "pending_review", "multi_entity", conflict_id, False, False, c_new


def _write_inspection_and_revisions(
    conn: Connection,
    *,
    batch_id: int,
    raw_id: str,
    source_namespace: str,
    source_record_id: str,
    building_id: int | None,
    reconcile_status: str,
    fields: dict[str, Any],
) -> tuple[bool, bool]:
    """Upsert ``inspections``, ``inspection_source``, and ``inspection_revision``.

    Returns ``(created_inspection, updated_inspection)``.
    """
    content_blob = json.dumps(
        {
            "building_id": building_id,
            "detection_date": fields["detection_date"].isoformat() if fields["detection_date"] else None,
            "detection_end": fields["detection_end"].isoformat() if fields["detection_end"] else None,
            "appraisal_type": fields["appraisal_type"],
            "appraisal_name": fields["appraisal_name"],
            "project_type": fields["project_type"],
            "appraisal_area": str(fields["appraisal_area"]) if fields["appraisal_area"] is not None else None,
            "damage_desc": fields["damage_desc"],
            "conclusion_raw": fields["conclusion_raw"],
            "org_code": fields["org_code"],
            "reconcile_status": reconcile_status,
            "governed_fields": fields.get("governed_fields") or {},
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    content_sha256 = hashlib.sha256(content_blob.encode("utf-8")).hexdigest()

    existing_src = conn.execute(
        text(
            """
            SELECT inspection_id FROM inspection_source
            WHERE source_namespace = :ns AND source_record_id = :rec_id
            ORDER BY id ASC
            LIMIT 1
            """
        ),
        {"ns": source_namespace, "rec_id": source_record_id},
    ).first()

    if existing_src is None:
        inspection_id = f"{source_namespace}:{source_record_id}"
        conn.execute(
            text(
                """
                INSERT INTO inspections (
                    inspection_id, building_id, batch_id, source_namespace, source_record_id,
                    detection_date, detection_end, appraisal_type, appraisal_name, project_type,
                    appraisal_area, damage_desc, damage_boilerplate, conclusion_raw, has_conclusion,
                    status, org_code, org_scope, raw_id
                )
                VALUES (
                    :inspection_id, :building_id, :batch_id, :source_namespace, :source_record_id,
                    :detection_date, :detection_end, :appraisal_type, :appraisal_name, :project_type,
                    :appraisal_area, :damage_desc, false, :conclusion_raw, :has_conclusion,
                    'active', :org_code, :org_scope, :raw_id
                )
                """
            ),
            {
                "inspection_id": inspection_id,
                "building_id": building_id,
                "batch_id": batch_id,
                "source_namespace": source_namespace,
                "source_record_id": source_record_id,
                "detection_date": fields["detection_date"],
                "detection_end": fields["detection_end"],
                "appraisal_type": fields["appraisal_type"],
                "appraisal_name": fields["appraisal_name"],
                "project_type": fields["project_type"],
                "appraisal_area": fields["appraisal_area"],
                "damage_desc": fields["damage_desc"],
                "conclusion_raw": fields["conclusion_raw"],
                "has_conclusion": fields["has_conclusion"],
                "org_code": fields["org_code"],
                "org_scope": fields["org_scope"],
                "raw_id": raw_id,
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO inspection_source (
                    source_namespace, source_record_id, inspection_id, raw_id, batch_id
                )
                VALUES (:ns, :rec_id, :insp_id, :raw_id, :batch_id)
                ON CONFLICT (inspection_id, raw_id) DO NOTHING
                """
            ),
            {
                "ns": source_namespace,
                "rec_id": source_record_id,
                "insp_id": inspection_id,
                "raw_id": raw_id,
                "batch_id": batch_id,
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO inspection_revision (
                    inspection_id, batch_id, raw_id, content_sha256, diff_summary
                )
                VALUES (:insp_id, :batch_id, :raw_id, :sha, CAST(:diff AS jsonb))
                ON CONFLICT (inspection_id, batch_id, content_sha256) DO NOTHING
                """
            ),
            {
                "insp_id": inspection_id,
                "batch_id": batch_id,
                "raw_id": raw_id,
                "sha": content_sha256,
                "diff": json.dumps({"event": "created", "reconcile_status": reconcile_status}),
            },
        )
        return True, False

    inspection_id = str(existing_src[0])
    # Always record multi-file provenance for (inspection_id, raw_id)
    conn.execute(
        text(
            """
            INSERT INTO inspection_source (
                source_namespace, source_record_id, inspection_id, raw_id, batch_id
            )
            VALUES (:ns, :rec_id, :insp_id, :raw_id, :batch_id)
            ON CONFLICT (inspection_id, raw_id) DO NOTHING
            """
        ),
        {
            "ns": source_namespace,
            "rec_id": source_record_id,
            "insp_id": inspection_id,
            "raw_id": raw_id,
            "batch_id": batch_id,
        },
    )
    latest_rev = conn.execute(
        text(
            """
            SELECT content_sha256 FROM inspection_revision
            WHERE inspection_id = :insp_id
            ORDER BY revision_id DESC
            LIMIT 1
            """
        ),
        {"insp_id": inspection_id},
    ).first()

    if latest_rev is not None and str(latest_rev[0]) == content_sha256:
        # A replacement workbook owns its unchanged rows too; no semantic revision.
        conn.execute(text("UPDATE inspections SET batch_id=:bid, raw_id=:raw WHERE inspection_id=:iid"),
                     {"bid": batch_id, "raw": raw_id, "iid": inspection_id})
        return False, False

    conn.execute(
        text(
            """
            UPDATE inspections
            SET building_id = :building_id,
                batch_id = :batch_id,
                detection_date = :detection_date,
                detection_end = :detection_end,
                appraisal_type = :appraisal_type,
                appraisal_name = :appraisal_name,
                project_type = :project_type,
                appraisal_area = :appraisal_area,
                damage_desc = :damage_desc,
                conclusion_raw = :conclusion_raw,
                has_conclusion = :has_conclusion,
                org_code = :org_code,
                org_scope = :org_scope,
                raw_id = :raw_id,
                updated_at = now()
            WHERE inspection_id = :inspection_id
            """
        ),
        {
            "inspection_id": inspection_id,
            "building_id": building_id,
            "batch_id": batch_id,
            "detection_date": fields["detection_date"],
            "detection_end": fields["detection_end"],
            "appraisal_type": fields["appraisal_type"],
            "appraisal_name": fields["appraisal_name"],
            "project_type": fields["project_type"],
            "appraisal_area": fields["appraisal_area"],
            "damage_desc": fields["damage_desc"],
            "conclusion_raw": fields["conclusion_raw"],
            "has_conclusion": fields["has_conclusion"],
            "org_code": fields["org_code"],
            "org_scope": fields["org_scope"],
            "raw_id": raw_id,
        },
    )
    conn.execute(
        text(
            """
            INSERT INTO inspection_revision (
                inspection_id, batch_id, raw_id, content_sha256, diff_summary
            )
            VALUES (:insp_id, :batch_id, :raw_id, :sha, CAST(:diff AS jsonb))
            ON CONFLICT (inspection_id, batch_id, content_sha256) DO NOTHING
            """
        ),
        {
            "insp_id": inspection_id,
            "batch_id": batch_id,
            "raw_id": raw_id,
            "sha": content_sha256,
            "diff": json.dumps(
                {
                    "event": "updated",
                    "previous_sha256": latest_rev[0] if latest_rev else None,
                    "reconcile_status": reconcile_status,
                }
            ),
        },
    )
    return False, True


def reconcile_batch(
    batch_id: int,
    *,
    engine: Engine | None = None,
    database_url: str | None = None,
    chunk_size: int = 500,
    stop_after_rows: int | None = None,
) -> ReconcileResult:
    """Reconcile all ``pending`` rows in ``batch_id`` deterministically and resumably."""
    db_engine = engine or get_engine(database_url)

    with db_engine.connect() as conn:
        batch = conn.execute(
            text("SELECT batch_id, source_namespace, status FROM import_batch WHERE batch_id = :bid"),
            {"bid": batch_id},
        ).mappings().first()

    if batch is None:
        raise ValueError(f"import_batch batch_id={batch_id} not found")

    if batch["status"] == "loading":
        raise ValueError(f"import_batch batch_id={batch_id} is still in status='loading'")

    source_namespace = str(batch["source_namespace"])

    with db_engine.connect() as conn:
        pending_rows = conn.execute(
            text(
                """
                SELECT raw_id, sheet, row_no, payload
                FROM raw_rows
                WHERE batch_id = :bid AND reconcile_status = 'pending'
                ORDER BY row_no ASC
                """
            ),
            {"bid": batch_id},
        ).mappings().all()

    if stop_after_rows is not None and stop_after_rows >= 0:
        pending_rows = pending_rows[:stop_after_rows]

    processed_rows = 0
    buildings_created = 0
    buildings_backfilled = 0
    conflicts_created = 0
    inspections_created = 0
    inspections_updated = 0

    for start in range(0, len(pending_rows), max(1, chunk_size)):
        chunk = pending_rows[start : start + max(1, chunk_size)]
        with db_engine.begin() as conn:
            for r in chunk:
                raw_id = str(r["raw_id"])
                acc = PayloadAccessor(r["payload"])

                source_record_id = _clean_str(acc.get_field(header="id", col_letter="A"))
                zhuang_id = _clean_str(acc.get_field(header="幢id", col_letter="B"))

                if not source_record_id or not zhuang_id:
                    reason = (
                        "missing_source_record_id" if not source_record_id else "missing_zhuang_id"
                    )
                    conn.execute(
                        text(
                            """
                            UPDATE raw_rows
                            SET reconcile_status = 'rejected', reconcile_reason = :reason
                            WHERE raw_id = :raw_id
                            """
                        ),
                        {"raw_id": raw_id, "reason": reason},
                    )
                    processed_rows += 1
                    continue

                unique_code = _clean_str(acc.get_field(header="唯一标记code", col_letter="AM"))
                org_code = _clean_str(acc.get_field(header="机构编码", col_letter="BG"))
                org_scope = "assigned" if org_code is not None else "unassigned"
                detection_date = _parse_date(acc.get_field(header="房屋检测日期", col_letter="K"))
                detection_end = _parse_date(
                    acc.get_field(header="房屋检测日期结束日期", col_letter="BS")
                )

                attrs = normalize_building_attrs(
                    structure_type_name=acc.get_field(header="房屋结构类型名称", col_letter="O"),
                    structure_type_code=acc.get_field(header="房屋结构类型", col_letter="N"),
                    build_year_raw=acc.get_field(header="房屋建造年代", col_letter="P"),
                    floors_raw=acc.get_field(header="房屋层数", col_letter="I"),
                )
                meta = {
                    "building_category": _clean_str(
                        acc.get_field(header="房屋建筑类别名称", col_letter="R")
                    ),
                    "building_area": _parse_decimal(
                        acc.get_field(header="房屋建筑面积", col_letter="S")
                    ),
                    "design_use": _clean_str(acc.get_field(header="房屋设计用途", col_letter="AA")),
                    "actual_use": _clean_str(
                        acc.get_field(header="房屋实际使用性质名称", col_letter="Z")
                    ),
                    "seismic_intensity": _clean_str(
                        acc.get_field(header="房屋抗震设计设防烈度名称", col_letter="AC")
                    ),
                    "seismic_category": _clean_str(
                        acc.get_field(header="房屋抗震设计设防类别名称", col_letter="V")
                    ),
                }

                (
                    building_id,
                    reconcile_status,
                    reconcile_reason,
                    conflict_id,
                    b_new,
                    b_backfill,
                    c_new,
                ) = _reconcile_building_for_row(
                    conn,
                    raw_id=raw_id,
                    batch_id=batch_id,
                    source_namespace=source_namespace,
                    zhuang_id=zhuang_id,
                    unique_code=unique_code,
                    org_code=org_code,
                    attrs=attrs,
                    meta=meta,
                    detection_date=detection_date,
                )
                if b_new:
                    buildings_created += 1
                if b_backfill:
                    buildings_backfilled += 1
                if c_new:
                    conflicts_created += 1

                af_val = _clean_str(acc.get_field(header="鉴定结论-鉴定结论名称", col_letter="AF"))
                ae_val = _clean_str(acc.get_field(header="鉴定结论-鉴定结论", col_letter="AE"))
                bh_val = _clean_str(acc.get_field(header="房屋安全鉴定结论名称", col_letter="BH"))
                bl_val = _clean_str(acc.get_field(header="房屋安全鉴定结论", col_letter="BL"))
                conclusion_raw = af_val or bh_val
                has_conclusion = bool(
                    af_val
                    or bh_val
                    or (ae_val and ae_val != "-1")
                    or (bl_val and bl_val != "-1")
                )

                insp_fields = {
                    "detection_date": detection_date,
                    "detection_end": detection_end,
                    "appraisal_type": _clean_str(
                        acc.get_field(header="房屋鉴定类型", col_letter="L")
                    ),
                    "appraisal_name": _clean_str(
                        acc.get_field(header="房屋鉴定类型名称", col_letter="M")
                    ),
                    "project_type": _clean_str(acc.get_field(header="项目类型名称", col_letter="AK")),
                    "appraisal_area": _parse_decimal(
                        acc.get_field(header="房屋鉴定面积", col_letter="J")
                    ),
                    "damage_desc": _clean_str(
                        acc.get_field(header="鉴定结论-现场检查检测情况及主要损坏", col_letter="AD")
                    ),
                    "conclusion_raw": conclusion_raw,
                    "has_conclusion": has_conclusion,
                    "org_code": org_code,
                    "org_scope": org_scope,
                    "governed_fields": {
                        "basis_code": _clean_str(acc.get_field(header="房屋安全鉴定依据", col_letter="G")),
                        "basis_name": acc.get_by_letter("H"),
                        "seismic_basis_code": _clean_str(acc.get_field(header="房屋抗震鉴定依据", col_letter="T")),
                        "conclusion_code": ae_val,
                        "conclusion_name": af_val,
                        "conclusion_explain": _clean_str(acc.get_field(header="鉴定结论-鉴定结论解释", col_letter="AG")),
                        "safety_conclusion_name": bh_val,
                        "safety_conclusion_code": bl_val,
                        "suggestion_conclusion": _clean_str(acc.get_field(header="处理建议结论", col_letter="C")),
                        "suggestion_code": _clean_str(acc.get_field(header="处理建议", col_letter="D")),
                        "suggestion_name": _clean_str(acc.get_field(header="处理建议名称", col_letter="E")),
                        "history_status": _clean_str(acc.get_field(header="房屋历史状况", col_letter="W")),
                        "warranty_period": _clean_str(acc.get_field(header="质量保修期限", col_letter="AO")),
                        "check_rating_result": _clean_str(acc.get_field(header="鉴定结论-验算评级结果", col_letter="AH")),
                        "project_scope": _clean_str(acc.get_field(header="工程项目范围", col_letter="BE")),
                        "comprehensive_name_bk": _clean_str(acc.get_field(header="房屋综合安全鉴定名称", col_letter="BK")),
                        "comprehensive_name_bm": _clean_str(acc.get_field(header="房屋综合安全鉴定名称", col_letter="BM")),
                        "dangerous_name": _clean_str(acc.get_field(header="危房鉴定结论名称", col_letter="BR")),
                    },
                }

                insp_new, insp_upd = _write_inspection_and_revisions(
                    conn,
                    batch_id=batch_id,
                    raw_id=raw_id,
                    source_namespace=source_namespace,
                    source_record_id=source_record_id,
                    building_id=building_id,
                    reconcile_status=reconcile_status,
                    fields=insp_fields,
                )
                if insp_new:
                    inspections_created += 1
                if insp_upd:
                    inspections_updated += 1

                conn.execute(
                    text(
                        """
                        UPDATE raw_rows
                        SET reconcile_status = :status,
                            reconcile_reason = :reason,
                            conflict_id = :conflict_id
                        WHERE raw_id = :raw_id
                        """
                    ),
                    {
                        "raw_id": raw_id,
                        "status": reconcile_status,
                        "reason": reconcile_reason,
                        "conflict_id": conflict_id,
                    },
                )
                processed_rows += 1

    # Compute final counts from DB
    with db_engine.begin() as conn:
        counts = conn.execute(
            text(
                """
                SELECT reconcile_status, COUNT(*) AS cnt
                FROM raw_rows
                WHERE batch_id = :bid
                GROUP BY reconcile_status
                """
            ),
            {"bid": batch_id},
        ).all()
        by_status = {str(row[0]): int(row[1]) for row in counts}
        pending_left = by_status.get("pending", 0)
        rejected_count = by_status.get("rejected", 0)
        linked_count = by_status.get("linked", 0)
        pending_review_count = by_status.get("pending_review", 0)
        total_rows = sum(by_status.values())

        new_status = str(batch["status"])
        if pending_left == 0:
            if new_status != "governed":
                new_status = "reconciled"
            conn.execute(
                text(
                    """
                    UPDATE import_batch
                    SET status = :status, error_count = :error_count
                    WHERE batch_id = :bid
                    """
                ),
                {"status": new_status, "error_count": rejected_count, "bid": batch_id},
            )

    return ReconcileResult(
        batch_id=batch_id,
        source_namespace=source_namespace,
        total_rows=total_rows,
        processed_rows=processed_rows,
        linked_count=linked_count,
        pending_review_count=pending_review_count,
        rejected_count=rejected_count,
        buildings_created=buildings_created,
        buildings_backfilled=buildings_backfilled,
        conflicts_created=conflicts_created,
        inspections_created=inspections_created,
        inspections_updated=inspections_updated,
        status=new_status,
    )

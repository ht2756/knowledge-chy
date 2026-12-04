"""Atomic Wave-01 governance: standard seeding, track assignment, grade mapping, and timeline publish."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, text

from core.tracks import (
    TrackStandardRuleSeed,
    assign_tracks,
    extract_standard_candidates,
    get_seed_bundle,
    map_grade_for_track,
)

from .db import get_engine
from .excel import PayloadAccessor
from .release import carry_snapshot, verify_manifest

# Parent publish for lineage is the newest published governance publish that
# actually has timeline rows. A standards-index publish has no snapshot and
# must not become the parent (P1-6).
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
class TrackMappingStats:
    """Mapping rate metrics for a single track."""

    track: str
    numerator: int
    denominator: int
    mapping_rate: float
    mapped: int
    unmapped: int
    conflict: int
    missing: int
    timeline_rows: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class GovernResult:
    """Result returned by ``govern_batch``."""

    batch_id: int
    mapping_version: str
    publish_id: int | None
    status: str
    published: bool
    total_inspections: int
    linked_inspections: int
    unassigned_track_inspections: int
    timeline_rows_written: int
    track_stats: dict[str, TrackMappingStats]

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["track_stats"] = {k: v.to_dict() for k, v in self.track_stats.items()}
        return d


def _clean_str(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.lower() in {"nan", "none", "null", "<none>"}:
        return None
    return s


def _seed_standards_and_rules(conn: Connection) -> list[TrackStandardRuleSeed]:
    """Idempotently seed ``standards``, ``standard_edition``, ``standard_aliases``, and rules."""
    bundle = get_seed_bundle()

    for s in bundle["standards"]:
        conn.execute(
            text(
                """
                INSERT INTO standards (standard_id, code, name, level, mandatory, scope, doc_path)
                VALUES (:standard_id, :code, :name, :level, :mandatory, :scope, :doc_path)
                ON CONFLICT (standard_id) DO UPDATE SET
                    code = EXCLUDED.code,
                    name = EXCLUDED.name,
                    level = EXCLUDED.level,
                    mandatory = EXCLUDED.mandatory,
                    scope = EXCLUDED.scope,
                    doc_path = COALESCE(EXCLUDED.doc_path, standards.doc_path)
                """
            ),
            {
                "standard_id": s.standard_id,
                "code": s.code,
                "name": s.name,
                "level": s.level,
                "mandatory": s.mandatory,
                "scope": s.scope,
                "doc_path": s.doc_path,
            },
        )

    for ed in bundle["standard_edition"]:
        conn.execute(
            text(
                """
                INSERT INTO standard_edition (
                    edition_id, standard_id, version, effective_from, effective_to,
                    status, supersedes, doc_path, review_status
                )
                VALUES (
                    :edition_id, :standard_id, :version, :effective_from, :effective_to,
                    :status, :supersedes, :doc_path, 'pending'
                )
                ON CONFLICT (edition_id) DO UPDATE SET
                    standard_id = EXCLUDED.standard_id,
                    version = EXCLUDED.version,
                    effective_from = COALESCE(EXCLUDED.effective_from, standard_edition.effective_from),
                    effective_to = COALESCE(EXCLUDED.effective_to, standard_edition.effective_to),
                    status = EXCLUDED.status,
                    supersedes = COALESCE(EXCLUDED.supersedes, standard_edition.supersedes),
                    doc_path = COALESCE(EXCLUDED.doc_path, standard_edition.doc_path)
                """
            ),
            {
                "edition_id": ed.edition_id,
                "standard_id": ed.standard_id,
                "version": ed.version,
                "effective_from": ed.effective_from,
                "effective_to": ed.effective_to,
                "status": ed.status,
                "supersedes": ed.supersedes,
                "doc_path": ed.doc_path,
            },
        )

    for al in bundle["standard_aliases"]:
        conn.execute(
            text(
                """
                INSERT INTO standard_aliases (alias, standard_id, edition_id)
                VALUES (:alias, :standard_id, :edition_id)
                ON CONFLICT (alias) DO UPDATE SET
                    standard_id = EXCLUDED.standard_id,
                    edition_id = EXCLUDED.edition_id
                """
            ),
            {
                "alias": al.alias,
                "standard_id": al.standard_id,
                "edition_id": al.edition_id,
            },
        )

    for rule in bundle["track_standard_rule"]:
        conn.execute(
            text(
                """
                INSERT INTO track_standard_rule (
                    track, edition_id, role, valid_from, valid_to,
                    scope, source_note, review_status
                )
                VALUES (
                    :track, :edition_id, :role, :valid_from, :valid_to,
                    CAST(:scope AS jsonb), :source_note, :review_status
                )
                ON CONFLICT (track, edition_id, valid_from) DO UPDATE SET
                    role = EXCLUDED.role,
                    valid_to = EXCLUDED.valid_to,
                    scope = EXCLUDED.scope,
                    source_note = EXCLUDED.source_note
                """
            ),
            {
                "track": rule.track,
                "edition_id": rule.edition_id,
                "role": rule.role,
                "valid_from": rule.valid_from,
                "valid_to": rule.valid_to,
                "scope": json.dumps(rule.scope, ensure_ascii=False),
                "source_note": rule.source_note,
                "review_status": rule.review_status,
            },
        )

    db_rules = conn.execute(
        text(
            """
            SELECT track, edition_id, role, valid_from, valid_to, scope, source_note, review_status
            FROM track_standard_rule
            ORDER BY id ASC
            """
        )
    ).mappings().all()
    return [
        TrackStandardRuleSeed(
            track=str(r["track"]),
            edition_id=str(r["edition_id"]),
            role=str(r["role"]),
            valid_from=r["valid_from"],
            valid_to=r["valid_to"],
            scope=dict(r["scope"] or {}),
            source_note=str(r["source_note"]),
            review_status=str(r["review_status"]),
        )
        for r in db_rules
    ]


def govern_batch(
    batch_id: int,
    *,
    mapping_version: str = "wave01-v1",
    publish_mode: str | None = None,
    source_manifest: Path | None = None,
    enforce_min_rate: bool = True,
    min_rate: float = 0.95,
    fail_before_commit: bool = False,
    engine: Engine | None = None,
    database_url: str | None = None,
) -> GovernResult:
    """Atomically run standard seeding, track assignment, grade mapping, and timeline publish.

    When ``enforce_min_rate=False`` (trial mode / ``--allow-below-threshold``),
    computes and returns per-track mapping stats without modifying
    ``building_track_timeline``, ``governance_publish``, or ``import_batch``.

    Otherwise, all writes occur inside a single transaction; any exception
    (including failing the per-track ``min_rate`` check) rolls back cleanly so
    any previously published governance version remains intact.
    """
    ver = mapping_version.strip()
    if not ver:
        raise ValueError("mapping_version must not be empty")

    db_engine = engine or get_engine(database_url)
    trial_mode = not enforce_min_rate
    if not trial_mode and (publish_mode not in {"incremental", "full"} or not source_manifest):
        raise ValueError("Publishing requires --publish-mode incremental|full and --source-manifest")

    with db_engine.begin() as conn:
        if not trial_mode:
            conn.execute(text("LOCK TABLE governance_publish IN SHARE ROW EXCLUSIVE MODE"))
            conn.execute(text("LOCK TABLE inspections IN SHARE MODE"))
            parent = conn.execute(text(LATEST_TIMELINE_PUBLISH_SQL)).scalar_one()
        batch = conn.execute(
            text("SELECT batch_id, status, source_namespace, source_sha256 FROM import_batch WHERE batch_id = :bid FOR UPDATE"),
            {"bid": batch_id},
        ).mappings().first()
        if batch is None:
            raise ValueError(f"import_batch batch_id={batch_id} not found")
        if batch["status"] not in ("reconciled", "governed"):
            raise ValueError(
                f"import_batch batch_id={batch_id} has status='{batch['status']}'; "
                "reconcile must complete before govern"
            )

        if trial_mode:
            bundle = get_seed_bundle()
            rules = list(bundle["track_standard_rule"])
            seeded_std_ids = {s.standard_id for s in bundle["standards"]}
            seeded_ed_ids = {e.edition_id for e in bundle["standard_edition"]}
        else:
            rules = _seed_standards_and_rules(conn)
            seeded_std_ids = {
                r[0] for r in conn.execute(text("SELECT standard_id FROM standards")).all()
            }
            seeded_ed_ids = {
                r[0] for r in conn.execute(text("SELECT edition_id FROM standard_edition")).all()
            }

        rows = conn.execute(
            text(
                """
                SELECT
                    i.inspection_id,
                    i.building_id,
                    i.detection_date,
                    i.raw_id,
                    r.reconcile_status,
                    r.payload
                FROM inspections i
                JOIN raw_rows r ON r.raw_id = i.raw_id
                WHERE i.batch_id = :bid
                ORDER BY r.row_no ASC
                """
            ),
            {"bid": batch_id},
        ).mappings().all()

        track_counters: dict[str, Counter[str]] = {
            "repair_fund": Counter(),
            "safety": Counter(),
        }
        timeline_counts: Counter[str] = Counter()
        unassigned_track_inspections = 0
        linked_inspections = 0

        insp_std_params: list[dict[str, Any]] = []
        repair_sugg_params: list[dict[str, Any]] = []
        timeline_params: list[dict[str, Any]] = []

        for row in rows:
            insp_id = str(row["inspection_id"])
            building_id = int(row["building_id"]) if row["building_id"] is not None else None
            detection_date: date | None = row["detection_date"]
            raw_id = str(row["raw_id"])
            reconcile_status = str(row["reconcile_status"])
            if building_id is not None and reconcile_status == "linked":
                linked_inspections += 1

            acc = PayloadAccessor(row["payload"])
            project_type = _clean_str(acc.get_field(header="项目类型名称", col_letter="AK"))
            appraisal_name = _clean_str(acc.get_field(header="房屋鉴定类型名称", col_letter="M"))
            basis_raw = _clean_str(acc.get_field(header="房屋安全鉴定依据名称", col_letter="H"))
            conclusion_name = _clean_str(
                acc.get_field(header="鉴定结论-鉴定结论名称", col_letter="AF")
            )
            conclusion_code = _clean_str(acc.get_field(header="鉴定结论-鉴定结论", col_letter="AE"))
            safety_conclusion_name = _clean_str(
                acc.get_field(header="房屋安全鉴定结论名称", col_letter="BH")
            )
            safety_conclusion_code = _clean_str(
                acc.get_field(header="房屋安全鉴定结论", col_letter="BL")
            )
            suggestion_conclusion = _clean_str(
                acc.get_field(header="处理建议结论", col_letter="C")
            )
            suggestion_name = _clean_str(acc.get_field(header="处理建议名称", col_letter="E"))
            suggestion_text = suggestion_conclusion or suggestion_name

            ta = assign_tracks(
                project_type=project_type,
                appraisal_name=appraisal_name,
                historical_basis=basis_raw,
                conclusion_name=conclusion_name,
                conclusion_code=conclusion_code,
                safety_conclusion_name=safety_conclusion_name,
                safety_conclusion_code=safety_conclusion_code,
                mapping_version=ver,
            )
            if ta.is_unmapped:
                unassigned_track_inspections += 1

            # Standard segments -> inspection_standards (deduplicated per inspection)
            std_overview = extract_standard_candidates(
                basis_raw,
                detection_date=detection_date,
                track=ta.primary_track,
                rules=rules,
            )
            seen_segs: set[tuple[str, str]] = set()
            for idx_seg, seg in enumerate(std_overview.segments):
                std_id = seg.standard_id if seg.standard_id in seeded_std_ids else None
                ed_id = seg.edition_id if seg.edition_id in seeded_ed_ids else None
                seg_key = (std_id or "", seg.raw_segment)
                if seg_key in seen_segs:
                    continue
                seen_segs.add(seg_key)
                m_status = "mapped" if std_id is not None else "unmapped"
                insp_std_params.append(
                    {
                        "inspection_id": insp_id,
                        "standard_id": std_id,
                        "edition_id": ed_id,
                        "role": "primary" if idx_seg == 0 else "supporting",
                        "raw_segment": seg.raw_segment,
                        "mapping_status": m_status,
                        "mapping_version": ver,
                    }
                )

            rf_eligible: bool | None = None
            for tr in ta.tracks:
                gm = map_grade_for_track(
                    tr,
                    safety_conclusion_name=safety_conclusion_name,
                    safety_conclusion_code=safety_conclusion_code,
                    conclusion_name=conclusion_name,
                    conclusion_code=conclusion_code,
                    basis_raw=basis_raw,
                    appraisal_name=appraisal_name,
                    mapping_version=ver,
                )
                track_counters.setdefault(tr, Counter())[gm.status] += 1

                if tr == "repair_fund":
                    if gm.grade_code == "eligible":
                        rf_eligible = True
                    elif gm.grade_code == "ineligible":
                        rf_eligible = False

                if building_id is not None and reconcile_status == "linked":
                    tr_std = extract_standard_candidates(
                        basis_raw,
                        detection_date=detection_date,
                        track=tr,
                        rules=rules,
                    )
                    timeline_counts[tr] += 1
                    timeline_params.append(
                        {
                            "building_id": building_id,
                            "track": tr,
                            "inspection_id": insp_id,
                            "detection_date": detection_date,
                            "editions_raw": tr_std.editions_raw,
                            "editions": tr_std.editions,
                            "edition_era": tr_std.edition_era,
                            "grade_code": gm.grade_code,
                            "grade_raw": gm.grade_raw,
                            "source_column": gm.source_column,
                            "mapping_status": gm.status,
                            "defect_tags": [],
                            "suggestion": suggestion_text,
                            "edition_matches_matrix": tr_std.edition_matches_matrix,
                            "mapping_version": ver,
                            "batch_id": batch_id,
                        }
                    )

            if suggestion_conclusion is not None or suggestion_name is not None or rf_eligible is not None:
                repair_sugg_params.append(
                    {
                        "inspection_id": insp_id,
                        "conclusion": suggestion_conclusion,
                        "suggestion": suggestion_text,
                        "repair_category": suggestion_name,
                        "is_fund_eligible": rf_eligible,
                        "raw_id": raw_id,
                    }
                )

        track_stats: dict[str, TrackMappingStats] = {}
        below_threshold = False
        for tr_name, cnt in track_counters.items():
            mapped = cnt["mapped"]
            unmapped = cnt["unmapped"]
            conflict = cnt["conflict"]
            missing = cnt["missing"]
            denom = mapped + unmapped + conflict
            rate = (mapped / denom) if denom > 0 else 0.0
            track_stats[tr_name] = TrackMappingStats(
                track=tr_name,
                numerator=mapped,
                denominator=denom,
                mapping_rate=round(rate, 6),
                mapped=mapped,
                unmapped=unmapped,
                conflict=conflict,
                missing=missing,
                timeline_rows=timeline_counts[tr_name],
            )
            if (denom == 0 and cnt) or (denom > 0 and rate < min_rate):
                below_threshold = True
                if enforce_min_rate:
                    raise RuntimeError(
                        f"Track '{tr_name}' mapping rate {rate:.4%} ({mapped}/{denom}) "
                        f"is below required threshold {min_rate:.2%}; rolling back govern"
                    )

        if trial_mode or below_threshold:
            existing_pub = conn.execute(
                text(
                    """
                    SELECT publish_id FROM governance_publish
                    WHERE batch_id = :bid AND status = 'published'
                    LIMIT 1
                    """
                ),
                {"bid": batch_id},
            ).first()
            return GovernResult(
                batch_id=batch_id,
                mapping_version=ver,
                publish_id=int(existing_pub[0]) if existing_pub is not None else None,
                status="trial",
                published=False,
                total_inspections=len(rows),
                linked_inspections=linked_inspections,
                unassigned_track_inspections=unassigned_track_inspections,
                timeline_rows_written=0,
                track_stats=track_stats,
            )

        # Clear prior inspection_standards & building_track_timeline for this batch inside tx
        conn.execute(
            text(
                """
                DELETE FROM inspection_standards
                WHERE inspection_id IN (SELECT inspection_id FROM inspections WHERE batch_id = :bid)
                """
            ),
            {"bid": batch_id},
        )
        conn.execute(
            text("DELETE FROM building_track_timeline WHERE batch_id = :bid"),
            {"bid": batch_id},
        )

        if insp_std_params:
            conn.execute(
                text(
                    """
                    INSERT INTO inspection_standards (
                        inspection_id, standard_id, edition_id, role,
                        raw_segment, mapping_status, mapping_version
                    )
                    VALUES (
                        :inspection_id, :standard_id, :edition_id, :role,
                        :raw_segment, :mapping_status, :mapping_version
                    )
                    ON CONFLICT (inspection_id, COALESCE(standard_id, ''), raw_segment)
                    DO UPDATE SET
                        edition_id = EXCLUDED.edition_id,
                        role = EXCLUDED.role,
                        mapping_status = EXCLUDED.mapping_status,
                        mapping_version = EXCLUDED.mapping_version
                    """
                ),
                insp_std_params,
            )

        if repair_sugg_params:
            conn.execute(
                text(
                    """
                    INSERT INTO repair_suggestions (
                        inspection_id, conclusion, suggestion, repair_category,
                        is_fund_eligible, raw_id
                    )
                    VALUES (
                        :inspection_id, :conclusion, :suggestion, :repair_category,
                        :is_fund_eligible, :raw_id
                    )
                    ON CONFLICT (inspection_id) DO UPDATE SET
                        conclusion = EXCLUDED.conclusion,
                        suggestion = EXCLUDED.suggestion,
                        repair_category = EXCLUDED.repair_category,
                        is_fund_eligible = EXCLUDED.is_fund_eligible,
                        raw_id = EXCLUDED.raw_id
                    """
                ),
                repair_sugg_params,
            )

        if timeline_params:
            conn.execute(
                text(
                    """
                    INSERT INTO building_track_timeline (
                        building_id, track, inspection_id, detection_date,
                        editions_raw, editions, edition_era,
                        grade_code, grade_raw, source_column, mapping_status,
                        defect_tags, suggestion, edition_matches_matrix,
                        mapping_version, batch_id
                    )
                    VALUES (
                        :building_id, :track, :inspection_id, :detection_date,
                        :editions_raw, :editions, :edition_era,
                        :grade_code, :grade_raw, :source_column, :mapping_status,
                        :defect_tags, :suggestion, :edition_matches_matrix,
                        :mapping_version, :batch_id
                    )
                    ON CONFLICT (building_id, track, inspection_id) DO UPDATE SET
                        detection_date = EXCLUDED.detection_date,
                        editions_raw = EXCLUDED.editions_raw,
                        editions = EXCLUDED.editions,
                        edition_era = EXCLUDED.edition_era,
                        grade_code = EXCLUDED.grade_code,
                        grade_raw = EXCLUDED.grade_raw,
                        source_column = EXCLUDED.source_column,
                        mapping_status = EXCLUDED.mapping_status,
                        defect_tags = EXCLUDED.defect_tags,
                        suggestion = EXCLUDED.suggestion,
                        edition_matches_matrix = EXCLUDED.edition_matches_matrix,
                        mapping_version = EXCLUDED.mapping_version,
                        batch_id = EXCLUDED.batch_id,
                        updated_at = now()
                    """
                ),
                timeline_params,
            )

        if fail_before_commit:
            raise RuntimeError("Simulated govern failure before atomic publish")

        stats_payload = {
            "total_inspections": len(rows),
            "linked_inspections": linked_inspections,
            "unassigned_track_inspections": unassigned_track_inspections,
            "timeline_rows_written": len(timeline_params),
            "tracks": {k: v.to_dict() for k, v in track_stats.items()},
        }

        conn.execute(
            text(
                """
                UPDATE governance_publish
                SET status = 'superseded'
                WHERE status = 'published'
                  AND batch_id IN (
                      SELECT batch_id FROM import_batch WHERE source_namespace = :ns
                  )
                """
            ),
            {"ns": batch["source_namespace"]},
        )
        pub_row = conn.execute(
            text(
                """
                INSERT INTO governance_publish (batch_id, mapping_version, status, stats)
                VALUES (:bid, :ver, 'published', CAST(:stats AS jsonb))
                RETURNING publish_id
                """
            ),
            {
                "bid": batch_id,
                "ver": ver,
                "stats": json.dumps(stats_payload, ensure_ascii=False),
            },
        ).first()
        publish_id = int(pub_row[0])

        conn.execute(
            text(
                """
                UPDATE import_batch
                SET status = 'governed', mapping_version = :ver, governed_at = now()
                WHERE batch_id = :bid
                """
            ),
            {"bid": batch_id, "ver": ver},
        )

        if parent is not None:
            carry_snapshot(conn, parent, publish_id, batch_id, batch["source_namespace"], publish_mode)
        if timeline_params:
            conn.execute(
                text(
                    """
                    INSERT INTO published_timeline_snapshot (
                        publish_id,
                        building_id,
                        track,
                        inspection_id,
                        detection_date,
                        editions_raw,
                        editions,
                        edition_era,
                        grade_code,
                        grade_raw,
                        source_column,
                        mapping_status,
                        defect_tags,
                        suggestion,
                        edition_matches_matrix,
                        mapping_version,
                        batch_id,
                        org_code,
                        org_scope,
                        raw_id,
                        payload,
                        source_file,
                        source_sha256,
                        appraisal_name,
                        appraisal_type,
                        project_type,
                        damage_desc,
                        conclusion_raw,
                        sheet,
                        row_no
                    )
                    SELECT
                        :pid,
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
                        t.batch_id,
                        t.org_code,
                        t.org_scope,
                        t.raw_id,
                        r.payload,
                        ib.source_file,
                        ib.source_sha256,
                        t.appraisal_name,
                        t.appraisal_type,
                        t.project_type,
                        t.damage_desc,
                        t.conclusion_raw,
                        r.sheet,
                        r.row_no
                    FROM published_building_track_timeline t
                    JOIN governance_publish gp
                      ON gp.batch_id = t.batch_id
                     AND gp.mapping_version = t.mapping_version
                     AND gp.status = 'published'
                    JOIN import_batch ib
                      ON ib.batch_id = t.batch_id
                     AND ib.status = 'governed'
                    JOIN raw_rows r ON r.raw_id = t.raw_id
                    WHERE t.batch_id = :bid AND r.batch_id = :bid
                    """
                ),
                {"pid": publish_id, "bid": batch_id},
            )
        audit = verify_manifest(conn, publish_id, batch, source_manifest, publish_mode)
        conn.execute(text("UPDATE governance_publish SET stats=stats || CAST(:audit AS jsonb) WHERE publish_id=:pid"),
                     {"pid": publish_id, "audit": json.dumps({"parent_publish_id": parent, "release": audit})})

    return GovernResult(
        batch_id=batch_id,
        mapping_version=ver,
        publish_id=publish_id,
        status="governed",
        published=True,
        total_inspections=len(rows),
        linked_inspections=linked_inspections,
        unassigned_track_inspections=unassigned_track_inspections,
        timeline_rows_written=len(timeline_params),
        track_stats=track_stats,
    )

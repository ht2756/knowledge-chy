"""Per-track diagnostic & formal backtest inference service (strictly separated from AI crosscheck)."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from sqlalchemy import Connection, text

from app.llm_gateway.audit import strip_forbidden_audit_fields
from app.repo.case_repo import (
    get_diagnostics_for_case_version,
    get_published_backtest_for_track,
    list_authorized_neighbor_chunks,
    list_crosscheck_runs_for_case_version,
    upsert_case_inference_diagnostic,
)
from core.inference import CLASSES
from core.rules import CaseRuleEvaluation, evaluate_case_rules


def _facts_map_for_repair_fund(facts: Sequence[Mapping[str, Any]]) -> dict[str, bool | None]:
    by_key: dict[str, Any] = {}
    for f in facts:
        if f.get("verify_status") == "superseded":
            continue
        fv = f.get("fact_value")
        val = fv.get("value") if isinstance(fv, dict) else fv
        by_key[str(f["fact_key"])] = val

    def _bool_flag(key: str) -> bool | None:
        v = by_key.get(key)
        if v is None:
            return None
        s = str(v).strip()
        if s == "是":
            return True
        if s == "否":
            return False
        return None

    is_common = _bool_flag("repair.is_common_part")
    return {
        "within_warranty": _bool_flag("repair.within_warranty"),
        "private_noncommon": (not is_common) if is_common is not None else None,
        "improper_use_or_third_party": _bool_flag("repair.improper_use_or_third_party"),
    }


def _collect_sanitized_neighbor_stats(
    conn: Connection,
    *,
    org_code: str,
    publish_id: int | None,
    exclude_building_id: int | None,
    track: str,
    limit: int = 30,
) -> tuple[dict[str, float], float, list[dict[str, Any]]]:
    """Collect authorized same-org, same-track neighbor statistics without leaking PKs."""
    if publish_id is None:
        return {}, 0.0, []

    rows = list_authorized_neighbor_chunks(
        conn,
        org_code=org_code,
        publish_id=publish_id,
        exclude_building_id=exclude_building_id,
        track=track,
        limit=limit,
    )
    allowed_labels = set(CLASSES.get(track, ()))

    # Fallback to published_timeline_snapshot when kb_chunk index has not been built
    if not rows:
        params: dict[str, Any] = {
            "org_code": org_code,
            "publish_id": int(publish_id),
            "track": track,
            "limit": limit,
        }
        excl_sql = ""
        if exclude_building_id is not None:
            excl_sql = " AND building_id <> :exclude_building_id"
            params["exclude_building_id"] = int(exclude_building_id)
        pts_rows = conn.execute(
            text(
                f"""
                SELECT DISTINCT ON (building_id)
                    building_id,
                    inspection_id,
                    detection_date,
                    edition_era,
                    grade_code,
                    mapping_status
                FROM published_timeline_snapshot
                WHERE publish_id = :publish_id
                  AND org_scope = 'assigned'
                  AND org_code = :org_code
                  AND track = :track
                  AND mapping_status = 'mapped'
                  {excl_sql}
                ORDER BY building_id, detection_date DESC NULLS LAST, row_no ASC
                LIMIT :limit
                """
            ),
            params,
        ).mappings().all()
        rows = [dict(r) for r in pts_rows]

    sanitized_neighbors: list[dict[str, Any]] = []
    label_counts: dict[str, float] = {}
    for idx, r in enumerate(rows, start=1):
        label = str(r.get("grade_code") or "").strip()
        if label not in allowed_labels:
            continue
        label_counts[label] = label_counts.get(label, 0.0) + 1.0
        det_date = r.get("detection_date")
        sanitized_neighbors.append(
            {
                "alias": f"邻楼样本-{idx:02d}",
                "track": track,
                "label": label,
                "edition_era": r.get("edition_era"),
                "detection_date": det_date.isoformat() if hasattr(det_date, "isoformat") else det_date,
                "sample_kind": "historical_catalog_sample",
            }
        )

    total = sum(label_counts.values())
    distribution = {k: round(v / total, 4) for k, v in label_counts.items()} if total > 0 else {}
    return distribution, total, sanitized_neighbors


def compute_case_inference(
    conn: Connection,
    *,
    case_row: Mapping[str, Any],
    org_code: str,
    facts: Sequence[Mapping[str, Any]],
    rule_evaluation: CaseRuleEvaluation | None = None,
    evidence_refs: Sequence[str] = (),
    user_text: str | None = None,
    intent: str = "new_case",
    emergency_from_text: bool = False,
    has_historical_repair_suggestion: bool = False,
) -> list[dict[str, Any]]:
    """Compute per-track inference/diagnostic for current ``(case_id, fact_version)``.

    This internal prototype has no calibrated online retrieval adapter. Catalog
    samples are descriptive only, even when an offline backtest is published.
    Never use an unrelated catalog sample as input to the calibrated voter.
    """
    case_id = int(case_row["case_id"])
    fact_version = int(case_row["fact_version"])
    publish_id = int(case_row["publish_id"]) if case_row.get("publish_id") is not None else None
    building_id = int(case_row["building_id"]) if case_row.get("building_id") is not None else None
    tracks = [str(t).strip() for t in (case_row.get("tracks") or ["repair_fund"]) if str(t).strip()]

    rule_eval = rule_evaluation or evaluate_case_rules(
        tracks=tracks,
        facts=facts,
        user_text=user_text,
        intent=intent,
        emergency_from_text=emergency_from_text,
        has_historical_repair_suggestion=has_historical_repair_suggestion,
    )

    for t in tracks:
        t_verdict = rule_eval.track_verdicts.get(t)
        published_bt = get_published_backtest_for_track(conn, track=t, publish_id=publish_id)
        dist, sample_count, sanitized_neighbors = _collect_sanitized_neighbor_stats(
            conn,
            org_code=org_code,
            publish_id=publish_id,
            exclude_building_id=building_id,
            track=t,
        )

        # Publishing an offline score does not prove this online query used its
        # frozen index, embedding model, filters, calibration and era weights.
        # Until that adapter is bound, fail closed rather than defaulting to .60.
        mode = t_verdict.diagnostic_mode if t_verdict is not None else "rule_only"
        reason_code = t_verdict.reason_code if t_verdict is not None else "no_published_backtest_run"
        summary = t_verdict.summary_text if t_verdict is not None else "无合格已发布回测模型，仅输出规则核查。"
        if published_bt is not None and not (t_verdict and t_verdict.hard_blocked):
            mode = "rejected_unverified"
            reason_code = "online_retrieval_not_bound"
            summary = "已有离线回测，但当前在线检索尚未绑定其索引、模型、校准阈值与权重；仅展示历史样本统计，不输出本楼倾向。"
        upsert_case_inference_diagnostic(
            conn,
            case_id=case_id, fact_version=fact_version, track=t, publish_id=publish_id,
            rule_version=rule_eval.rule_version, evidence_refs=list(evidence_refs),
            mode=mode, reason_code=reason_code,
            payload={
                "summary": summary, "distribution": dist,
                "n_eff": 0.0, "sample_count": sample_count,
                "neighbors": sanitized_neighbors[:10],
                "hard_blocked": bool(t_verdict.hard_blocked) if t_verdict else False,
                "block_reasons": list(t_verdict.block_reasons) if t_verdict else [],
                "has_published_backtest": published_bt is not None,
                "note": "同机构历史目录样本统计（最多30幢，非相似度检索），不代表本楼评级或资格",
            },
        )

    return read_case_inference(conn, case_row=case_row)["tracks"]


def read_case_inference(
    conn: Connection,
    *,
    case_row: Mapping[str, Any],
) -> dict[str, Any]:
    """Read-only per-track inference/diagnostic & sanitized AI crosscheck for current ``fact_version``.

    Never falls back to older ``fact_version`` rows; uncomputed current versions return ``pending``.
    """
    case_id = int(case_row["case_id"])
    fact_version = int(case_row["fact_version"])
    publish_id = int(case_row["publish_id"]) if case_row.get("publish_id") is not None else None
    tracks = [str(t).strip() for t in (case_row.get("tracks") or ["repair_fund"]) if str(t).strip()]

    # Legacy rows created by the unbound prototype voter are not validated
    # online predictions. Keep them for audit without presenting them as verified.
    diag_rows = get_diagnostics_for_case_version(conn, case_id=case_id, fact_version=fact_version)
    diag_by_track = {str(r["track"]): r for r in diag_rows}

    track_items: list[dict[str, Any]] = []
    for t in tracks:
        diag = diag_by_track.get(t)
        if diag is not None:
            payload = dict(diag.get("payload") or {})
            track_items.append(
                {
                    "track": t,
                    "fact_version": fact_version,
                    "publish_id": publish_id,
                    "eval_status": "unverified",
                    "mode": str(diag["mode"]),
                    "outcome": str(diag["mode"]),
                    "tendency_grade": None,
                    "distribution": dict(payload.get("distribution") or {}),
                    "n_eff": 0.0,
                    "sample_count": int(payload.get("sample_count") or 0),
                    "sample_note": "同机构历史目录样本（最多30幢），非相似度检索或本楼结论",
                    "reason_code": str(diag["reason_code"]),
                    "reason_detail": str(payload.get("summary") or "无合格已发布回测，仅输出规则核查诊断"),
                    "rule_version": str(diag["rule_version"]),
                    "backtest_run_id": None,
                    "backtest_metrics": None,
                    "neighbors": list(payload.get("neighbors") or []),
                    "evidence_refs": [str(e) for e in (diag.get("evidence_refs") or [])],
                    "is_current": True,
                    "created_at": diag["created_at"].isoformat() if diag.get("created_at") else None,
                }
            )
        else:
            track_items.append(
                {
                    "track": t,
                    "fact_version": fact_version,
                    "publish_id": publish_id,
                    "eval_status": "pending",
                    "mode": "pending",
                    "outcome": "pending",
                    "tendency_grade": None,
                    "distribution": {},
                    "n_eff": 0.0,
                    "reason_code": "pending_computation",
                    "reason_detail": "当前事实版本尚未完成诊断或推断计算（待计算，不以旧版本填空）",
                    "rule_version": None,
                    "backtest_run_id": None,
                    "backtest_metrics": None,
                    "neighbors": [],
                    "evidence_refs": [],
                    "is_current": True,
                    "created_at": None,
                }
            )

    crosscheck_rows = list_crosscheck_runs_for_case_version(
        conn,
        case_id=case_id,
        fact_version=fact_version,
    )
    ai_items: list[dict[str, Any]] = []
    for cr in crosscheck_rows:
        summary = strip_forbidden_audit_fields(dict(cr.get("summary") or {}))
        comparisons = strip_forbidden_audit_fields(list(cr.get("comparisons") or []))
        ai_items.append(
            {
                "run_id": int(cr["run_id"]),
                "track": str(cr["track"]),
                "fact_version": int(cr["fact_version"]),
                "publish_id": int(cr["publish_id"]) if cr.get("publish_id") is not None else None,
                "status": str(cr["status"]),
                "reason_code": None,
                "label": "AI 初判，待核验",
                "input_scope": str(cr["input_scope"]),
                "auth_ref": cr.get("auth_ref"),
                "policy_version": str(cr["policy_version"]),
                "bundle_sha256": str(cr["bundle_sha256"]),
                "model_a": cr.get("model_a"),
                "prompt_version_a": cr.get("prompt_version_a"),
                "finish_reason_a": cr.get("finish_reason_a"),
                "model_b": cr.get("model_b"),
                "prompt_version_b": cr.get("prompt_version_b"),
                "finish_reason_b": cr.get("finish_reason_b"),
                "comparisons": comparisons,
                "summary": summary,
                "is_current": True,
                "created_at": cr["created_at"].isoformat() if cr.get("created_at") else None,
            }
        )

    return {
        "case_id": case_id,
        "publish_id": publish_id,
        "fact_version": fact_version,
        "tracks": track_items,
        "ai_crosscheck": ai_items,
    }

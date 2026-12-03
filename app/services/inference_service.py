"""Per-track diagnostic & formal backtest inference service (strictly separated from AI crosscheck)."""

from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

from sqlalchemy import Connection, text

from app.config import get_settings
from app.llm_gateway.audit import strip_forbidden_audit_fields
from app.repo.case_repo import (
    get_diagnostics_for_case_version,
    get_published_backtest_for_track,
    list_authorized_neighbor_chunks,
    list_crosscheck_runs_for_case_version,
    upsert_case_inference_diagnostic,
)
from app.services.auth import is_all_org_access
from core.inference import CLASSES, is_near_tie_distribution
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


def _build_year_era_bin(year: int | None) -> str | None:
    if year is None:
        return None
    if year < 1980:
        return "pre_1980"
    if year < 1990:
        return "1980s"
    if year <= 2001:
        return "1990_2001"
    if year <= 2010:
        return "2002_2010"
    return "post_2011"


_ERA_ORDER = ("pre_1980", "1980s", "1990_2001", "2002_2010", "post_2011")
_SAFETY_GRADE_ORDER = ("Asu", "Bsu", "Csu", "Dsu")

# 历史台账 damage_desc 里大量出现“未见…裂缝…”“地基无明显不均匀沉降”这类否定句。
# 若直接做子串命中，会把“没有损坏”的样本当成“有裂缝/有倾斜”的相似样本。
# 强否定按“句/转折分句”处理，保留同句中的肯定证据；裸“无”只删本段。
_CLAUSE_SPLIT_RE = re.compile(r"([。；;！!？?\n]|但|但是|然而)")
_STRONG_NEGATION_RE = re.compile(
    r"未(?:能|曾)?[^，。；;、！!？?\n]{0,6}?"
    r"(?:检测到|检查到|检见|观察到|发现|出现|产生|发生|存在|有|见)"
    r"|不存在|没有|并无|未见有|未有"
)
_DEFECT_TERM_RE = re.compile(
    r"裂缝|开裂|倾斜|沉降|下沉|渗漏|漏水|空鼓|脱落|掉块|锈蚀|剥落|变形|位移"
)
_COMMA_RE = re.compile(r"[，,]")
_LOCAL_NEGATED_DEFECT_RE = re.compile(
    r"无(?:明显|任何|异常|可见|肉眼可见|竖向|横向|斜向|贯通|贯穿|结构性|受力|新增|其他|局部|较大|严重|"
    r"地基|基础|不均匀|沉降|引起的|造成的|所致|的|、|破损|损伤|缺陷|松动|酥碱|空鼓|剥落)*?"
    r"(?:裂缝|开裂|倾斜|沉降|下沉|渗漏|漏水|空鼓|脱落|掉块|锈蚀|剥落|变形|位移)"
)


def _strip_negated_clauses(text: str) -> str:
    """Remove negative defect statements while preserving positive evidence.

    Strong negations (未见/未发现/未产生/没有...) are handled at sentence
    level, splitting on contrast markers such as 但/然而.  Bare 无 is local:
    ``外墙空鼓、脱落、无渗漏`` keeps the first two defects.
    """
    cleaned_parts: list[str] = []
    for piece in _CLAUSE_SPLIT_RE.split(text or ""):
        if not piece:
            continue
        if _CLAUSE_SPLIT_RE.fullmatch(piece):
            cleaned_parts.append(piece)
            continue
        while True:
            match = _STRONG_NEGATION_RE.search(piece)
            if match is None:
                break
            tail = piece[match.start():]
            defect = _DEFECT_TERM_RE.search(tail)
            if defect is None:
                comma = _COMMA_RE.search(tail)
                end = match.start() + (comma.end() if comma else len(tail))
            else:
                comma_before = _COMMA_RE.search(tail[: defect.start()])
                if comma_before is not None:
                    end = match.start() + comma_before.end()
                else:
                    comma_after = _COMMA_RE.search(tail[defect.start():])
                    end = (
                        match.start() + defect.start() + comma_after.end()
                        if comma_after is not None
                        else len(piece)
                    )
            prefix = piece[: match.start()]
            if end >= len(piece) and not _DEFECT_TERM_RE.search(prefix):
                piece = ""
            else:
                piece = prefix + piece[end:]
        cleaned_parts.append(piece)
    return _LOCAL_NEGATED_DEFECT_RE.sub("", "".join(cleaned_parts))


def _keyword_hit_ratio(query_kws: Sequence[str], text_pool: str) -> float:
    if not query_kws:
        return 0.0
    hits = sum(1 for kw in query_kws if kw in text_pool)
    return hits / len(query_kws)



def _extract_fact_values(facts: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for f in facts:
        if str(f.get("verify_status") or "") in {"superseded", "pending"}:
            continue
        fk = str(f.get("fact_key") or "")
        fv = f.get("fact_value")
        val = fv.get("value") if isinstance(fv, dict) else fv
        if val is None:
            val = f.get("value")
        if fk and val is not None and str(val).strip():
            out[fk] = str(val).strip()
    return out


def _collect_preliminary_similar_inference(
    conn: Connection,
    *,
    org_code: str,
    publish_id: int | None,
    exclude_building_id: int | None,
    track: str,
    facts: Sequence[Mapping[str, Any]],
    user_text: str | None,
    hard_blocked: bool,
    exclusion_hits: Sequence[str],
    limit: int = 30,
) -> tuple[dict[str, float], float, int, str | None, str, str, list[dict[str, Any]]]:
    """Compute similarity-weighted preliminary historical tendency & severity for internal guidance."""
    if publish_id is None:
        return {}, 0.0, 0, None, "insufficient", "暂无已发布数据快照，无法匹配历史相似案例。", []

    params: dict[str, Any] = {
        "publish_id": int(publish_id),
        "track": track,
    }
    org_sql = ""
    if not is_all_org_access(org_code):
        org_sql = " AND pts.org_scope = 'assigned' AND pts.org_code = :org_code"
        params["org_code"] = org_code
    excl_sql = ""
    if exclude_building_id is not None:
        excl_sql = " AND pts.building_id <> :exclude_building_id"
        params["exclude_building_id"] = int(exclude_building_id)

    rows = conn.execute(
        text(
            f"""
            SELECT DISTINCT ON (pts.building_id)
                pts.building_id,
                b.zhuang_id,
                b.unique_code,
                b.address,
                b.structure_type,
                b.build_year,
                pts.detection_date,
                pts.edition_era,
                pts.grade_code,
                pts.grade_raw,
                pts.damage_desc,
                pts.defect_tags,
                pts.suggestion
            FROM published_timeline_snapshot pts
            LEFT JOIN buildings b ON b.building_id = pts.building_id
            WHERE pts.publish_id = :publish_id
              AND pts.track = :track
              AND pts.mapping_status = 'mapped'
              {org_sql}
              {excl_sql}
            ORDER BY pts.building_id, pts.detection_date DESC NULLS LAST, pts.row_no ASC
            """
        ),
        params,
    ).mappings().all()

    allowed_labels = set(CLASSES.get(track, ()))
    fmap = _extract_fact_values(facts)
    target_struct = fmap.get("building.structure_type", "")
    target_era = fmap.get("building.build_year_era", "")
    query_blob = " ".join(
        [
            # 用户自述同样要过滤否定句：'没有掉块' 不应把 '掉块' 变成检索关键词。
            _strip_negated_clauses(user_text or ""),
            fmap.get("damage.part", ""),
            fmap.get("damage.load_bearing_part", ""),
            fmap.get("damage.trend", ""),
        ]
    )
    query_kws = [
        kw
        for kw in (
            "外墙", "饰面砖", "屋面", "承重墙", "梁", "柱", "楼板", "基础", "地基",
            "裂缝", "开裂", "脱落", "掉块", "空鼓", "渗漏", "漏水", "锈蚀", "剥落", "倾斜", "沉降",
        )
        if kw in query_blob
    ]

    scored: list[tuple[float, float, dict[str, Any]]] = []
    for r in rows:
        label = str(r.get("grade_code") or "").strip()
        if label not in allowed_labels:
            continue
        sim = 0.20
        r_struct = str(r.get("structure_type") or "")
        if target_struct and target_struct != "不知道" and r_struct:
            if target_struct == r_struct or target_struct[:2] in r_struct:
                sim += 0.35
        r_era = _build_year_era_bin(r.get("build_year"))
        if target_era and target_era != "不知道" and r_era:
            if target_era == r_era:
                sim += 0.25
            elif target_era in _ERA_ORDER and r_era in _ERA_ORDER:
                if abs(_ERA_ORDER.index(target_era) - _ERA_ORDER.index(r_era)) == 1:
                    sim += 0.12

        desc = _strip_negated_clauses(str(r.get("damage_desc") or ""))
        text_pool = f"{desc} {' '.join(r.get('defect_tags') or [])}"
        if query_kws:
            sim += 0.40 * _keyword_hit_ratio(query_kws, text_pool)

        era_str = str(r.get("edition_era") or "")
        w_era = 1.0 if any(k in era_str for k in ("2024", "2015", "2021", "272")) else 0.7
        weight = round(sim * w_era, 4)
        scored.append((sim, weight, dict(r)))

    scored.sort(key=lambda item: (-item[0], -item[1]))
    # Keep ALL matching records across the entire authorized corpus (no 300/30 truncation)
    strong_matches = [(w, r) for sim, w, r in scored if sim >= 0.45]
    any_matches = [(w, r) for sim, w, r in scored if sim > 0.201]
    top_scored = strong_matches or any_matches or [(w, r) for _, w, r in scored]

    label_weights: dict[str, float] = {}
    neighbors: list[dict[str, Any]] = []
    for idx, (w, r) in enumerate(top_scored, start=1):
        label = str(r["grade_code"]).strip()
        label_weights[label] = label_weights.get(label, 0.0) + w
        code = str(r.get("zhuang_id") or r.get("unique_code") or f"#{r['building_id']}").strip()
        addr = str(r.get("address") or "").strip()
        alias = f"{addr}（编号 {code}）" if addr else f"编号 {code}"
        det_date = r.get("detection_date")
        neighbors.append(
            {
                "alias": alias,
                "track": track,
                "label": label,
                "edition_era": r.get("edition_era"),
                "detection_date": det_date.isoformat() if hasattr(det_date, "isoformat") else det_date,
                "similarity": round(w, 3),
                "damage_summary": str(r.get("damage_desc") or "")[:90],
                "suggestion": str(r.get("suggestion") or "").strip(),
                "sample_kind": "historical_similar_sample",
            }
        )

    # Apply transparent engineering severity prior on safety when damage facts are confirmed
    if track == "safety" and label_weights:
        load_bearing = fmap.get("damage.involves_load_bearing") == "是"
        crack_bin = fmap.get("crack.width_bin", "")
        trend = fmap.get("damage.trend", "")
        extent = fmap.get("damage.extent_bin", "")
        falling = fmap.get("repair.active_falling_risk") == "是"

        sev_score = 0
        if load_bearing:
            sev_score += 2
        if crack_bin == ">1.5mm":
            sev_score += 2
        elif crack_bin == "0.3~1.5mm":
            sev_score += 1
        if trend == "持续扩展":
            sev_score += 2
        elif trend == "周期性反复":
            sev_score += 1
        if extent == "大面积/整片":
            sev_score += 2
        elif extent == "多处分散":
            sev_score += 1
        if falling:
            sev_score += 1

        if sev_score >= 6:
            prior = {"Dsu": 2.0, "Csu": 1.6, "Bsu": 0.4, "Asu": 0.1}
        elif sev_score >= 4:
            prior = {"Csu": 2.2, "Bsu": 1.0, "Dsu": 0.6, "Asu": 0.2}
        elif sev_score >= 2:
            prior = {"Bsu": 2.0, "Csu": 0.9, "Asu": 0.7, "Dsu": 0.2}
        else:
            prior = {"Asu": 1.8, "Bsu": 1.5, "Csu": 0.3, "Dsu": 0.1}

        for g, mult in prior.items():
            if g in label_weights:
                label_weights[g] = label_weights[g] * mult

    sum_w = sum(label_weights.values())
    sum_w2 = sum(w * w for w, _ in top_scored)
    n_eff = round((sum(w for w, _ in top_scored) ** 2) / sum_w2, 2) if sum_w2 > 0 else 0.0
    distribution = (
        {k: round(v / sum_w, 4) for k, v in sorted(label_weights.items(), key=lambda x: -x[1])}
        if sum_w > 0
        else {}
    )

    sample_count = len(top_scored)
    if track == "repair_fund" and (hard_blocked or exclusion_hits):
        return (
            distribution,
            n_eff,
            sample_count,
            "ineligible",
            "blocked",
            "命中反向排除前提（保修期内/户内专有/人为破坏），初步判断不符合专项维修资金使用条件。",
            neighbors[:10],
        )

    if not distribution:
        return (
            {},
            0.0,
            0,
            None,
            "insufficient",
            "同机构暂无同轨道可比历史样本，建议结合现场实测判断。",
            [],
        )

    top_grade, top_prob = next(iter(distribution.items()))
    outcome = "preliminary_tendency" if top_prob >= 0.40 else "preliminary_divergent"
    if track == "safety":
        sev_map = {
            "Asu": "低风险（安全）",
            "Bsu": "轻中度风险（基本安全）",
            "Csu": "中重度风险（局部危险，建议尽快现场检测加固）",
            "Dsu": "高风险（整幢危险，建议立即专业检测解危）",
        }
        if is_near_tie_distribution(distribution):
            pairs = list(distribution.items())
            first_grade, first_prob = pairs[0][0], float(pairs[0][1])
            second_grade, second_prob = pairs[1][0], float(pairs[1][1])
            low, high = sorted(
                (first_grade, second_grade), key=_SAFETY_GRADE_ORDER.index
            )
            summary = (
                f"参考 {sample_count} 条相似历史样本及现场特征，{low} 与 {high} 两级支持接近"
                f"（{first_grade} {round(first_prob * 100)}%、"
                f"{second_grade} {round(second_prob * 100)}%），"
                "暂不宜给出单一等级，建议现场检测定级。"
            )
        else:
            summary = (
                f"参考 {sample_count} 条相似历史样本及现场特征，初步倾向 {top_grade} 级"
                f"（{sev_map.get(top_grade, top_grade)}，参考占比 {round(top_prob * 100)}%）。"
            )
    else:
        summary = (
            f"参考 {sample_count} 条相似历史案例，未见排除前提，初步倾向「符合维修条件」"
            f"（占比 {round(top_prob * 100)}%，最终仍须核验保修与完工验收原件）。"
            if top_grade == "eligible"
            else f"参考 {sample_count} 条相似历史案例，初步倾向「不符合维修条件」（占比 {round(top_prob * 100)}%）。"
        )
    return distribution, n_eff, sample_count, top_grade, outcome, summary, neighbors[:10]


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
            "publish_id": int(publish_id),
            "track": track,
            "limit": limit,
        }
        org_sql = ""
        if not is_all_org_access(org_code):
            org_sql = " AND org_scope = 'assigned' AND org_code = :org_code"
            params["org_code"] = org_code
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
                  AND track = :track
                  AND mapping_status = 'mapped'
                  {org_sql}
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
        halt_on_emergency=not get_settings().internal_unmasked_mode,
        has_historical_repair_suggestion=has_historical_repair_suggestion,
    )

    unmasked = get_settings().internal_unmasked_mode
    for t in tracks:
        t_verdict = rule_eval.track_verdicts.get(t)
        published_bt = get_published_backtest_for_track(conn, track=t, publish_id=publish_id)
        if unmasked:
            (
                dist,
                n_eff,
                sample_count,
                tendency_grade,
                outcome,
                summary,
                neighbors_out,
            ) = _collect_preliminary_similar_inference(
                conn,
                org_code=org_code,
                publish_id=publish_id,
                exclude_building_id=building_id,
                track=t,
                facts=facts,
                user_text=user_text,
                hard_blocked=bool(t_verdict and t_verdict.hard_blocked),
                exclusion_hits=tuple(t_verdict.exclusion_hits) if t_verdict else (),
            )
            mode = t_verdict.diagnostic_mode if t_verdict is not None else "rule_only"
            reason_code = t_verdict.reason_code if t_verdict is not None else "preliminary_similarity"
            upsert_case_inference_diagnostic(
                conn,
                case_id=case_id, fact_version=fact_version, track=t, publish_id=publish_id,
                rule_version=rule_eval.rule_version, evidence_refs=list(evidence_refs),
                mode=mode, reason_code=reason_code,
                payload={
                    "summary": summary, "distribution": dist,
                    "n_eff": n_eff, "sample_count": sample_count,
                    "tendency_grade": tendency_grade, "outcome": outcome,
                    "neighbors": neighbors_out,
                    "hard_blocked": bool(t_verdict.hard_blocked) if t_verdict else False,
                    "block_reasons": list(t_verdict.block_reasons) if t_verdict else [],
                    "has_published_backtest": published_bt is not None,
                    "note": "基于同机构相似历史案例与已确认特征给出的初步倾向参考，最终等级以现场复核为准",
                },
            )
            continue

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
                    "outcome": str(payload.get("outcome") or diag["mode"]),
                    "tendency_grade": payload.get("tendency_grade"),
                    "distribution": dict(payload.get("distribution") or {}),
                    "n_eff": float(payload.get("n_eff") or 0.0),
                    "sample_count": int(payload.get("sample_count") or 0),
                    "sample_note": str(payload.get("note") or "同机构历史目录样本（最多30幢），非相似度检索或本楼结论"),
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

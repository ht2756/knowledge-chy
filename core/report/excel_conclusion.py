"""Pure builder for Excel-style preliminary 5-column appraisal conclusions."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from core.inference import is_near_tie_distribution

_SAFETY_GRADE_META: dict[str, dict[str, str]] = {
    "Asu": {
        "code": "108100101100",
        "name": "Asu级（安全 · 轻微或无结构损伤）",
        "severity": "低风险（安全）",
        "explanation": "结构安全性符合国家现行标准规范要求，承载力与构造满足正常使用要求，暂未发现影响整体安全性的明显结构缺陷。",
        "suggestion": "建议按常规周期开展日常巡检与一般性维护；使用过程中未经技术鉴定或设计许可，不得擅自拆改主体结构或超载使用。",
    },
    "Bsu": {
        "code": "108100101101",
        "name": "Bsu级（基本安全 · 局部轻中度缺陷）",
        "severity": "轻中度风险（基本安全）",
        "explanation": "安全性略低于现行标准对 Asu 级的规定，存在局部一般性缺陷或非承重/轻度构件损伤，尚不显著影响整体结构安全，可结合日常维护或局部修缮处理。",
        "suggestion": "建议对局部损伤部位开展针对性修缮或局部修复处理，使用过程中不得随意变更荷载与使用用途，并定期跟踪复查损伤发展情况。",
    },
    "Csu": {
        "code": "108100101102",
        "name": "Csu级（局部危房 · 中重度结构风险）",
        "severity": "中重度风险（局部危险）",
        "explanation": "不符合国家现行标准规范的安全性要求，部分承重构件或局部结构存在较明显损伤或扩展性隐患，影响局部或整体安全性能，建议尽快开展现场实体检测并采取针对性加固或排险措施。",
        "suggestion": "建议尽快委托有资质的检测鉴定机构开展现场实体检测与承载力复核验算，并结合检测结果对受损构件采取针对性加固、局部维修或排险处理措施。",
    },
    "Dsu": {
        "code": "108100101103",
        "name": "Dsu级（整幢危房 · 严重高风险）",
        "severity": "高风险（整幢危险）",
        "explanation": "严重不符合国家现行标准规范的安全性要求，主要承重体系或地基基础存在严重安全隐患，危及整幢房屋安全，须立即组织专业机构现场检测与应急解危处置。",
        "suggestion": "建议立即停止危险区域使用、组织人员安全撤离并设置警戒隔离，尽快由专业单位开展应急排险、整体加固或解危处置。",
    },
}

_REPAIR_GRADE_META: dict[str, dict[str, str]] = {
    "eligible": {
        "code": "114100100100",
        "name": "符合维修条件（初步倾向适用专项维修资金）",
        "severity": "初步符合维修资金使用倾向",
        "explanation": "未命中质量保修期内、户内专有部分或人为/使用不当破坏等排除前提，且与同机构历史专项维修资金适用案例特征一致（最终审批仍须核验保修、共用部位及既往完工验收原件）。",
        "suggestion": "建议核验质量保修期、共用部位权属及既往完工验收原件后，对受损共用部位编制专项维修或局部修缮方案并按程序实施，完工后留存验收归档资料。",
    },
    "ineligible": {
        "code": "114100100101",
        "name": "不符合维修条件（命中不适用/排除前提）",
        "severity": "不符合维修资金使用条件",
        "explanation": "因涉事部位仍在质量保修期内、属于户内专有部分或由使用不当/人为破坏造成，不符合《北京市住宅专项维修资金使用审核标准》（京建发〔2010〕272号）使用前提。",
        "suggestion": "不符合专项维修资金直接列支条件，建议由建设/施工单位在保修期内履行保修义务，或由相关责任主体自行组织修缮处理并加强日常巡查。",
    },
}

_ERA_LABELS = {
    "pre_1980": "1970年代及以前",
    "1980s": "1980年代",
    "1990_2001": "1990年代-2001年",
    "2002_2010": "2002-2010年",
    "post_2011": "2011年及以后",
}

_SAFETY_GRADE_ORDER = ("Asu", "Bsu", "Csu", "Dsu")

_SEVERITY_SHORT = {
    "Asu": "低风险",
    "Bsu": "轻中度风险",
    "Csu": "中重度风险（局部危险）",
    "Dsu": "高风险（整幢危险）",
}

# 前两名概率接近时，不再用单一等级做标题，避免把接近平票写成确定结论。
# 阈值集中在 core.inference.is_near_tie_distribution，保证报告与推断摘要一致。


def _sorted_grade_distribution(dist: Mapping[str, Any]) -> list[tuple[str, float]]:
    pairs = [
        (str(k), float(v or 0.0))
        for k, v in (dist or {}).items()
        if str(k) in _SAFETY_GRADE_ORDER and float(v or 0.0) > 0
    ]
    pairs.sort(key=lambda item: item[1], reverse=True)
    return pairs


def _is_near_tie(dist: Mapping[str, Any]) -> bool:
    return is_near_tie_distribution(dist)


def _is_affirmative(value: Any) -> bool:
    return str(value or "").strip().lower() in {"是", "有", "true", "yes"}


def _has_whole_building_instability(fmap: Mapping[str, str]) -> bool:
    """已确认事实中出现即时/整幢失稳迹象时，Dsu 预警可直通置顶。"""
    return (
        _is_affirmative(fmap.get("repair.active_falling_risk"))
        or _is_affirmative(fmap.get("damage.obvious_danger_or_tilt"))
    )


def _supports_foundation_diagnosis(fmap: Mapping[str, str]) -> bool:
    return (
        fmap.get("damage.part") == "基础"
        or fmap.get("damage.load_bearing_part") == "基础"
    )


def _fact_value_map(facts: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for f in facts:
        status = str(f.get("verify_status") or "")
        if status in {"superseded", "pending"}:
            continue
        fk = str(f.get("fact_key") or "")
        if not fk:
            continue
        fv = f.get("fact_value")
        val = fv.get("value") if isinstance(fv, dict) else fv
        if val is None and "value" in f:
            val = f.get("value")
        if val is not None and str(val).strip():
            out[fk] = str(val).strip()
    return out


def _format_pct(p: float) -> str:
    pct = p * 100
    if 0 < pct < 1:
        return "<1%"
    return f"{round(pct)}%"


def _format_distribution_summary(dist: Mapping[str, Any]) -> str:
    if not dist:
        return ""
    pairs = sorted(
        ((str(k), float(v or 0.0)) for k, v in dist.items()),
        key=lambda item: -item[1],
    )
    return "、".join(f"{k} {_format_pct(p)}" for k, p in pairs if p > 0)


def build_excel_conclusion(
    *,
    tracks: Sequence[str],
    facts: Sequence[Mapping[str, Any]],
    inference_tracks: Sequence[Mapping[str, Any]],
    history_events: Sequence[Mapping[str, Any]] = (),
    initial_description: str = "",
    building_label: str = "",
    emergency_active: bool = False,
) -> dict[str, Any]:
    """Build the 5 Excel-aligned conclusion fields for quick severity & eligibility insight."""
    fmap = _fact_value_map(facts)

    # 1. 现场检查检测情况及主要损坏 (AD)
    ad_parts: list[str] = []
    if building_label and "未绑定" not in building_label:
        ad_parts.append(f"对象：{building_label}。")
    era = _ERA_LABELS.get(fmap.get("building.build_year_era", ""), "")
    struct = fmap.get("building.structure_type", "")
    if era or struct:
        ad_parts.append(
            f"房屋概况：{'，'.join(x for x in (era + '建' if era else '', struct) if x)}。"
        )
    if initial_description and not initial_description.startswith("请开始本次"):
        ad_parts.append(f"自述情况：{initial_description.strip().rstrip('。')}。")

    damage_details: list[str] = []
    if fmap.get("damage.part"):
        damage_details.append(f"损坏部位为{fmap['damage.part']}")
    if fmap.get("damage.load_bearing_part") and fmap["damage.load_bearing_part"] != "非承重构件":
        damage_details.append(f"涉及{fmap['damage.load_bearing_part']}")
    elif fmap.get("damage.involves_load_bearing") == "是":
        damage_details.append("涉及主体承重构件")
    elif fmap.get("damage.involves_load_bearing") == "否":
        damage_details.append("仅非承重/围护饰面部位")
    if fmap.get("crack.width_bin") and fmap["crack.width_bin"] not in {"不适用", "不知道"}:
        damage_details.append(f"裂缝宽度 {fmap['crack.width_bin']}")
    if fmap.get("damage.extent_bin") and fmap["damage.extent_bin"] != "不知道":
        damage_details.append(f"分布范围{fmap['damage.extent_bin']}")
    if fmap.get("damage.trend") and fmap["damage.trend"] != "不知道":
        damage_details.append(f"发展趋势为{fmap['damage.trend']}")
    if fmap.get("repair.active_falling_risk") == "是":
        damage_details.append("当前存在活动性掉块或明显险情")
    if damage_details:
        ad_parts.append("核查特征：" + "，".join(damage_details) + "。")

    if history_events:
        latest_hist = history_events[-1]
        h_desc = str(latest_hist.get("damage_desc") or "").strip()
        h_date = str(latest_hist.get("date_label") or "历史").strip()
        if h_desc:
            ad_parts.append(f"历史档案参考（{h_date}）：{h_desc[:120]}")

    damage_and_inspection = " ".join(ad_parts) or "已按当前输入与问答情况完成现场特征采集。"

    # 2–5. Build code, name, explanation, rating_result per track
    by_track = {str(item.get("track")): item for item in inference_tracks}
    track_order = [t for t in tracks if t in by_track] or list(by_track.keys())

    codes: list[str] = []
    names: list[str] = []
    explanations: list[str] = []
    ratings: list[str] = []
    suggestions: list[str] = []
    severities: list[str] = []
    total_samples = 0
    max_n_eff = 0.0

    def _collect_neighbor_suggestions(
        neighbors: Sequence[Mapping[str, Any]], target_grade: str
    ) -> list[str]:
        matched: list[str] = []
        fallback: list[str] = []
        seen: set[str] = set()
        for nb in neighbors:
            raw_sug = str(nb.get("suggestion") or "").strip().replace("\n", " ")
            if not raw_sug or raw_sug in {"无", "无处理建议", "暂无", "/"} or raw_sug in seen:
                continue
            seen.add(raw_sug)
            clipped = raw_sug[:140] + ("…" if len(raw_sug) > 140 else "")
            if target_grade and str(nb.get("label") or "").strip() == target_grade:
                matched.append(clipped)
            else:
                fallback.append(clipped)
        return (matched or fallback)[:2]

    for t in track_order:
        inf = by_track[t]
        dist = dict(inf.get("distribution") or {})
        sample_count = int(inf.get("sample_count") or 0)
        n_eff = float(inf.get("n_eff") or 0.0)
        total_samples += sample_count
        max_n_eff = max(max_n_eff, n_eff)
        grade = str(inf.get("tendency_grade") or "").strip()
        dist_str = _format_distribution_summary(dist)
        nb_sugs = _collect_neighbor_suggestions(inf.get("neighbors") or [], grade)

        if t == "safety":
            meta = _SAFETY_GRADE_META.get(grade)
            if meta:
                pairs = _sorted_grade_distribution(dist)
                pair_grades = {g for g, _ in pairs}
                grade_in_dist = grade in pair_grades
                second_grade = pairs[1][0] if len(pairs) >= 2 else None
                near_tie = _is_near_tie(dist)
                whole_danger = emergency_active or _has_whole_building_instability(fmap)

                if (
                    near_tie
                    and grade_in_dist
                    and {grade, second_grade} == {"Csu", "Dsu"}
                    and not whole_danger
                ):
                    # Csu/Dsu 接近且没有整幢失稳事实：不以单一 Dsu 做标题，Dsu 降为上限警示。
                    csu_meta = _SAFETY_GRADE_META["Csu"]
                    dsu_meta = _SAFETY_GRADE_META["Dsu"]
                    codes.append(
                        f"{csu_meta['code']} / {dsu_meta['code']}（倾向接近，待现场定级）"
                    )
                    names.append(
                        "参考倾向：Csu 与 Dsu 接近（Csu 为主、Dsu 警示），待现场检测定级"
                    )
                    severities.append("中重度～高风险（局部危险为主，整幢危险待排除）")
                    load_bearing_confirmed = (
                        fmap.get("damage.involves_load_bearing") == "是"
                        or fmap.get("damage.load_bearing_part")
                        in {"承重墙", "梁", "柱", "楼板", "基础"}
                    )
                    target = "局部承重构件" if load_bearing_confirmed else "局部结构构件"
                    exp_txt = (
                        f"现有已确认事实可支持{target}存在较明显安全隐患；Csu 与 Dsu 两级支持接近，"
                        "按 Csu 级重点处置、Dsu 级作为风险上限，暂不形成单一等级。"
                        "尚缺倾斜、沉降、构件集损伤占比与承载力验算等子系统级证据，"
                        "须尽快现场实体检测定级。"
                    )
                    sug_txt = (
                        csu_meta["suggestion"]
                        + " 同时按 Dsu 级风险上限做好人员避险与警戒预案。"
                    )
                elif (
                    near_tie
                    and grade_in_dist
                    and not (grade == "Dsu" and whole_danger)
                    and second_grade
                ):
                    # 其他相邻等级接近：只给区间，不冒充单一等级。
                    # 第三名与第二名相差 <5 个百分点时也纳入区间，避免漏掉同票等级。
                    second_prob = pairs[1][1]
                    band = [g for g, p in pairs if p >= second_prob - 0.05]
                    band.sort(key=_SAFETY_GRADE_ORDER.index)
                    band_meta = [_SAFETY_GRADE_META[g] for g in band]
                    codes.append(
                        " / ".join(m["code"] for m in band_meta)
                        + "（倾向接近，待现场定级）"
                    )
                    names.append(
                        "参考倾向：" + " / ".join(band) + " 接近，待现场检测定级"
                    )
                    severities.append(
                        f"{_SEVERITY_SHORT[band[0]]}～{_SEVERITY_SHORT[band[-1]]}（待现场定级）"
                    )
                    exp_txt = (
                        f"已确认事实与同机构相似历史样本对 {' / '.join(band)} 等级的支持接近，"
                        "暂不宜给出单一等级；建议补充现场构件实测、变形观测与承载力复核后定级。"
                    )
                    sug_txt = (
                        _SAFETY_GRADE_META[band[0]]["suggestion"]
                        + f" 同时按 {band[-1]} 级风险做好相应处置预案。"
                    )
                else:
                    codes.append(meta["code"])
                    names.append(f"参考倾向：{meta['name']}")
                    severities.append(meta["severity"])
                    exp_txt = meta["explanation"]
                    if grade == "Dsu" and not _supports_foundation_diagnosis(fmap):
                        # 没有地基/基础事实时，不得替用户补造"地基基础严重隐患"。
                        exp_txt = exp_txt.replace("主要承重体系或地基基础", "主要承重体系")
                    sug_txt = meta["suggestion"]

                if dist_str:
                    exp_txt += (
                        f"（综合同机构 {sample_count} 条相似历史样本与现场严重度加权后的倾向："
                        f"{dist_str}）"
                    )
                explanations.append(exp_txt)
            else:
                codes.append("待现场复核定级")
                names.append(f"参考倾向：待进一步检测定级（分布：{dist_str or '样本不足'}）")
                severities.append("待现场定级")
                explanations.append(
                    "同类历史样本分布较为分散或有效样本不足，建议结合现场构件实测与荷载复核确定具体安全性等级。"
                )
                sug_txt = "建议先由专业技术人员开展现场查勘与构件损伤测绘，明确损坏范围后再采取相应修缮或加固措施。"
            if nb_sugs:
                sug_txt += f" 同类历史案例参考建议：{'；'.join(nb_sugs)}"
            suggestions.append(sug_txt)
            ratings.append(
                f"依据《房屋结构综合安全性鉴定标准》（DB11/T 637-2024）、《民用建筑可靠性鉴定标准》（GB 50292-2015）、"
                f"《既有建筑鉴定与加固通用规范》（GB 55021-2021），结合 {sample_count} 条相似历史样本（有效样本数 {n_eff:.1f}）"
                f"给出初步严重程度参考；最终法定评级以现场实体检测验算为准。"
            )
        elif t == "repair_fund":
            meta = _REPAIR_GRADE_META.get(grade)
            if meta:
                codes.append(meta["code"])
                names.append(f"参考倾向：{meta['name']}")
                severities.append(meta["severity"])
                exp_txt = meta["explanation"]
                if dist_str:
                    exp_txt += f"（同机构 {sample_count} 条样本分布：{dist_str}）"
                explanations.append(exp_txt)
                sug_txt = meta["suggestion"]
            else:
                codes.append("待核验条件")
                names.append("参考倾向：需核验保修期/共用部位/完工验收原件")
                severities.append("条件待核")
                explanations.append("尚未完成专项维修资金适用前提的全部核验，须补充现场与权属/验收原件后确认。")
                sug_txt = "建议先补充核验是否在质量保修期内、是否属共用部位以及既往完工验收记录，条件齐备后再按程序组织维修。"
            if nb_sugs:
                sug_txt += f" 同类历史案例参考建议：{'；'.join(nb_sugs)}"
            suggestions.append(sug_txt)
            ratings.append(
                f"依据《北京市住宅专项维修资金使用审核标准》（京建发〔2010〕272号）第 1.2、2.1、2.2、2.3 条，"
                f"并参考 {sample_count} 条历史案例给出初步倾向；正式申请须核验保修、共用部位及既往完工验收文件。"
            )

    if (
        emergency_active
        or _is_affirmative(fmap.get("repair.active_falling_risk"))
        or _is_affirmative(fmap.get("damage.obvious_danger_or_tilt"))
    ):
        suggestions.insert(
            0,
            "【现场应急处置提示】若现场仍存在掉块、倾斜或失稳风险，应优先落实人员避险、地面警戒隔离并及时联系应急排险。",
        )

    return {
        "title": "初步研判结论（参考）",
        "severity_badge": " ｜ ".join(severities) or "参考研判",
        "damage_and_inspection": damage_and_inspection,
        "conclusion_code": " / ".join(codes) or "待核",
        "conclusion_name": " ｜ ".join(names) or "待补充信息后研判",
        "conclusion_explanation": " ".join(explanations) or "已记录当前事实，请结合历史档案与现场复核确认。",
        "rating_result": " ".join(ratings) or "已完成初步规则核查，待现场复核。",
        "suggestion_conclusion": " ".join(suggestions) or "建议结合现场复核情况与历史档案制定后续维修、巡检或检测处置方案。",
        "is_preliminary": True,
        "sample_count": total_samples,
        "n_eff": round(max_n_eff, 2),
    }

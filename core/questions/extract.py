"""Deterministic extraction of structured Tier-1/Tier-2 facts from user text."""

from __future__ import annotations

import re
from typing import Sequence

from core.ontology.emergency import detect_active_emergency

_YEAR_RE = re.compile(r"(19\d{2}|20[0-2]\d)\s*年(?:建|建成|建造|份)?")
_DECADE_RE = re.compile(r"(?:上世纪\s*)?(70|80|90)\s*年代")
_MM_VAL_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:mm|毫米)", re.I)

_ACTIVE_NEG_RE = re.compile(
    r"(?:没有|未见|无|不|并非|停止|已修好)(?:出现|存在|在|正在)?(?:掉块|往下掉|脱落|倾斜|断裂|下沉|异响)"
)


def _year_to_era(year: int) -> str:
    if year < 1980:
        return "pre_1980"
    if year < 1990:
        return "1980s"
    if year <= 2001:
        return "1990_2001"
    if year <= 2010:
        return "2002_2010"
    return "post_2011"


def extract_facts_from_user_text(
    text: str | None,
    *,
    tracks: Sequence[str] = ("repair_fund", "safety"),
) -> list[tuple[str, str, str, str]]:
    """Extract unambiguous facts stated in user text.

    Returns a list of ``(question_id, fact_key, normalized_value, verify_status)``.
    Only extracts when explicitly stated in the user's description so missing
    inference inputs are still asked cleanly.
    """
    raw = (text or "").strip()
    if not raw or raw.startswith("事实确认/更新："):
        return []

    track_set = set(tracks or ("repair_fund", "safety"))
    extracted: dict[str, tuple[str, str, str, str]] = {}

    def _put(qid: str, fkey: str, val: str, status: str = "confirmed") -> None:
        extracted[fkey] = (qid, fkey, val, status)

    # 0. Explicit appraisal / project purpose (only when user explicitly states business type)
    has_repair_purpose = any(k in raw for k in ("专项维修资金", "维修资金", "维修基金", "公维"))
    has_safety_purpose = any(k in raw for k in ("安全鉴定", "安全性鉴定", "危房鉴定", "抗震鉴定"))
    has_daily_purpose = any(k in raw for k in ("日常巡检", "日常排查", "一般修缮"))
    if has_repair_purpose and has_safety_purpose:
        _put("q_assessment_purpose", "assessment.purpose_type", "维修资金+安全鉴定")
    elif has_repair_purpose:
        _put("q_assessment_purpose", "assessment.purpose_type", "专项维修资金使用")
    elif has_safety_purpose:
        _put("q_assessment_purpose", "assessment.purpose_type", "房屋安全鉴定")
    elif has_daily_purpose:
        _put("q_assessment_purpose", "assessment.purpose_type", "日常巡检/一般修缮")

    # 1. Active falling/danger risk
    if detect_active_emergency(raw):
        _put("q_active_falling_risk", "repair.active_falling_risk", "是")
    elif _ACTIVE_NEG_RE.search(raw):
        _put("q_active_falling_risk", "repair.active_falling_risk", "否")

    # 2. Build year era
    m_year = _YEAR_RE.search(raw)
    if m_year:
        _put("q_build_year_era", "building.build_year_era", _year_to_era(int(m_year.group(1))))
    else:
        m_dec = _DECADE_RE.search(raw)
        if m_dec:
            dec = m_dec.group(1)
            era = {"70": "pre_1980", "80": "1980s", "90": "1990_2001"}.get(dec)
            if era:
                _put("q_build_year_era", "building.build_year_era", era)

    # 3. Structure type (for safety)
    if "safety" in track_set:
        if "砖混" in raw:
            _put("q_structure_type", "building.structure_type", "砖混结构")
        elif any(k in raw for k in ("钢筋混凝土", "框架结构", "剪力墙结构", "框剪", "砼结构")):
            _put("q_structure_type", "building.structure_type", "钢筋混凝土结构")
        elif "钢结构" in raw:
            _put("q_structure_type", "building.structure_type", "钢结构")
        elif "砖木" in raw:
            _put("q_structure_type", "building.structure_type", "砖木结构")
        elif "木结构" in raw:
            _put("q_structure_type", "building.structure_type", "木结构")

    # 4. Damage part & load-bearing member
    if any(k in raw for k in ("地基", "基础")):
        _put("q_damage_part", "damage.part", "基础")
        if "safety" in track_set:
            _put("q_load_bearing_part", "damage.load_bearing_part", "基础")
            _put("q_involves_load_bearing", "damage.involves_load_bearing", "是")
    elif any(k in raw for k in ("承重墙", "剪力墙")):
        _put("q_damage_part", "damage.part", "承重墙")
        if "safety" in track_set:
            _put("q_load_bearing_part", "damage.load_bearing_part", "承重墙")
            _put("q_involves_load_bearing", "damage.involves_load_bearing", "是")
    elif any(k in raw for k in ("主梁", "悬挑梁", "圈梁", "过梁")):
        _put("q_damage_part", "damage.part", "承重墙")
        if "safety" in track_set:
            _put("q_load_bearing_part", "damage.load_bearing_part", "梁")
            _put("q_involves_load_bearing", "damage.involves_load_bearing", "是")
    elif any(k in raw for k in ("承重柱", "框架柱", "构造柱")):
        _put("q_damage_part", "damage.part", "承重墙")
        if "safety" in track_set:
            _put("q_load_bearing_part", "damage.load_bearing_part", "柱")
            _put("q_involves_load_bearing", "damage.involves_load_bearing", "是")
    elif "楼板" in raw or "顶板" in raw:
        _put("q_damage_part", "damage.part", "承重墙")
        if "safety" in track_set:
            _put("q_load_bearing_part", "damage.load_bearing_part", "楼板")
            _put("q_involves_load_bearing", "damage.involves_load_bearing", "是")
    elif any(k in raw for k in ("外墙", "饰面砖", "外立面", "外墙面")):
        _put("q_damage_part", "damage.part", "外墙")
    elif any(k in raw for k in ("屋面", "屋顶", "楼顶")):
        _put("q_damage_part", "damage.part", "屋面")
    elif any(k in raw for k in ("内墙", "户内墙面")):
        _put("q_damage_part", "damage.part", "内墙")

    # Explicit load-bearing yes/no if not already set
    if "safety" in track_set and "damage.involves_load_bearing" not in extracted:
        if any(k in raw for k in ("非承重", "不是承重", "不涉及承重", "仅饰面", "仅抹灰", "围护结构")):
            _put("q_involves_load_bearing", "damage.involves_load_bearing", "否")
            _put("q_load_bearing_part", "damage.load_bearing_part", "非承重构件")
        elif any(k in raw for k in ("承重构件", "主体结构")):
            _put("q_involves_load_bearing", "damage.involves_load_bearing", "是")

    # 5. Crack width bin
    if any(k in raw for k in ("无裂缝", "没有裂缝", "未见裂缝")):
        _put("q_crack_width_bin", "crack.width_bin", "不适用", "unknown")
    else:
        if any(k in raw for k in ("小于0.3", "<0.3", "0.3以下", "细微裂缝")):
            _put("q_crack_width_bin", "crack.width_bin", "<0.3mm")
        elif any(k in raw for k in ("0.3~1.5", "0.3-1.5", "0.3到1.5")):
            _put("q_crack_width_bin", "crack.width_bin", "0.3~1.5mm")
        elif any(k in raw for k in ("大于1.5", "超过1.5", ">1.5", "1.5以上")):
            _put("q_crack_width_bin", "crack.width_bin", ">1.5mm")
        else:
            m_mm = _MM_VAL_RE.search(raw)
            if m_mm:
                w = float(m_mm.group(1))
                if w < 0.3:
                    _put("q_crack_width_bin", "crack.width_bin", "<0.3mm")
                elif w <= 1.5:
                    _put("q_crack_width_bin", "crack.width_bin", "0.3~1.5mm")
                else:
                    _put("q_crack_width_bin", "crack.width_bin", ">1.5mm")

    # 6. Damage extent bin
    if any(k in raw for k in ("大面积", "整片", "整面", "普遍")):
        _put("q_damage_extent_bin", "damage.extent_bin", "大面积/整片")
    elif any(k in raw for k in ("多处", "分散", "几处")):
        _put("q_damage_extent_bin", "damage.extent_bin", "多处分散")
    elif any(k in raw for k in ("局部", "单点", "一处", "个别")):
        _put("q_damage_extent_bin", "damage.extent_bin", "局部单点")

    # 7. Damage trend
    if any(k in raw for k in ("持续扩展", "不断扩大", "一直在裂", "越来越大", "持续发展", "还在扩大")):
        _put("q_damage_trend", "damage.trend", "持续扩展")
    elif any(k in raw for k in ("周期性反复", "反复出现", "多次反复")):
        _put("q_damage_trend", "damage.trend", "周期性反复")
    elif any(k in raw for k in ("稳定无扩展", "没有扩展", "未扩展", "一直稳定", "无明显变化")):
        _put("q_damage_trend", "damage.trend", "稳定无扩展")

    # 8. Repair fund explicit exclusions
    if "repair_fund" in track_set:
        if any(k in raw for k in ("已过保修", "过了保修", "超过保修", "不在保修")):
            _put("q_within_warranty", "repair.within_warranty", "否")
        elif any(k in raw for k in ("还在保修", "仍在保修", "保修期内")):
            _put("q_within_warranty", "repair.within_warranty", "是")

        if any(k in raw for k in ("户内专有", "室内专有", "属于户内")):
            _put("q_is_common_part", "repair.is_common_part", "否")
        elif any(k in raw for k in ("共用部位", "公共部位", "外墙", "屋面")):
            _put("q_is_common_part", "repair.is_common_part", "是")

        if any(k in raw for k in ("人为破坏", "使用不当", "装修砸坏", "业主破坏")):
            _put("q_improper_use", "repair.improper_use_or_third_party", "是")
        elif any(k in raw for k in ("自然老化", "非人为", "正常风化")):
            _put("q_improper_use", "repair.improper_use_or_third_party", "否")

    return list(extracted.values())

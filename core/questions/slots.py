"""Canonical Tier 1 & Tier 2 slot definitions and S3-compatible question catalog."""

from __future__ import annotations

from typing import Any

from core.ontology.vocab import normalize_answer_value

from .models import QuestionOption, SlotSpec

UNKNOWN_ANSWER_OPTIONS: tuple[QuestionOption, ...] = (
    QuestionOption("不知道", "不知道"),
    QuestionOption("无法现场测得", "无法现场测得"),
    QuestionOption("不适用", "不适用"),
)

# Exact Wave-02 S3 Tier-1 definition kept 1:1 for backward compatibility
TIER1_QUESTIONS_DEF: list[dict[str, Any]] = [
    {
        "question_id": "q_active_falling_risk",
        "fact_key": "repair.active_falling_risk",
        "label": "当前是否正在掉块或存在即时险情",
        "prompt": "现场当前是否正在掉块、往下掉或存在明显倾斜/承重构件断裂等即时险情？",
        "why_asked": "若现场存在正在掉块或结构明显倾斜等即时险情，须优先置顶应急避险并禁止靠近取证（参考京建发〔2010〕272号第2.3条，第2页）。",
        "clause_ref": "京建发〔2010〕272号 第2.3条（第2页）",
        "options": [
            {"value": "是", "label": "是（正在掉块/存在即时险情）"},
            {"value": "否", "label": "否（无正在掉块等即时险情）"},
            {"value": "不知道", "label": "不知道"},
        ],
    },
    {
        "question_id": "q_completion_or_review_record",
        "fact_key": "repair.completion_or_review_record",
        "label": "是否有上次完工/验收或复查记录",
        "prompt": "是否有上次维修的完工/验收记录或施工后复查记录？",
        "why_asked": "历史台账中的“多次局部维修”或处理建议不能证明上次工程已完工验收；缺少完工/验收或复查记录时，无法确认是否属于修后复发。",
        "clause_ref": "S0-B 缺证核查边界",
        "options": [
            {"value": "有（用户自述，未核验原件）", "label": "有相关记录（待线下核验原件）"},
            {"value": "无", "label": "无完工/复查记录"},
            {"value": "不知道", "label": "不知道"},
        ],
    },
    {
        "question_id": "q_same_part_confirmed",
        "fact_key": "repair.same_part_confirmed",
        "label": "是否确认与历史记录同一部位",
        "prompt": "是否能确认本次新脱落/损坏部位与历史档案记载为同一部位？",
        "why_asked": "未确认两次是否为同一部位时，无法判断是否属于同一部位维修后复发。",
        "clause_ref": "S0-B 缺证核查边界",
        "options": [
            {"value": "是", "label": "是（确认同一部位）"},
            {"value": "否", "label": "否（不同部位）"},
            {"value": "不知道", "label": "不知道"},
        ],
    },
    {
        "question_id": "q_within_warranty",
        "fact_key": "repair.within_warranty",
        "label": "是否仍在质量保修期内",
        "prompt": "涉事部位或设施设备当前是否仍在法定或《住宅质量保证书》承诺的质量保修期内？",
        "why_asked": "依据京建发〔2010〕272号第2.1、2.2条（第1页），仍在保修期内的部位不适用住宅专项维修资金。",
        "clause_ref": "京建发〔2010〕272号 第2.1、2.2条（第1页）",
        "options": [
            {"value": "是", "label": "是（仍在保修期内）"},
            {"value": "否", "label": "否（已过保修期）"},
            {"value": "不知道", "label": "不知道"},
        ],
    },
    {
        "question_id": "q_is_common_part",
        "fact_key": "repair.is_common_part",
        "label": "是否属于住宅共用部位",
        "prompt": "本次损坏部位是否属于住宅共用部位、共用设施设备（而非户内专有部分）？",
        "why_asked": "依据京建发〔2010〕272号第2.2条（第1页），仅住宅共用部位、共用设施设备可按规定使用专项维修资金。",
        "clause_ref": "京建发〔2010〕272号 第2.2条（第1页）",
        "options": [
            {"value": "是", "label": "是（属于共用部位）"},
            {"value": "否", "label": "否（属于户内专有部分）"},
            {"value": "不知道", "label": "不知道"},
        ],
    },
    {
        "question_id": "q_improper_use",
        "fact_key": "repair.improper_use_or_third_party",
        "label": "是否因使用不当或人为破坏造成",
        "prompt": "本次损坏是否因住宅所有权人、使用人或第三方使用不当/人为破坏造成？",
        "why_asked": "依据京建发〔2010〕272号第1.2条（第1页），使用不当造成损坏由责任人承担维修责任，不适用本标准。",
        "clause_ref": "京建发〔2010〕272号 第1.2条（第1页）",
        "options": [
            {"value": "是", "label": "是（人为或使用不当造成）"},
            {"value": "否", "label": "否（自然老化/非人为）"},
            {"value": "不知道", "label": "不知道"},
        ],
    },
]

QUESTION_BY_ID: dict[str, dict[str, Any]] = {
    q["question_id"]: q for q in TIER1_QUESTIONS_DEF
}

# Wave-04 multi-track Tier 1 ordered slots:
# 1. Immediate danger -> 2. Target building -> 3. Damage part -> 4. Build year era
# -> 5. repair_fund reverse exclusions & completion/same-part -> 6. safety load-bearing
TIER1_SLOTS: tuple[SlotSpec, ...] = (
    SlotSpec(
        slot_id="t1_active_danger",
        question_id="q_active_falling_risk",
        fact_key="repair.active_falling_risk",
        tier=1,
        priority=10,
        tracks=("repair_fund", "safety"),
        label="当前是否存在活动性险情",
        prompt="现场当前是否正在掉块、往下掉或存在明显倾斜/承重构件断裂/地基下沉/结构异响等现象？",
        why_asked="用于识别当前是否处于持续掉块、明显倾斜或构件断裂等活动期损伤，作为后续修缮紧迫度与结构安全研判依据。",
        clause_ref="京建发〔2010〕272号 第2.3条；DB11/T 637-2024 第11.2.9条",
        options=(
            QuestionOption("是", "是（正在掉块/存在即时险情）"),
            QuestionOption("否", "否（无即时险情）"),
            QuestionOption("不知道", "不知道"),
        ),
        is_evidence_gathering=False,
    ),
    SlotSpec(
        slot_id="t1_building_subject",
        question_id="q_building_subject_confirmed",
        fact_key="building.subject_confirmed",
        tier=1,
        priority=20,
        tracks=("repair_fund", "safety"),
        label="评估对象楼幢确认",
        prompt="请确认本次评估仅针对当前选定的目标楼幢（未混入相邻楼幢情况）？",
        why_asked="须严格隔离目标楼幢与相邻楼幢事实，防止串楼污染结论。",
        clause_ref="评估对象隔离规则",
        options=(
            QuestionOption("是", "是（仅针对本楼幢）"),
            QuestionOption("否", "否（涉及其他楼幢，需澄清）"),
            QuestionOption("不知道", "不知道"),
        ),
        is_evidence_gathering=False,
    ),
    SlotSpec(
        slot_id="t1_damage_part",
        question_id="q_damage_part",
        fact_key="damage.part",
        tier=1,
        priority=30,
        tracks=("repair_fund", "safety"),
        label="损坏发生部位",
        prompt="本次损坏主要发生在哪个具体部位？",
        why_asked="损坏部位决定是否属于共用部位（272号）以及是否涉及主体承重构件（GB 55021）。",
        clause_ref="京建发〔2010〕272号 第2.2条；GB 55021-2021 第4.2.1条",
        options=(
            QuestionOption("外墙", "外墙/饰面砖/抹灰层"),
            QuestionOption("屋面", "屋面/屋顶"),
            QuestionOption("承重墙", "承重墙/梁/柱/楼板"),
            QuestionOption("基础", "地基/基础"),
            QuestionOption("内墙", "户内墙面/专有部位"),
            QuestionOption("不知道", "不知道"),
        ),
    ),
    SlotSpec(
        slot_id="t1_build_year_era",
        question_id="q_build_year_era",
        fact_key="building.build_year_era",
        tier=1,
        priority=40,
        tracks=("safety", "repair_fund"),
        label="房屋建造年代段",
        prompt="该房屋建造年代属于哪个时期？",
        why_asked="依据 DB11/T 637-2024 第3.3.2条（第19页），建造年代段直接决定原设计标准与后续工作年限分支。",
        clause_ref="DB11/T 637-2024 第3.3.2条（第19页）",
        options=(
            QuestionOption("pre_1980", "1970年代及以前"),
            QuestionOption("1980s", "1980年代"),
            QuestionOption("1990_2001", "1990年代-2001年"),
            QuestionOption("2002_2010", "2002-2010年"),
            QuestionOption("post_2011", "2011年及以后"),
            QuestionOption("不知道", "不知道"),
        ),
    ),
    SlotSpec(
        slot_id="t1_within_warranty",
        question_id="q_within_warranty",
        fact_key="repair.within_warranty",
        tier=1,
        priority=50,
        tracks=("repair_fund",),
        label="是否仍在质量保修期内",
        prompt="涉事部位或设施设备当前是否仍在法定或《住宅质量保证书》承诺的质量保修期内？",
        why_asked="依据京建发〔2010〕272号第2.1、2.2条（第1页），仍在保修期内的部位不适用住宅专项维修资金。",
        clause_ref="京建发〔2010〕272号 第2.1、2.2条（第1页）",
        options=(
            QuestionOption("是", "是（仍在保修期内）"),
            QuestionOption("否", "否（已过保修期）"),
            QuestionOption("不知道", "不知道"),
        ),
    ),
    SlotSpec(
        slot_id="t1_is_common_part",
        question_id="q_is_common_part",
        fact_key="repair.is_common_part",
        tier=1,
        priority=60,
        tracks=("repair_fund",),
        label="是否属于住宅共用部位",
        prompt="本次损坏部位是否属于住宅共用部位、共用设施设备（而非户内专有部分）？",
        why_asked="依据京建发〔2010〕272号第2.2条（第1页），仅住宅共用部位、共用设施设备可按规定使用专项维修资金。",
        clause_ref="京建发〔2010〕272号 第2.2条（第1页）",
        options=(
            QuestionOption("是", "是（属于共用部位）"),
            QuestionOption("否", "否（属于户内专有部分）"),
            QuestionOption("不知道", "不知道"),
        ),
    ),
    SlotSpec(
        slot_id="t1_improper_use",
        question_id="q_improper_use",
        fact_key="repair.improper_use_or_third_party",
        tier=1,
        priority=70,
        tracks=("repair_fund",),
        label="是否因使用不当或人为破坏造成",
        prompt="本次损坏是否因住宅所有权人、使用人或第三方使用不当/人为破坏造成？",
        why_asked="依据京建发〔2010〕272号第1.2条（第1页），使用不当造成损坏由责任人承担维修责任，不适用本标准。",
        clause_ref="京建发〔2010〕272号 第1.2条（第1页）",
        options=(
            QuestionOption("是", "是（人为或使用不当造成）"),
            QuestionOption("否", "否（自然老化/非人为）"),
            QuestionOption("不知道", "不知道"),
        ),
    ),
    SlotSpec(
        slot_id="t1_completion_record",
        question_id="q_completion_or_review_record",
        fact_key="repair.completion_or_review_record",
        tier=1,
        priority=80,
        tracks=("repair_fund",),
        label="是否有上次完工/验收或复查记录",
        prompt="是否有上次维修的完工/验收记录或施工后复查记录？",
        why_asked="历史台账中的维修建议或局部修补不能证明工程已完工验收；缺完工/复查记录时无法确认复发。",
        clause_ref="S0-B 缺证核查边界",
        options=(
            QuestionOption("有（用户自述，未核验原件）", "有相关记录（待线下核验原件）"),
            QuestionOption("无", "无完工/复查记录"),
            QuestionOption("不知道", "不知道"),
        ),
        intents=("recurrence_check", "new_case", "emergency_report"),
    ),
    SlotSpec(
        slot_id="t1_same_part",
        question_id="q_same_part_confirmed",
        fact_key="repair.same_part_confirmed",
        tier=1,
        priority=90,
        tracks=("repair_fund",),
        label="是否确认与历史记录同一部位",
        prompt="是否能确认本次新脱落/损坏部位与历史档案记载为同一部位？",
        why_asked="未确认两次是否为同一部位时，无法判断是否属于同一部位维修后复发。",
        clause_ref="S0-B 缺证核查边界",
        options=(
            QuestionOption("是", "是（确认同一部位）"),
            QuestionOption("否", "否（不同部位）"),
            QuestionOption("不知道", "不知道"),
        ),
        intents=("recurrence_check", "new_case", "emergency_report"),
    ),
    SlotSpec(
        slot_id="t1_load_bearing",
        question_id="q_involves_load_bearing",
        fact_key="damage.involves_load_bearing",
        tier=1,
        priority=100,
        tracks=("safety",),
        label="是否涉及主体结构承重构件",
        prompt="本次损伤或拆改是否涉及主体结构承重构件（承重柱、承重墙、主梁、悬挑梁、楼板、屋架或地基基础）？",
        why_asked="依据 GB 55021-2021 第4.2.1条（第17页），主体承重构件与非承重围护构件的安全性评定路径不同。",
        clause_ref="GB 55021-2021 第4.2.1条（第17页）",
        options=(
            QuestionOption("是", "是（涉及承重构件）"),
            QuestionOption("否", "否（仅非承重/围护饰面）"),
            QuestionOption("不知道", "不知道"),
        ),
    ),
)

# Predefined discrete/binned Tier-2 slots ONLY (continuous values must be binned!)
TIER2_SLOTS: tuple[SlotSpec, ...] = (
    SlotSpec(
        slot_id="t2_crack_width_bin",
        question_id="q_crack_width_bin",
        fact_key="crack.width_bin",
        tier=2,
        priority=10,
        tracks=("safety", "repair_fund"),
        label="裂缝宽度分箱",
        prompt="若存在裂缝，现场既有巡检/测绘记录中的裂缝最大宽度处于哪个区间？",
        why_asked="裂缝宽度离散分箱是历史安全性定级案例中区分轻微与严重损伤的高区分度特征（如无现有测量数据可选“无法现场测得”）。",
        clause_ref="DB11/T 637-2024 裂缝损伤分档",
        bins=("<0.3mm", "0.3~1.5mm", ">1.5mm"),
        options=(
            QuestionOption("<0.3mm", "小于 0.3 mm"),
            QuestionOption("0.3~1.5mm", "0.3 ~ 1.5 mm"),
            QuestionOption(">1.5mm", "大于 1.5 mm"),
            QuestionOption("无法现场测得", "无法现场测得"),
            QuestionOption("不适用", "不适用（无裂缝）"),
        ),
    ),
    SlotSpec(
        slot_id="t2_damage_extent_bin",
        question_id="q_damage_extent_bin",
        fact_key="damage.extent_bin",
        tier=2,
        priority=20,
        tracks=("safety", "repair_fund"),
        label="损坏分布范围",
        prompt="本次损坏在楼幢或构件上的分布范围属于哪一档？",
        why_asked="损坏分布范围有助于区分局部缺陷与普遍/系统性损伤。",
        clause_ref="DB11/T 637-2024 损伤范围分级",
        bins=("局部单点", "多处分散", "大面积/整片"),
        options=(
            QuestionOption("局部单点", "局部单点"),
            QuestionOption("多处分散", "多处分散"),
            QuestionOption("大面积/整片", "大面积/整片"),
            QuestionOption("不知道", "不知道"),
        ),
    ),
    SlotSpec(
        slot_id="t2_damage_trend",
        question_id="q_damage_trend",
        fact_key="damage.trend",
        tier=2,
        priority=30,
        tracks=("safety", "repair_fund"),
        label="损坏发展态势",
        prompt="既有观察中该损坏的发展趋势如何？",
        why_asked="发展中或周期性反复的损伤在历史案例中对定级与维修紧迫度影响较大。",
        clause_ref="GB 50292-2015 损伤发展状态",
        bins=("稳定无扩展", "持续扩展", "周期性反复"),
        options=(
            QuestionOption("稳定无扩展", "稳定无明显扩展"),
            QuestionOption("持续扩展", "持续发展/扩展"),
            QuestionOption("周期性反复", "周期性反复"),
            QuestionOption("不知道", "不知道"),
        ),
    ),
    SlotSpec(
        slot_id="t2_load_bearing_part",
        question_id="q_load_bearing_part",
        fact_key="damage.load_bearing_part",
        tier=2,
        priority=40,
        tracks=("safety",),
        label="受影响主要构件类型",
        prompt="若涉及结构构件，具体是哪类构件受影响？",
        why_asked="不同类型构件（柱/梁/承重墙/楼板/基础）在安全性鉴定中的失效模式权重不同。",
        clause_ref="GB 55021-2021 第4.2.1条",
        bins=("梁", "柱", "承重墙", "楼板", "基础", "非承重构件"),
        options=(
            QuestionOption("梁", "梁/悬挑梁"),
            QuestionOption("柱", "柱/构造柱"),
            QuestionOption("承重墙", "承重墙"),
            QuestionOption("楼板", "楼板"),
            QuestionOption("基础", "基础/地基"),
            QuestionOption("非承重构件", "非承重/围护构件"),
            QuestionOption("不知道", "不知道"),
        ),
    ),
    SlotSpec(
        slot_id="t2_structure_type",
        question_id="q_structure_type",
        fact_key="building.structure_type",
        tier=2,
        priority=50,
        tracks=("safety",),
        label="房屋结构类型",
        prompt="房屋主体结构类型属于哪一类？",
        why_asked="结构类型是检索历史同类型房屋及适用安全性鉴定条款的基础维度。",
        clause_ref="DB11/T 637-2024 结构体系分类",
        bins=("砖混结构", "钢筋混凝土结构", "钢结构", "砖木结构", "木结构"),
        options=(
            QuestionOption("砖混结构", "砖混结构"),
            QuestionOption("钢筋混凝土结构", "钢筋混凝土结构"),
            QuestionOption("钢结构", "钢结构"),
            QuestionOption("砖木结构", "砖木结构"),
            QuestionOption("木结构", "木结构"),
            QuestionOption("不知道", "不知道"),
        ),
    ),
    SlotSpec(
        slot_id="t2_leak_recurrence_count",
        question_id="q_leak_recurrence_count",
        fact_key="repair.recurrence_count_bin",
        tier=2,
        priority=60,
        tracks=("repair_fund",),
        label="既往修补频次",
        prompt="该共用部位此前大致经历过几次局部修补（仅作背景补充，不替代完工验收文件）？",
        why_asked="依据京建发〔2010〕272号第2.3条，经多次补漏仍难解决的渗漏等情形与应急维修路径相关。",
        clause_ref="京建发〔2010〕272号 第2.3条",
        bins=("首次发生", "1~2次修补", "多次反复难解决"),
        options=(
            QuestionOption("首次发生", "首次发生"),
            QuestionOption("1~2次修补", "1~2 次修补"),
            QuestionOption("多次反复难解决", "多次反复难解决"),
            QuestionOption("不知道", "不知道"),
        ),
    ),
)

ASSESSMENT_PURPOSE_SLOT = SlotSpec(
    slot_id="t0_assessment_purpose",
    question_id="q_assessment_purpose",
    fact_key="assessment.purpose_type",
    tier=1,
    priority=5,
    tracks=("repair_fund", "safety"),
    label="鉴定与项目类型",
    prompt="请问本次主要是哪种评估或鉴定需求？",
    why_asked="不同业务类型适用的标准与核查重点不同（如专项维修资金适用京建发〔2010〕272号，日常排查与房屋安全鉴定适用结构安全标准）；如暂不确定也可先跳过。",
    clause_ref="业务分类与轨道路由",
    options=(
        QuestionOption("专项维修资金使用", "专项维修资金使用（核查共用部位维修条件）"),
        QuestionOption("房屋安全鉴定", "房屋安全鉴定（评估结构安全等级）"),
        QuestionOption("日常巡检/一般修缮", "日常巡检 / 一般修缮排查"),
        QuestionOption("维修资金+安全鉴定", "两者都需要（维修资金 + 安全鉴定）"),
        QuestionOption("仅查历史档案", "先只看历史档案记录"),
    ),
    is_evidence_gathering=True,
)


def resolve_tracks_for_purpose(
    purpose_value: str | None,
    *,
    fallback: list[str] | None = None,
) -> tuple[list[str], str | None]:
    """Map user-selected purpose/appraisal type to target tracks and optional intent override."""
    val = str(purpose_value or "").strip()
    if val == "专项维修资金使用":
        return ["repair_fund"], None
    if val in {"房屋安全鉴定", "日常巡检/一般修缮"}:
        return ["safety"], None
    if val == "维修资金+安全鉴定":
        return ["repair_fund", "safety"], None
    if val == "仅查历史档案":
        return list(fallback or ["repair_fund"]), "history_playback"
    return list(fallback or ["repair_fund"]), None


SLOT_BY_KEY: dict[str, SlotSpec] = {
    slot.fact_key: slot for slot in (ASSESSMENT_PURPOSE_SLOT, *TIER1_SLOTS, *TIER2_SLOTS)
}

for _slot in (ASSESSMENT_PURPOSE_SLOT, *TIER1_SLOTS, *TIER2_SLOTS):
    if _slot.question_id not in QUESTION_BY_ID:
        QUESTION_BY_ID[_slot.question_id] = {
            "question_id": _slot.question_id,
            "fact_key": _slot.fact_key,
            "label": _slot.label,
            "prompt": _slot.prompt,
            "why_asked": _slot.why_asked,
            "clause_ref": _slot.clause_ref,
            "options": [opt.to_dict() for opt in _slot.options],
        }


def normalize_fact_answer(question_id: str, raw_val: Any) -> tuple[str, str]:
    """Normalize a slot answer; reject values outside its controlled vocabulary."""
    question = QUESTION_BY_ID.get(question_id)
    if question is None:
        raise ValueError(f"未知问题：{question_id}")
    value, status = normalize_answer_value(
        raw_val, question_id=question_id, preserve_unknown_label=True,
    )
    if status == "unknown":
        return value, status
    if question_id == "q_assessment_purpose":
        purpose_aliases = {
            "专项维修资金": "专项维修资金使用",
            "维修资金": "专项维修资金使用",
            "专项维修": "专项维修资金使用",
            "安全鉴定": "房屋安全鉴定",
            "房屋安全性鉴定": "房屋安全鉴定",
            "结构安全": "房屋安全鉴定",
            "日常": "日常巡检/一般修缮",
            "日常巡检": "日常巡检/一般修缮",
            "日常修缮": "日常巡检/一般修缮",
            "一般修缮": "日常巡检/一般修缮",
            "两者都需要": "维修资金+安全鉴定",
            "两项都需要": "维修资金+安全鉴定",
            "历史档案": "仅查历史档案",
            "查历史": "仅查历史档案",
        }
        value = purpose_aliases.get(value, value)
    if question_id == "q_completion_or_review_record":
        if value in {"是", "有（用户自述，系统未核验原件）", "已完工"}:
            return "有（用户自述，系统未核验原件）", "confirmed"
        if value in {"否", "没有", "没有记录", "无记录", "去年只是报修", "只是报修", "仅报修"}:
            return "无", "confirmed"
    allowed = {option["value"] for option in question["options"]}
    if value not in allowed:
        raise ValueError(f"问题 {question_id} 不接受该选项：{value}")
    return value, status

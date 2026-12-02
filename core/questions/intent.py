"""Pure intent resolution and building-switch clarification detection."""

from __future__ import annotations

import re

from core.ontology.emergency import detect_active_emergency

from .models import BuildingSwitchDetection, QuestionOption

ALLOWED_INTENT_OPTIONS: list[dict[str, str]] = [
    {"intent": "history_playback", "label": "查询历史检测与审核记录（历史回放）"},
    {"intent": "new_case", "label": "上报新损坏情况（维修资金核查）"},
    {"intent": "recurrence_check", "label": "询问是否修后复发 / 缺证判断"},
    {"intent": "emergency_report", "label": "上报正在掉块/明显倾斜等紧急情况"},
]

_OLD_STANDARD_RE = re.compile(
    r"(?:db11\s*/\s*(?:t\s*)?637[-－]?2015|db11\s*/\s*(?:t\s*)?637[-－]?2009|"
    r"gb\s*50292[-－]?1999|jgj\s*125[-－]?99|"
    r"旧版|废止|老标准|历史标准|历史版本|按当年标准|按旧标准)",
    re.IGNORECASE,
)

# Detect references to another building (e.g. "隔壁B楼", "旁边2号楼", "另一栋")
_OTHER_BUILDING_CONTEXT_RE = re.compile(
    r"(?:隔壁|相邻|旁边|对面|另一[栋幢座]|换一[栋幢座]|别的楼|邻楼|邻栋)"
    r"\s*(?:的)?\s*([A-Za-z0-9一二三四五六七八九十]+\s*[#号]?\s*[栋幢座楼])?",
)
_EXPLICIT_NAMED_BUILDING_RE = re.compile(
    r"(?:([A-Za-z]|[0-9]{1,3})\s*[#号]?\s*[楼栋幢座])"
)
_COMPARE_CONFIRM_RE = re.compile(r"对比参考|比较参考|作对比|只读参考|仅作参考|参照对比|横向对比")
_NEW_CASE_CONFIRM_RE = re.compile(r"新建(?:.*评估|.*事项|.*档案)?|另起(?:事项|评估)|单独建档|切换(?:到|评估)")
_QUOTED_CHOICE_RE = re.compile(r'[‘“「『"\'][^’”」』"\']*[’”」』"\']')
_DENIED_CHOICE_RE = re.compile(r"不要|不是|不想|不必|不用|不能|并非|别|拒绝|取消|不作为|不作|不新建")


def _confirmed_building_modes(raw: str) -> tuple[bool, bool]:
    """Only affirmative commands resolve a choice; quotations/descriptions do not."""
    unquoted = _QUOTED_CHOICE_RE.sub("", raw)
    compare = new_case = False
    for clause in re.split(r"[，,。；;！？!?\n]", unquoted):
        clause = re.sub(r"\s+", "", clause).strip()
        if not clause or _DENIED_CHOICE_RE.search(clause):
            continue
        if re.fullmatch(
            r"(?:请|确认|我选择|选择)?(?:把|将)?(?:隔壁|旁边|邻楼)?"
            r"(?:[A-Za-z0-9一二三四五六七八九十]+[#号]?[栋幢座楼])?"
            r"(?:仅|只)?(?:作为|作|用作)?(?:对比参考|比较参考|只读参考|仅作参考|参照对比|横向对比)",
            clause,
        ):
            compare = True
        if re.fullmatch(
            r"(?:请|确认|我选择|选择)?(?:为|给)?(?:隔壁|旁边|邻楼)?"
            r"(?:[A-Za-z0-9一二三四五六七八九十]+[#号]?[栋幢座楼])?"
            r"(?:新建(?:该楼|独立)?(?:评估事项|评估档案|事项)|另起(?:事项|评估)|单独建档)",
            clause,
        ):
            new_case = True
    return compare, new_case


def is_old_standard_request(text: str, intent: str) -> bool:
    """Detect user request to evaluate against an abolished/old standard version."""
    if intent == "history_playback":
        return False
    return bool(_OLD_STANDARD_RE.search(text or ""))


def resolve_intent(text: str, requested_intent: str) -> str:
    """Resolve controlled S3/S6 intent deterministically."""
    if requested_intent in {
        "history_playback",
        "new_case",
        "recurrence_check",
        "emergency_report",
    }:
        return requested_intent

    t = (text or "").strip()
    if detect_active_emergency(t):
        return "emergency_report"

    recurrence_kws = (
        "复发",
        "又脱落",
        "新脱落",
        "修后",
        "完工",
        "验收",
        "复查",
        "维修条件",
        "保修",
        "共用部位",
        "同一部位",
        "本次",
        "现在",
        "申报",
        "申请",
        "外墙脱落",
        "起鼓",
        "渗漏",
        "开裂",
    )
    history_kws = ("历史", "当年", "2023", "怎么写", "回放", "档案", "原格", "以前", "台账")

    has_rec = any(k in t for k in recurrence_kws)
    has_hist = any(k in t for k in history_kws)

    if has_hist and not any(k in t for k in ("复发", "又脱落", "新脱落", "修后", "本次", "现在又")):
        return "history_playback"
    if has_rec:
        if "复发" in t or "修后" in t or "又脱落" in t:
            return "recurrence_check"
        return "new_case"

    return "out_of_scope"


def _normalize_building_tag(raw: str | None) -> str:
    if not raw:
        return ""
    return re.sub(r"[\s#号栋幢座楼]+", "", raw).upper()


def _extract_explicit_building_tags(raw: str | None) -> set[str]:
    """Extract normalized explicit building identifiers like 'A' or '2' from a label."""
    if not raw:
        return set()
    tags: set[str] = set()
    for match in _EXPLICIT_NAMED_BUILDING_RE.finditer(raw):
        norm = _normalize_building_tag(match.group(0))
        if norm:
            tags.add(norm)
    return tags


def detect_building_switch_intent(
    text: str | None,
    *,
    current_building_label: str | None = None,
) -> BuildingSwitchDetection:
    """Detect whether user text mentions another building and requires clarification.

    Distinguishes between:
    - Explicit resolution: ``compare_reference`` vs ``new_case``
    - Unconfirmed mention of another building (e.g. ``隔壁 B 楼也有裂缝``) ->
      returns ``needs_clarification=True, suggested_mode='ambiguous'`` so caller
      MUST ask before writing any ``case_fact``.
    """
    raw = (text or "").strip()
    if not raw:
        return BuildingSwitchDetection(detected=False, needs_clarification=False)

    cur_tags = _extract_explicit_building_tags(current_building_label)

    # Check explicit clarification choice first
    has_compare, has_new = _confirmed_building_modes(raw)

    mentioned: str | None = None
    m_other = _OTHER_BUILDING_CONTEXT_RE.search(raw)
    if m_other:
        cand = re.sub(r"\s+", "", m_other.group(1) or "")
        if cand and _normalize_building_tag(cand) not in cur_tags:
            mentioned = cand
        else:
            # Check explicit named building anywhere after the neighbor marker
            tail_matches = _EXPLICIT_NAMED_BUILDING_RE.findall(raw[m_other.start() :])
            for tm in tail_matches:
                if _normalize_building_tag(tm) not in cur_tags:
                    mentioned = f"{tm}楼" if not tm.endswith(("楼", "栋", "幢", "座")) else tm
                    break
            if not mentioned:
                mentioned = m_other.group(0).strip()

    if not mentioned:
        # Look for multiple distinct building labels or a named building different from current
        named: list[str] = []
        seen_norms: set[str] = set()
        for match in _EXPLICIT_NAMED_BUILDING_RE.finditer(raw):
            token = re.sub(r"\s+", "", match.group(0))
            norm = _normalize_building_tag(token)
            if norm and norm not in cur_tags and norm not in seen_norms:
                seen_norms.add(norm)
                named.append(token)
        if named and (cur_tags or len(named) >= 2 or "也有" in raw or "换" in raw or has_new or has_compare):
            mentioned = named[-1]

    if not mentioned and not (_COMPARE_CONFIRM_RE.search(raw) or _NEW_CASE_CONFIRM_RE.search(raw)):
        return BuildingSwitchDetection(detected=False, needs_clarification=False)

    if has_compare and not has_new:
        return BuildingSwitchDetection(
            detected=True,
            needs_clarification=False,
            mentioned_building=mentioned,
            suggested_mode="compare_reference",
        )
    if has_new and not has_compare:
        return BuildingSwitchDetection(
            detected=True,
            needs_clarification=False,
            mentioned_building=mentioned,
            suggested_mode="new_case",
        )

    target_desc = mentioned or "其他楼栋"
    return BuildingSwitchDetection(
        detected=True,
        needs_clarification=True,
        mentioned_building=mentioned,
        suggested_mode="ambiguous",
        clarification_prompt=(
            f"检测到您提及了其他楼栋（{target_desc}）。请问您希望将其作为当前楼幢的"
            "【对比参考】（只读邻楼参考，不写入当前事实），还是为该楼栋【新建评估事项】？"
            "在您确认前，系统不会将该楼情况写入任一楼幢的事实表。"
        ),
        options=(
            QuestionOption("compare_reference", "作为对比参考（只读邻楼参考，不修改当前楼事实）"),
            QuestionOption("new_case", "新建该楼评估事项（另起新事项）"),
        ),
    )

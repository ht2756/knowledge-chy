"""Emergency physical-danger vocabulary and temporal/quote-aware detection."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

EMERGENCY_WARNING_TEXT = (
    "【紧急避险提示】现场存在高空坠落或结构失稳即时风险！请立即组织人员撤离危险区域、"
    "设置地面警戒隔离并联系物业管理单位及应急处置/专业部门到场处置。"
    "严禁人员靠近危险区域拍照、测量裂缝宽度或自行攀爬检查。"
)

DISCLAIMER_TEXT = "辅助分析，未经专业鉴定，需现场复核"

EMERGENCY_KEYWORDS: tuple[str, ...] = (
    "正在掉块",
    "往下掉",
    "明显倾斜",
    "倾斜加剧",
    "楼体倾斜",
    "承重构件断裂",
    "梁柱断裂",
    "承重墙断裂",
    "地基下沉",
    "地基明显下沉",
    "地基突然下沉",
    "剧烈沉降",
    "结构异响",
    "异响",
    "咔嚓响",
)

_QUOTED_SEG_RE = re.compile(r"[‘“\"'「『][^’”\"'」』]*[’”\"'」』]")
_QUOTE_CHARS_RE = re.compile(r"[‘’“”\"'「」『』]")
_HIST_CONTEXT_RE = re.compile(
    r"记录(?:写着|显示|记载|表明|称|中|里)|"
    r"旧报告|旧档案|旧记录|原报告|原记录|历史记录|历史档案|历史报告|档案记载|"
    r"去年|前年|昨天|昨日|当年|以前|此前|之前|当时|曾有|曾出现|曾记录|曾经|原格|回放|中记载|旧版"
)
_CURRENT_TIME_RE = re.compile(r"现在|目前|此刻|今日|今天|刚刚|当前|仍在|还在|现场正在")
_DATE_RE = re.compile(
    r"(?P<year>(?:19|20)\d{2})(?:年|[-/])"
    r"(?:(?P<month>\d{1,2})(?:月|[-/])(?P<day>\d{1,2})日?)?"
)


def _has_past_date(text: str, today: date) -> bool:
    for match in _DATE_RE.finditer(text):
        year = int(match["year"])
        if match["month"] is None:
            if year < today.year:
                return True
            continue
        try:
            observed = date(year, int(match["month"]), int(match["day"]))
        except ValueError:
            continue
        if observed < today:
            return True
    return False
_CLEAR_DANGER_RE = re.compile(
    r"已无此现象|已消除|已恢复正常|确认无此情况|无此现象|系误报|已修复完毕|已经恢复正常"
)

_NEGATED_DANGER_RE = re.compile(
    r"(?:没有|并未|并没有|未见|未发现|未发生|未出现|未听见|未听到|未|并非|无|不是|不存在|不涉及|不再|停止|已修好|已经修好|否)"
    r"(?:出现|发现|发生|存在|见|听见|听到|在|正在|持续|不断|再|明显|剧烈|突然|发出|楼体|房屋|外墙|墙皮|饰面砖|承重构件|承重墙|梁柱|地基|结构|任何|\s)*"
    r"(?:掉块|往下掉|落块|坠落|掉砖|掉皮|脱落|倾斜加剧|倾斜|断裂|下沉|沉降|异响|坍塌)"
)

_ACTIVE_DANGER_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:正在|持续|不断|一直|仍在|还在)\s*(?:掉块|往下掉|落块|坠落|掉砖|掉皮|脱落)"),
    re.compile(r"往下掉"),
    re.compile(r"(?:刚刚|此刻|目前|现在)[^，。；！？,\.\n]{0,6}(?:掉块|往下掉|落块|坠落|掉砖|掉皮)"),
    re.compile(r"(?:^|[，。；,\s])掉块"),
    re.compile(r"明显倾斜|倾斜加剧|楼体倾斜"),
    re.compile(r"承重构件断裂|梁柱断裂|承重墙断裂"),
    re.compile(r"地基(?:明显|突然)?下沉|剧烈沉降"),
    re.compile(r"(?:结构|房屋|楼体|墙体|梁柱)?(?:发出|出现|有)?(?:明显|持续|剧烈)?异响|咔嚓响"),
)

# Non-structural facility recoveries (e.g. elevator/pump) must never clear building hazards.
_NON_BUILDING_FACILITY_RE = re.compile(r"电梯|水泵|门禁|照明|路灯|监控|供暖|空调|风机")


@dataclass(frozen=True)
class EmergencyAssessment:
    """Structured outcome of active emergency detection."""

    active: bool
    matched_clauses: tuple[str, ...] = ()
    ignored_historical_or_cleared: tuple[str, ...] = ()
    warning_text: str | None = None


def _strip_clause_subject(text: str) -> str:
    subject = re.sub(r"^(?:经核实|经确认|更正|刚才|目前|现在|确认|上述|所报|：|:)+", "", text)
    subject = re.sub(r"(?:的情况|的现象|情况|现象|险情)$", "", subject)
    return re.sub(r"正在|目前|现在|仍在|还在", "", subject).strip()


def assess_emergency_danger(text: str | None, *, as_of: date | None = None) -> EmergencyAssessment:
    """Evaluate whether ``text`` indicates a current active physical emergency.

    Distinguishes current active danger from:
    - Historical citations / archive quotations (e.g. ``旧报告写着：“外墙正在掉块”`` or AD9 ``有脱落危险``)
    - Negated statements (e.g. ``目前未见外墙掉块``)
    - Explicit retractions of the SAME hazard (e.g. ``更正：外墙掉块系误报``)
    - Unrelated facility recoveries (e.g. ``外墙正在掉块，电梯已恢复正常`` -> STILL active!)
    """
    raw = (text or "").strip()
    if not raw:
        return EmergencyAssessment(active=False)

    ignored: list[str] = []
    today = as_of or date.today()

    def _attributed_quote(match: re.Match[str]) -> str:
        prefix = re.split(r"[，,。；;！？!?\n]|但是|但|然而|不过", raw[: match.start()])[-1]
        if _HIST_CONTEXT_RE.search(prefix) or _has_past_date(prefix, today):
            ignored.append(match.group())
            return ""
        return match.group()

    cleaned = _QUOTED_SEG_RE.sub(_attributed_quote, raw)
    active: dict[str, str] = {}

    parts = re.split(r"[，,。；;！？!\?\n]+|(?:但是|但|然而|不过)", cleaned)
    for part in parts:
        clause = part.strip()
        if not clause:
            continue

        # Strip historical AD9 phrasing ("有脱落危险")
        if "有脱落危险" in clause:
            ignored.append("有脱落危险")
            clause = clause.replace("有脱落危险", "").strip()
            if not clause:
                continue

        # Explicit historical attribution wins over quoted present-tense wording.
        # A date on its own is metadata; today's date must not hide active danger.
        if _HIST_CONTEXT_RE.search(clause) or (
            _has_past_date(clause, today) and not _CURRENT_TIME_RE.search(clause)
        ):
            ignored.append(part.strip())
            continue
        clause = _QUOTE_CHARS_RE.sub("", clause).strip()

        clause = _NEGATED_DANGER_RE.sub("", clause)
        clear = _CLEAR_DANGER_RE.search(clause)
        if clear and not re.search(r"并非|不是|未|没有", clause[: clear.start()]):
            subject = _strip_clause_subject(clause[: clear.start()])
            # An unrelated facility recovery (e.g. 电梯已恢复正常) must NOT clear building danger
            if not _NON_BUILDING_FACILITY_RE.search(subject):
                if subject in active:
                    ignored.append(part.strip())
                active.pop(subject, None)
                # Also drop matching active keys if the retracted subject is a clean suffix/prefix
                for existing_key in list(active.keys()):
                    if subject and (subject in existing_key or existing_key in subject):
                        active.pop(existing_key, None)
            else:
                ignored.append(part.strip())
            clause = clause[clear.end() :]

        if any(p.search(clause) for p in _ACTIVE_DANGER_PATTERNS):
            norm_key = re.sub(r"正在|目前|现在|仍在|还在", "", clause).strip()
            active[norm_key] = part.strip()

    is_active = bool(active)
    return EmergencyAssessment(
        active=is_active,
        matched_clauses=tuple(active.values()),
        ignored_historical_or_cleared=tuple(ignored),
        warning_text=EMERGENCY_WARNING_TEXT if is_active else None,
    )


def detect_active_emergency(text: str | None) -> bool:
    """Return True when ``text`` describes a current active physical danger."""
    return assess_emergency_danger(text).active

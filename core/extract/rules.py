"""Cell-relative Unicode offsets; each span identifies one defect mention."""

import re
from dataclasses import dataclass
from decimal import Decimal

VERSION = 's4-rules-3'
PARTS = ('承重墙', '外墙', '内墙', '墙体', '墙面', '抹灰层', '饰面砖', '女儿墙', '楼板',
         '屋面', '屋顶', '阳台', '楼梯', '基础', '地基', '梁', '柱', '窗台', '散水', '地下室', '变形缝')
DEFECTS = {'裂缝': '裂缝', '开裂': '裂缝', '裂纹': '裂缝', '渗漏': '渗漏', '渗水': '渗漏',
           '漏水': '渗漏', '剥落': '剥落', '脱落': '脱落', '掉块': '脱落', '起皮': '剥落',
           '空鼓': '空鼓', '起鼓': '空鼓', '鼓胀': '空鼓', '风化': '风化', '起砂': '风化',
           '酥碱': '酥碱', '碳化': '碳化', '锈蚀': '锈蚀', '露筋': '露筋',
           '倾斜': '倾斜', '变形': '变形', '沉降': '沉降', '破损': '破损', '松动': '松动'}
SEVERITIES = ('轻微', '严重', '明显', '局部', '多处', '普遍')
PART = re.compile('|'.join(PARTS))
DEFECT = re.compile('|'.join(DEFECTS))
NEG = re.compile('未发现|未见|不存在|没有|未出现|未发生|未$|无|否认')
UNKNOWN = re.compile('不能排除|不排除|尚不明确|不明确|未确定|未确认|无法确认|无法判断|不详|疑似|可能|待核|待查|不确定|是否')
TIME = re.compile('历史|以往|曾经|曾|过去|原有|目前|当前|现有|现在|本次|正在')
HISTORICAL = {'历史', '以往', '曾经', '曾', '过去', '原有'}
TEMPLATES = {'详见报告', '详见检测报告', '详见附件', '详见鉴定报告', '同上', '略'}
MEASURE = re.compile(r'(宽度?|长度?)\s*(?:约为|约|为|[:：])?\s*(\d+(?:\.\d+)?)\s*(毫米|厘米|米|mm|cm|m)(?![A-Za-z²³23])')
FACTORS = {u: Decimal(f) for u, f in [('毫米', '1'), ('mm', '1'), ('厘米', '10'), ('cm', '10'), ('米', '1000'), ('m', '1000')]}


@dataclass(frozen=True)
class Finding:
    start: int
    end: int
    part: str | None
    defect: str
    severity: str | None
    polarity: str
    temporal: str
    width_mm: str | None = None
    length_m: str | None = None


def clauses(text):
    boundary = r'[。；;！？!?\n]+|[，,](?!\s*(?:宽|长))|(?<!\d)\.|\.(?!\d)|但是|但|然而'
    start = 0
    for m in re.finditer(boundary, text):
        if text[start:m.start()].strip():
            yield start, text[start:m.start()]
        start = m.end()
    if text[start:].strip():
        yield start, text[start:]


def template(text):
    return re.sub(r'[\s。；，,.：:;]', '', text) in TEMPLATES


def findings(text, offset=0):
    mentions = list(DEFECT.finditer(text))
    part = severity = None
    polarity, temporal = 'positive', 'unspecified'
    result = []
    for i, m in enumerate(mentions):
        prefix = text[mentions[i-1].end() if i else 0:m.start()]
        after = text[m.end():mentions[i+1].start() if i+1 < len(mentions) else len(text)]
        parts = PART.findall(prefix)
        if parts:
            part = parts[-1]
        times = TIME.findall(prefix)
        if times:
            temporal = 'historical' if times[-1] in HISTORICAL else 'current'
        # A new named component starts a separate observation unless coordinated
        # under the same predicate (e.g. 未见外墙开裂及楼板渗水).
        if parts and i and not re.match(r'\s*(?:及|和|与|、)', prefix):
            polarity = 'positive'
        if UNKNOWN.search(prefix) or re.match(r'\s*(?:情况)?(?:不详|待核|未确认|不明确)', after):
            polarity = 'unknown'
        elif NEG.search(prefix) or re.match(r'\s*(?:不存在|已消失)', after):
            polarity = 'negative'
        elif times or re.search('存在|发现|可见|出现|有', prefix):
            polarity = 'positive'
        if i == 0 or parts or not re.fullmatch('[、及和与]+', prefix):
            severity = next((s for s in SEVERITIES if s in prefix), None)
        values = {}
        # Only bind a dimension to this mention when it immediately follows it.
        cursor = 0
        for q in MEASURE.finditer(after):
            if after[cursor:q.start()].strip(' （(、及和与，,'):
                break
            label, value, unit = q.groups()
            mm = Decimal(value) * FACTORS[unit]
            key = 'width_mm' if label.startswith('宽') else 'length_m'
            values[key] = format((mm if key == 'width_mm' else mm / 1000).normalize(), 'f')
            cursor = q.end()
        result.append(Finding(offset+m.start(), offset+m.end(), part, DEFECTS[m.group()], severity,
                              polarity, temporal, **values))
    return result

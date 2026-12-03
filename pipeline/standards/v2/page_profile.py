#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""阶段 B：逐页诊断与版面感知提取。

设计要点：
- 逐页分流，绝不整本盲目重跑 OCR；
- raw_text 与 clean_text 双轨保留，clean_text 只做 NFKC、私用区小数点修复、
  跨行断词拼接、页眉页脚/标准号水印剔除，不做语义改写；
- 双页合扫按宽高比 + 中缝检测拆分，保留 left/right；
- OCR 渲染临时文件必须落在仓库内（本沙箱 tesseract 读不了 /tmp）。
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable

import fitz

from pipeline.standards.v2 import schema

PROJECT = Path(__file__).resolve().parents[3]
TESSDATA = PROJECT / "data" / "tessdata"
OCR_TMP_ROOT = PROJECT / "data" / "standards_work" / "_ocr_tmp"
DEFAULT_DPI = 300

STANDARD_CODE_LINE = re.compile(
    r"^\s*(?:GB|JGJ|JG|DB\d{2}|CECS|CJJ|CJ|JGJ/T|DB\d{2}/T)"
    r"\s*/?\s*T?\s*\d{1,6}(?:\.\d+)?\s*[—–\-]\s*\d{2,4}\s*$", re.I)
PAGE_NO_LINE = re.compile(
    r"^\s*(?:[-—–]\s*\d{1,4}\s*[-—–]|\d{1,4}|第\s*\d{1,4}\s*页(?:\s*共\s*\d{1,4}\s*页)?)\s*$")
# 反复出现但承载结构的纯编号行（条号/章号/公式编号），不能当页眉页脚删掉
STRUCTURAL_NUMBER = re.compile(r"^[\d\s.．oOlIsS$]+$")
TOC_LEADER = re.compile(r"(?:[·.…•⋯]\s*){3,}|[-—–_]{4,}")
TOC_TITLE = re.compile(r"目\s*[次录]")
ENGLISH_CONTENTS = re.compile(r"c\s*o\s*n\s*t\s*e\s*n\s*t\s*s", re.I)
# “条文说明”也可能带中文序号前缀，如 GB 55021 的“四、条文说明”
EXPLANATION_TITLE = re.compile(
    r"^\s*(?:[一二三四五六七八九十]+[、.．]\s*)?"
    r"(?:附\s*[:：]?\s*)?条\s*文\s*说\s*明\s*$")
# 正文结束后的“起草说明”封面（其后又有一段与条文无关的编制说明/术语）
DRAFTING_TITLE = re.compile(r"^\s*起\s*草\s*说\s*明\s*$")
APPENDIX_TITLE = re.compile(r"^\s*附\s*录\s*[A-Z]\b")
PREFACE_TITLE = re.compile(r"^\s*前\s*言\s*$")

# 仅由标题编号组成的行（章号/节号/条号/附录号），用于把同一基线上
# 被 PDF 文本层拆开的“编号 + 标题”重新拼成一行。
HEADING_ID_ONLY = re.compile(
    r"^\s*(?:"
    r"\d{1,2}(?:\s*[.．]\s*[0-9oOlIsS]{1,3}){0,3}"
    r"|附\s*录\s*[A-Z]"
    r"|[A-Z]\s*[.．]\s*\d{1,2}(?:\s*[.．]\s*\d{1,2}){0,2}"
    r")\s*$")

# 网页转发页脚 / 官网来源行（政策件常见）
WEB_FOOTER_PATTERNS = (
    re.compile(r"^\s*来\s*源\s*[:：]"),
    re.compile(r"^\s*(?:发布|印发)(?:时间|日期)\s*[:：]"),
    re.compile(r"^\s*浏\s*览\s*(?:量|次数)\s*[:：]"),
    re.compile(r"^\s*(?:打印|关闭|分享|收藏|字号|扫一扫)\b"),
    re.compile(r"^\s*(?:上一篇|下一篇|相关阅读|返回顶部|网站地图)\b"),
    re.compile(r"^\s*https?://", re.I),
    re.compile(r"^\s*www\.", re.I),
    re.compile(r"^\s*主办单位\s*[:：]"),
    re.compile(r"^\s*承办单位\s*[:：]"),
    re.compile(r"^\s*(?:京)?ICP\s*备", re.I),
    re.compile(r"^\s*(?:地\s*址|邮\s*编|联系电话)\s*[:：]"),
    re.compile(r"^\s*(?:发文字号|发文机构|成文日期|实施日期|主题分类|"
               r"体裁分类|废止日期|有效性)\s*[:：]"),
    re.compile(r"^\s*北京市.{0,20}(?:委员会|政府).{0,10}(?:网站|门户|首页)"),
)

# 疑似污染条号：1. o. 2 / 1.o.2 等（只登记，不改写）
POLLUTED_CLAUSE = re.compile(
    r"(?<![\d.])"
    r"(\d{1,2}(?:\s*[.．]\s*[oOlI]{1,2}){1,3}\s*[.．]\s*\d{1,2})"
    r"(?![\d.])")
SPACED_CLAUSE = re.compile(
    r"^\s*(\d{1,2})\s*[.．]\s*(\d{1,2})\s*[.．]\s*(\d{1,2})(?=\s|$)")
PUA_RE = re.compile(r"[-\U000f0000-\U000ffffd\U00100000-\U0010fffd]")
NON_WS = re.compile(r"\s+")


@dataclass
class TextLine:
    text: str
    raw: str = ""
    bbox: tuple[float, float, float, float] | None = None
    bold: bool = False
    page: int = 0


@dataclass
class PageRegion:
    """一个物理页或双页合扫的一半。"""

    physical_page: int
    page_index: int
    side: str = "none"
    clip: tuple[float, float, float, float] | None = None
    lines: list[TextLine] = field(default_factory=list)
    raw_text: str = ""
    image_area_ratio: float = 0.0
    aspect_ratio: float = 0.0
    book_page: int | None = None
    needs_ocr: bool = False
    ocr_reason: str = ""
    ocr_text: str = ""
    extraction: str = schema.EXTRACTION_TEXT_LAYER
    readable: str = schema.READABLE
    normalization_notes: list[str] = field(default_factory=list)
    clean_lines: list[TextLine] = field(default_factory=list)
    clean_text: str = ""
    char_count: int = 0
    unique_chars: int = 0
    role: str = schema.ROLE_BODY
    double_spread: bool = False

    def public(self) -> dict[str, Any]:
        return {
            "physical_page": self.physical_page,
            "role": self.role,
            "extraction": self.extraction,
            "readable": self.readable,
            "char_count": self.char_count,
            "unique_chars": self.unique_chars,
            "image_area_ratio": round(self.image_area_ratio, 4),
            "aspect_ratio": round(self.aspect_ratio, 4),
            "double_spread": self.double_spread,
            "book_page_side": self.side,
            "book_page": self.book_page,
            "bbox": list(self.clip) if self.clip else None,
            "raw_text": self.raw_text,
            "clean_text": self.clean_text,
            "normalization_notes": list(self.normalization_notes),
        }


def nonws(text: str) -> str:
    return NON_WS.sub("", text or "")


def pua_count(text: str) -> int:
    return len(PUA_RE.findall(text or ""))


def repair_pua_dots(text: str) -> tuple[str, int]:
    """私用区字符仅当紧邻数字时还原为小数点，其余替换为空格。"""
    fixed = [0]

    def repl(match: re.Match) -> str:
        i = match.start()
        prev = text[i - 1] if i > 0 else ""
        nxt = text[i + 1] if i + 1 < len(text) else ""
        if prev.isdigit() or nxt.isdigit():
            fixed[0] += 1
            return "."
        return " "

    return PUA_RE.sub(repl, text), fixed[0]


def normalize_line(text: str) -> tuple[str, list[str]]:
    notes: list[str] = []
    original = text
    text = unicodedata.normalize("NFKC", text)
    if text != original:
        notes.append("nfkc_normalized")
    text, fixed = repair_pua_dots(text)
    if fixed:
        notes.append(f"pua_dot_repaired:{fixed}")
    if PUA_RE.search(text):
        notes.append(f"pua_remaining:{pua_count(text)}")
    return text, notes


def _span_bold(span: dict) -> bool:
    flags = int(span.get("flags") or 0) | int(span.get("char_flags") or 0)
    return bool(flags & 16)


def page_lines(page: fitz.Page, clip: fitz.Rect | None = None) -> list[TextLine]:
    data = page.get_text("dict", clip=clip)
    out: list[TextLine] = []
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = line.get("spans", [])
            text = "".join(span.get("text", "") for span in spans)
            if not text.strip():
                continue
            bbox = tuple(round(float(v), 1) for v in line.get("bbox", (0, 0, 0, 0)))
            out.append(TextLine(text=text, raw=text, bbox=bbox,
                                bold=any(_span_bold(s) for s in spans)))
    return out


def image_area_ratio(page: fitz.Page, clip: fitz.Rect | None = None) -> float:
    area = abs(clip) if clip is not None else abs(page.rect)
    if area <= 0:
        return 0.0
    covered = 0.0
    for image in page.get_images(full=True):
        xref = image[0]
        for rect in page.get_image_rects(xref):
            hit = fitz.Rect(rect)
            if clip is not None:
                hit &= clip
            if not hit.is_empty:
                covered += abs(hit)
    return min(1.0, covered / area)


def _book_page(lines: list[TextLine]) -> int | None:
    """从页首/页尾的纯数字行取书页页码。"""
    candidates = lines[:2] + lines[-2:]
    for line in candidates:
        text = line.text.strip()
        m = re.fullmatch(r"[-—–]?\s*(\d{1,4})\s*[-—–]?", text)
        if m:
            value = int(m.group(1))
            if 0 < value <= 9999:
                return value
    return None


def _quality(raw_text: str, ratio: float) -> tuple[bool, str, str]:
    """返回 (needs_ocr, reason, 初始可读性)。"""
    body = nonws(raw_text)
    unique = len(set(body))
    pua = pua_count(raw_text)
    pua_ratio = pua / max(1, len(body))
    if len(body) < 5 and ratio < 0.05:
        return False, "blank", schema.READABLE
    if pua >= 8 and pua_ratio >= 0.03:
        return True, "private_use_garbage", schema.UNREADABLE
    if len(body) < 15 and ratio >= 0.3:
        return True, "watermark_only", schema.UNREADABLE
    if len(body) < 120 and ratio >= 0.6 and unique < 50:
        return True, "mixed_scan", schema.UNREADABLE
    if len(body) < 40 and ratio >= 0.15:
        return True, "low_text", schema.UNREADABLE
    if len(body) < 12 and ratio >= 0.02:
        return True, "low_text", schema.UNREADABLE
    return False, "", schema.READABLE


def _render_png(page: fitz.Page, clip: fitz.Rect | None, dpi: int, dest: Path) -> None:
    matrix = fitz.Matrix(dpi / 72.0, dpi / 72.0)
    pix = page.get_pixmap(matrix=matrix, clip=clip, alpha=False)
    pix.save(str(dest))


def run_tesseract(png: Path, *, psm: int = 6,
                  tessdata: Path = TESSDATA) -> str:
    """仓库内 PNG → chi_sim OCR 文本。"""
    cmd = ["tesseract", str(png), "stdout", "--tessdata-dir", str(tessdata),
           "-l", "chi_sim", "--psm", str(psm)]
    result = subprocess.run(cmd, capture_output=True, text=True, errors="ignore")
    if result.returncode != 0:
        return ""
    return result.stdout or ""


@lru_cache(maxsize=1)
def ocr_engine_version() -> str:
    try:
        result = subprocess.run(["tesseract", "--version"], capture_output=True,
                                text=True, errors="ignore")
        first = (result.stdout or "").splitlines()
        return first[0].strip() if first else "unknown"
    except (OSError, IndexError):
        return "unavailable"


def _ocr_region(page: fitz.Page, clip: fitz.Rect | None, dpi: int,
                ocr_fn: Callable[..., str] | None) -> str:
    if ocr_fn is not None:
        return ocr_fn(page, clip, dpi)
    OCR_TMP_ROOT.mkdir(parents=True, exist_ok=True)
    tmpdir = Path(tempfile.mkdtemp(prefix="v2_ocr_", dir=str(OCR_TMP_ROOT)))
    try:
        png = tmpdir / "page.png"
        _render_png(page, clip, dpi, png)
        return run_tesseract(png)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _looks_cover(text: str, index: int) -> bool:
    body = nonws(text)
    if index >= 2 or not body or len(body) > 1200:
        return False
    # 目录、正文条款、章标题都不会是封面
    if TOC_TITLE.search(text) or TOC_LEADER.search(text):
        return False
    # 政策件/导则首页常带发文字号与“一、总则”“1.1【目的】”，不是封面
    if re.search(r"发文字号|发文机构|成文日期", text):
        return False
    if re.search(r"(?m)^\s*(?:[一二三四五六七八九十]+[、.．]|"
                 r"第[一二三四五六七八九十百零〇]+[章节条]|"
                 r"\d{1,2}[.．]\d{1,2}\s*【)", text):
        return False
    if re.search(r"(?m)^\s*\d{1,2}(?:\s*[.．]\s*\d{1,2}){2}\s+\S", text):
        return False
    if re.search(r"(?m)^\s*\d{1,2}\s+\S{2,}", text):
        return False
    if STANDARD_CODE_LINE.search(text) or re.search(
            r"(?:GB|JGJ|DB\d{2}|CECS|CJJ)\s*/?\s*T?\s*\d+", text, re.I):
        return True
    # 封面常为“XXX标准/规范/规程/导则”单行大标题
    return bool(re.search(
        r"(?m)^\s*[一-鿿A-Za-z0-9（）()·、：: \-]{4,60}"
        r"(?:标准|规范|规程|导则|办法|规定|条例|技术要求)\s*$", text))


def _toc_leader_lines(lines: Iterable[TextLine]) -> int:
    return sum(1 for line in lines if TOC_LEADER.search(line.text))


def _is_english_contents(region: PageRegion) -> bool:
    """英文 CONTENTS 页：低中文占比 + 大量拉丁字母，或标题含 Contents。"""
    if region.page_index > 25:
        return False
    text = region.clean_text or ""
    compact = re.sub(r"\s+", "", text).lower()
    if "contents" in compact:
        return True
    cjk = len(re.findall(r"[一-鿿]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    return latin >= 20 and cjk <= latin * 0.15


def _looks_like_toc_continuation(region: PageRegion) -> bool:
    """目录续页：大量「第X章/第X节」或编号行，但几乎没有条文句。"""
    lines = [line.text.strip() for line in region.clean_lines if line.text.strip()]
    if not lines:
        return False
    heads = sum(1 for line in lines[:20]
                if re.match(r"^\s*第\s*[一二三四五六七八九十百零〇\d]+\s*[章节]", line)
                or re.match(r"^\s*附\s*录\s*[A-Z]", line))
    sentences = sum(1 for line in lines[:20] if len(line) > 40)
    return heads >= 3 and sentences <= 1


def _classify_role(index: int, region: PageRegion) -> str:
    text = region.clean_text
    body = nonws(text)
    if not body and region.image_area_ratio < 0.05:
        return schema.ROLE_BLANK
    if region.extraction == schema.EXTRACTION_TEXT_LAYER and _looks_cover(text, index):
        return schema.ROLE_COVER
    if index < 20 and _is_english_contents(region):
        return schema.ROLE_TOC
    if (TOC_TITLE.search(text) and
            (_toc_leader_lines(region.clean_lines) >= 3 or index < 12)):
        return schema.ROLE_TOC
    if index < 12 and _toc_leader_lines(region.clean_lines) >= 3:
        return schema.ROLE_TOC
    if index < 20 and _looks_like_toc_continuation(region):
        return schema.ROLE_TOC
    if PREFACE_TITLE.search(text) and index < 12:
        return schema.ROLE_PREFACE
    first = [line.text.strip() for line in region.clean_lines if line.text.strip()][:3]
    if any(EXPLANATION_TITLE.match(line) for line in first):
        return schema.ROLE_EXPLANATION
    if any(APPENDIX_TITLE.match(line) for line in first) and index > 2:
        return schema.ROLE_APPENDIX
    return schema.ROLE_BODY


def _detect_gutter(page: fitz.Page, lines: list[TextLine]) -> tuple[float | None, str]:
    width, height = page.rect.width, page.rect.height
    if height <= 0:
        return None, ""
    boxes = [line.bbox for line in lines if line.bbox]
    if boxes:
        bins = [0] * 20
        for x0, _y0, x1, _y1 in boxes:
            start = max(0, min(19, int(x0 / width * 20)))
            end = max(0, min(19, int(x1 / width * 20)))
            for i in range(start, end + 1):
                bins[i] += 1
        left = any(bins[:8])
        right = any(bins[12:])
        if left and right and not any(bins[8:12]):
            return width / 2.0, "text_gutter"
    # 扫描件无文本层：在中央 30%~70% 找一条近全白竖带
    try:
        pix = page.get_pixmap(matrix=fitz.Matrix(0.5, 0.5),
                              colorspace=fitz.csGRAY, alpha=False)
    except Exception:
        return None, ""
    w, h, stride = pix.width, pix.height, pix.stride
    data = pix.samples
    if w < 20 or h < 20:
        return None, ""
    best_start = best_len = 0
    run_start = None
    for x in range(int(w * 0.30), int(w * 0.70)):
        whites = sum(1 for y in range(h) if data[y * stride + x] >= 245)
        if whites >= h * 0.98:
            if run_start is None:
                run_start = x
            length = x - run_start + 1
            if length > best_len:
                best_start, best_len = run_start, length
        else:
            run_start = None
    if best_len >= max(3, int(w * 0.01)):
        center = (best_start + best_len / 2.0) / w
        if 0.32 <= center <= 0.68:
            return center * width, "image_gutter"
    return None, ""


def _is_header_footer(text: str, freq: dict[str, int], total_pages: int,
                      bbox: tuple[float, float, float, float] | None = None,
                      page_height: float = 0.0) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    if STANDARD_CODE_LINE.match(stripped):
        return True
    if PAGE_NO_LINE.match(stripped):
        # 纯数字只当页眉/页脚剔除；正文列表序号、目录页码、章号可能
        # 出现在页面中部，不能一律删除。
        if not bbox or page_height <= 0:
            return False
        top, bottom = bbox[1], bbox[3]
        return top <= page_height * 0.12 or bottom >= page_height * 0.88
    if any(pattern.search(stripped) for pattern in WEB_FOOTER_PATTERNS):
        return True
    if len(stripped) <= 40 and freq.get(stripped, 0) >= max(3, int(total_pages * 0.6)):
        # 每页都出现的“3.”“．1”是条号碎片，删掉就再也拼不回条文号
        if STRUCTURAL_NUMBER.match(stripped) and any(c in stripped for c in ".．"):
            return False
        return True
    return False


def _merge_heading_lines(lines: list[TextLine]) -> list[TextLine]:
    """把同一基线上被拆开的“编号 + 标题/正文”重新拼成一行。

    PDF 文本层常按列输出：先是一列编号，再是一列标题。因此不能只看
    紧邻的上一行，而要在最近几行里找同一基线、水平紧邻的纯编号行。
    """
    out: list[TextLine] = []
    merged_ids: set[int] = set()
    for line in lines:
        if not HEADING_ID_ONLY.match(line.text):
            target: TextLine | None = None
            for candidate in reversed(out[-8:]):
                if id(candidate) in merged_ids:
                    continue
                if (HEADING_ID_ONLY.match(candidate.text)
                        and candidate.bbox and line.bbox
                        and abs(candidate.bbox[1] - line.bbox[1]) <= 8
                        and 0 <= line.bbox[0] - candidate.bbox[2] <= 120):
                    target = candidate
                    break
            if target is not None:
                target.text = (target.text.rstrip() + " " + line.text.strip()).strip()
                target.raw = ((target.raw or target.text).rstrip() + " "
                              + (line.raw or line.text).strip()).strip()
                target.bbox = (target.bbox[0], min(target.bbox[1], line.bbox[1]),
                               max(target.bbox[2], line.bbox[2]),
                               max(target.bbox[3], line.bbox[3]))
                target.bold = target.bold or line.bold
                merged_ids.add(id(target))
                continue
        out.append(line)
    return out


def _merge_broken_lines(lines: list[TextLine]) -> list[TextLine]:
    """跨行断词：仅合并 ASCII 连字符断词，避免改写中文语义。"""
    out: list[TextLine] = []
    for line in lines:
        if out:
            prev = out[-1]
            if re.search(r"[A-Za-z]-$", prev.text) and re.match(r"^[a-z]", line.text):
                prev.text = prev.text[:-1] + line.text
                prev.raw = (prev.raw or prev.text)[:-1] + (line.raw or line.text)
                if prev.bbox and line.bbox:
                    prev.bbox = (prev.bbox[0], prev.bbox[1],
                                 max(prev.bbox[2], line.bbox[2]),
                                 max(prev.bbox[3], line.bbox[3]))
                continue
        out.append(line)
    return out


def _clean_region(region: PageRegion, freq: dict[str, int], total_pages: int) -> None:
    notes: list[str] = list(region.normalization_notes)
    merged = _merge_broken_lines(region.lines)
    page_height = max((line.bbox[3] for line in merged if line.bbox), default=0.0)
    normalized: list[TextLine] = []
    for line in merged:
        text, line_notes = normalize_line(line.text)
        notes.extend(line_notes)
        line.text = text
        normalized.append(line)
    kept = [line for line in normalized
            if not _is_header_footer(line.text, freq, total_pages,
                                     line.bbox, page_height)]
    kept = _merge_heading_lines(kept)
    region.clean_lines = kept
    region.clean_text = "\n".join(line.text for line in kept)
    body = nonws(region.clean_text)
    region.char_count = len(body)
    region.unique_chars = len(set(body))

    # 疑似污染条号：登记不改写
    for line in kept:
        text = line.text.strip()
        m = POLLUTED_CLAUSE.search(text)
        if m and (m.group(1).startswith(tuple("0123456789"))):
            notes.append(f"suspected_clause_number_pollution:{m.group(1)}")
            continue
        m2 = SPACED_CLAUSE.match(text)
        if m2 and re.match(r"^\s*\d{1,2}\s+[.．]|^\s*\d{1,2}[.．]\s+\d", text):
            notes.append(f"spaced_clause_number:{text[:40]}")
    # 去重保序
    seen: set[str] = set()
    unique_notes: list[str] = []
    for note in notes:
        if note not in seen:
            seen.add(note)
            unique_notes.append(note)
    region.normalization_notes = unique_notes


def _region_specs(doc: fitz.Document, page: fitz.Page, index: int,
                  enable_ocr: bool, ocr_fn: Callable[..., str] | None,
                  dpi: int) -> list[PageRegion]:
    lines = page_lines(page)
    width, height = page.rect.width, page.rect.height
    aspect = width / height if height else 0.0
    spread = False
    gutter: float | None = None
    gutter_kind = ""
    if aspect >= 1.25:
        gutter, gutter_kind = _detect_gutter(page, lines)
        if not gutter and image_area_ratio(page) >= 0.5:
            gutter, gutter_kind = width / 2.0, "aspect_image"
        spread = gutter is not None

    def build(clip: fitz.Rect | None, side: str) -> PageRegion:
        region = PageRegion(physical_page=index + 1, page_index=index, side=side,
                            clip=tuple(clip) if clip else None)
        region.lines = page_lines(page, clip=clip) if clip is not None else lines
        region.raw_text = "\n".join(line.raw or line.text for line in region.lines)
        region.aspect_ratio = (clip.width / clip.height
                               if clip is not None and clip.height else aspect)
        region.image_area_ratio = image_area_ratio(page, clip)
        region.book_page = _book_page(region.lines)
        region.double_spread = spread
        if spread:
            region.normalization_notes.append(f"double_spread_split:{gutter_kind}")
        needs, reason, readable = _quality(region.raw_text, region.image_area_ratio)
        if nonws(region.raw_text) and _looks_cover(region.raw_text, index):
            # 封面文字层可信时不因整页背景图触发 OCR
            needs, reason, readable = False, "", schema.READABLE
        region.needs_ocr = needs and enable_ocr
        region.ocr_reason = reason
        region.readable = readable
        if needs and not enable_ocr:
            region.extraction = schema.EXTRACTION_OCR
            region.readable = schema.UNREADABLE
            region.normalization_notes.append("ocr_skipped")
            return region
        if needs:
            ocr_text = _ocr_region(page, clip, dpi, ocr_fn)
            region.ocr_text = ocr_text
            # 只有“局部扫描 + 部分可信文本层”才保留双轨 hybrid；
            # 水印页/私用区乱码页/低文本页以 OCR 为准，避免文本层噪声重复。
            has_layer = (reason == "mixed_scan"
                         and len(nonws(region.raw_text)) >= 20)
            region.extraction = (schema.EXTRACTION_HYBRID if has_layer
                                 else schema.EXTRACTION_OCR)
            if len(nonws(ocr_text)) < 5:
                region.readable = schema.UNREADABLE
            else:
                region.readable = schema.OCR_SUSPECT
            ocr_lines = [TextLine(text=line, raw=line, page=index + 1)
                         for line in ocr_text.splitlines() if line.strip()]
            if region.extraction == schema.EXTRACTION_HYBRID:
                # 文本层已有内容时，OCR 只补充缺口，避免同一句出现两次
                existing = [nonws(line.text) for line in region.lines
                            if nonws(line.text)]
                fresh: list[TextLine] = []
                for line in ocr_lines:
                    body = nonws(line.text)
                    if not body or any(body == old or body in old or old in body
                                       for old in existing):
                        continue
                    existing.append(body)
                    fresh.append(line)
                region.lines = region.lines + fresh
                region.raw_text = region.raw_text + "\n" + "\n".join(
                    line.text for line in fresh)
            else:
                region.lines = ocr_lines
                region.raw_text = ocr_text
        return region

    if spread:
        left = fitz.Rect(0, 0, gutter, height)
        right = fitz.Rect(gutter, 0, width, height)
        return [build(left, "left"), build(right, "right")]
    return [build(None, "none")]


def _page_texts(regions: list[PageRegion]) -> dict[int, str]:
    texts: dict[int, str] = {}
    for region in regions:
        key = region.physical_page
        chunk = region.clean_text or region.raw_text
        texts[key] = (texts[key] + "\n" + chunk) if key in texts else chunk
    return texts


BODY_HEAD = re.compile(
    r"^\s*(?:1\s*总\s*则|1\s+范\s*围)\s*$"
    r"|^\s*第\s*一\s*章\s*总\s*则"
    r"|^\s*1\s*总\s*$"
    r"|^\s*1\s*[.．]\s*[O0o]\s*[.．]\s*1(?:\s|$)"
    r"|^\s*1\s*[.．]\s*0\s*[.．]\s*1(?:\s|$)")


def _body_like_page(text: str) -> bool:
    lines = [line.strip() for line in text.splitlines() if line.strip()][:10]
    if not lines:
        return False
    for line in lines:
        if BODY_HEAD.search(line):
            return True
        if (re.match(r"^\s*1\s*$", line) and len(lines) > 1
                and re.match(r"^\s*(?:总|范)", lines[1])):
            return True
        if re.match(r"^\s*1\s*[.．]\s*[O0o]\s*$", line):
            return True
        if re.match(r"^\s*第\s*[一二三四五六七八九十]+\s*章", line):
            return True
    joined = re.sub(r"\s+", "", "".join(lines[:3]))
    return joined.startswith("总则") or joined.startswith("范围")


def _english_heavy(text: str) -> bool:
    cjk = len(re.findall(r"[一-鿿]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    return latin >= 20 and cjk <= latin * 0.15


def detect_part_boundaries(page_texts: dict[int, str],
                           regions: list[PageRegion] | None = None
                           ) -> dict[str, Any]:
    """定位正文起点与条文说明起点（物理页，1-based）。"""
    pages = [page_texts.get(i, "") for i in range(1, len(page_texts) + 1)]
    body_start: int | None = None
    roles_by_page: dict[int, set[str]] = {}
    if regions:
        for region in regions:
            roles_by_page.setdefault(region.physical_page, set()).add(region.role)
        # 正文起点 = 第一个不是封面/前言/目录/空白、且出现“1 总则/1 范围/1.0.1”的页。
        # 比“最后一个目录页+1”稳妥：目录后可能还有编制说明，条文说明也自带目录。
        for page_no in range(1, len(pages) + 1):
            roles = roles_by_page.get(page_no, set())
            if roles & {schema.ROLE_COVER, schema.ROLE_PREFACE,
                        schema.ROLE_TOC, schema.ROLE_BLANK}:
                continue
            if _english_heavy(pages[page_no - 1]):
                continue
            if _body_like_page(pages[page_no - 1]):
                body_start = page_no
                break
    if body_start is None:
        try:
            from pipeline.standards.extract_elements import find_body_start
        except Exception:  # pragma: no cover - v1 始终存在
            find_body_start = None
        if find_body_start is not None:
            start_index, _ = find_body_start(pages)
            body_start = start_index + 1
        else:  # pragma: no cover
            body_start = 1
    explanation: int | None = None
    source = ""
    for page_no in range(body_start, len(pages) + 1):
        text = page_texts.get(page_no, "")
        if TOC_LEADER.search(text) and TOC_TITLE.search(text):
            continue
        head = [line.strip() for line in text.splitlines() if line.strip()][:8]
        if any(EXPLANATION_TITLE.match(line) for line in head):
            explanation, source = page_no, "heading"
            break
    if explanation is None:
        # 无标题页：正文之后条文号重新从 1.0.1/1.1 开始
        import re as _re
        max_chapter = 0
        for page_no in range(body_start, len(pages) + 1):
            head = [line.strip() for line in page_texts.get(page_no, "").splitlines()
                    if line.strip()][:3]
            for line in page_texts.get(page_no, "").splitlines():
                m = _re.match(r"^\s*(\d{1,2})(?:\.\d+){2}\s", line)
                if m:
                    max_chapter = max(max_chapter, int(m.group(1)))
            if page_no <= body_start:
                continue
            if not head:
                continue
            restart = _re.match(r"^\s*(?:1\.0\.1|1\.1)(?:\s|$)", head[0]) or (
                head[0].startswith("1 总则") and len(head) > 1 and
                _re.match(r"^\s*(?:1\.0\.1|1\.1)(?:\s|$)", head[1]))
            if restart and max_chapter >= 2:
                explanation, source = page_no, "restart"
                break
    # “起草说明/修订说明”封面到条文说明之间是编制说明，不是正文条文
    drafting: int | None = None
    upper = explanation if explanation is not None else len(pages)
    for page_no in range(body_start + 1, upper):
        text = page_texts.get(page_no, "")
        head = [line.strip() for line in text.splitlines() if line.strip()][:6]
        body = nonws(text)
        if any(DRAFTING_TITLE.match(line) for line in head) or (
                "起草说明" in body and len(body) <= 120):
            drafting = page_no
            break
    # 条文说明的封面/修订说明/自带目次之后，才是真正的条文说明正文
    explanation_body: int | None = None
    if explanation is not None:
        clause_like = re.compile(
            r"^\s*\d{1,2}(?:\s*[.．]\s*[0-9oOlIsS]{1,3}){2,3}(?:\s|$)")
        for page_no in range(explanation, len(pages) + 1):
            lines = [line.strip() for line in page_texts.get(page_no, "").splitlines()
                     if line.strip()]
            if any(clause_like.match(line) for line in lines):
                explanation_body = page_no
                break
    return {
        "body_start_page": body_start,
        "explanation_start_page": explanation,
        "explanation_source": source or None,
        "drafting_note_start_page": drafting,
        "explanation_body_start_page": explanation_body,
    }


def _apply_roles(regions: list[PageRegion], boundaries: dict[str, Any]) -> None:
    explanation_start = boundaries.get("explanation_start_page")
    body_start = boundaries.get("body_start_page") or 1
    appendix_from: int | None = None
    for region in sorted(regions, key=lambda r: (r.physical_page,
                                                 0 if r.side == "left" else 1)):
        page_no = region.physical_page
        if region.role in (schema.ROLE_COVER, schema.ROLE_PREFACE,
                           schema.ROLE_TOC, schema.ROLE_BLANK):
            continue
        if explanation_start and page_no >= explanation_start:
            region.role = schema.ROLE_EXPLANATION
            continue
        # 正文起点之前的前置页不能因为目录里出现“附录A”就被判成附录
        if page_no < body_start:
            continue
        first = [line.text.strip() for line in region.clean_lines
                 if line.text.strip()][:2]
        if any(APPENDIX_TITLE.match(line) for line in first):
            appendix_from = page_no
        if appendix_from is not None and page_no >= appendix_from:
            region.role = schema.ROLE_APPENDIX


def profile_pdf(pdf: str | Path | fitz.Document, *, enable_ocr: bool = True,
                ocr_fn: Callable[..., str] | None = None,
                dpi: int = DEFAULT_DPI) -> dict[str, Any]:
    """逐页诊断。返回 {page_count, pages, boundaries, ocr_engine_version}。"""
    doc = fitz.open(str(pdf)) if not isinstance(pdf, fitz.Document) else pdf
    owns_doc = not isinstance(pdf, fitz.Document)
    try:
        page_count = doc.page_count
        regions: list[PageRegion] = []
        for index in range(page_count):
            regions.extend(_region_specs(doc, doc[index], index, enable_ocr, ocr_fn, dpi))
    finally:
        if owns_doc:
            doc.close()

    # 全量原始行频次（用于识别重复页眉/水印）
    freq: dict[str, int] = {}
    total_pages = max(1, page_count)
    for region in regions:
        for line in region.lines:
            key = line.text.strip()
            if key:
                freq[key] = freq.get(key, 0) + 1

    for region in regions:
        _clean_region(region, freq, total_pages)
        region.role = _classify_role(region.page_index, region)

    page_texts = _page_texts(regions)
    boundaries = detect_part_boundaries(page_texts, regions)
    _apply_roles(regions, boundaries)

    return {
        "page_count": page_count,
        "pages": [region.public() for region in regions],
        "regions": regions,
        "boundaries": boundaries,
        "ocr_engine_version": ocr_engine_version() if enable_ocr else "disabled",
    }

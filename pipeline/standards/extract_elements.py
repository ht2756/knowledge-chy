#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从标准 PDF 中提取结构化要素（元数据 / 章节 / 条文 / 术语 / 引用标准）。

用法:
  python pipeline/standards/extract_elements.py <pdf> [<pdf> ...]
  python pipeline/standards/extract_elements.py --dir data/standards/pdfs

输出:
  data/standards_work/elements/<标准号>.json
  以及汇总 data/standards_work/elements/_index.json

设计原则:
  - 只做"可回溯"的机械抽取，不推断、不改写原文；
  - 每条条文保留 page / part(正文|条文说明) / 原始行号区间；
  - 扫描件（无文本层）标记 needs_ocr=true，不伪造内容。
"""
import json
import os
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
OUT_DIR = PROJECT / "data" / "standards_work" / "elements"

HEADER_CODE = re.compile(r"^\s*(?:GB|JGJ|DB11|CECS|CJJ|JG)\s*/?\s*T?\s*[\d.]+\s*[-—–]\s*\d{2,4}\s*$", re.I)
PAGE_NO = re.compile(r"^\s*\d{1,4}\s*$")
TOC_LINE = re.compile(r"[·\.]{4,}")
CHAPTER = re.compile(r"^\s*(\d{1,2})\s+([^\s\d·.][^·]{0,80})$")
CHAPTER_DOT = re.compile(r"^\s*(\d{1,2})[.、]\s*([^\s\d·][^·]{0,30})$")
SECTION = re.compile(r"^\s*(\d{1,2}\.\d{1,2})\s+([^\s·][^·]{0,80})$")
CLAUSE = re.compile(r"^\s*(\d{1,2}(?:\.\d{1,2}){2,3})\s+(?![·.\-–]\s*\d)([^\s·].*)$")
# “1.1【目的】……”式条文（部分地方审核标准用方括号小标题）
BRACKET_CLAUSE = re.compile(r"^\s*(\d{1,2}(?:\.\d{1,2}){1,3})\s*【([^】]{1,20})】\s*(.*)$")
# 导则常用“一、总则”式章节
POLICY_SECTION = re.compile(r"^\s*([一二三四五六七八九十]+)、\s*(.{1,30})$")
APPX_CLAUSE = re.compile(r"^\s*([A-Z]\.\d{1,2}(?:\.\d{1,2})?)\s+(?![·.\-–]\s*\d)([^\s·].*)$")
APPENDIX = re.compile(r"^\s*附\s*录\s*([A-Z])\s*(.*)$")
TABLE_CAP = re.compile(r"^\s*表\s*(\d+(?:\.\d+)*[-–]?\d*)\s*(.*)$")
TERM_HEAD = re.compile(r"^\s*(\d{1,2}\.\d{1,2}\.\d{1,2})\s+([^\s：:]{1,40})\s*$")
# 政策/法规类文件（办法、规定、条例、导则）用“第X章/第X条”编号
POLICY_CHAPTER = re.compile(r"^\s*第([一二三四五六七八九十百零〇]+)章\s*(.*)$")
POLICY_CLAUSE = re.compile(r"^\s*第([一二三四五六七八九十百零〇]+)条\s*(.*)$")
# 90 年代旧标准用“第3.2.1条”编号（GB 50165-92 等），章节用“第X节”
OLD_CLAUSE = re.compile(r"^第\s*(\d{1,2}(?:\.\s*\d{1,2}){1,2})\s*条\s*(.*)$")
OLD_SECTION = re.compile(r"^\s*第([一二三四五六七八九十百零〇]+)节\s*(.*)$")

CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def cn2int(s):
    """中文数字转整数，支持 一~九百九十九。"""
    total, cur = 0, 0
    for ch in s:
        if ch in CN_DIGITS:
            cur = CN_DIGITS[ch]
        elif ch == "十":
            total += (cur or 1) * 10
            cur = 0
        elif ch == "百":
            total += (cur or 1) * 100
            cur = 0
    return total + cur

META_PATTERNS = {
    "standard_id": [
        r"(?:标准编号|编\s*号|标准号)\s*[:：]\s*([A-Z]{2,6}\s*/?\s*T?\s*[\d.]+\s*[-—–]\s*\d{2,4})",
        r"^\s*((?:GB|JGJ|DB11|CECS|CJJ|JG)\s*/?\s*T?\s*[\d.]+\s*[-—–]\s*\d{2,4})\s*$",
    ],
    "name_zh": [
        r"^\s*((?:房屋|建筑|既有|危险|民用|工业|混凝土|砌体|钢|木|古建筑|农村|城镇)[^\n]{2,40}(?:标准|规范|规程|导则|办法|规定))\s*$"
    ],
    "publish_date": [r"(\d{4})[-年]\s*(\d{1,2})[-月]\s*(\d{1,2})\s*日?\s*发布"],
    "implement_date": [r"(\d{4})[-年]\s*(\d{1,2})[-月]\s*(\d{1,2})\s*日?\s*实施"],
}


def _clause_sort_key(cid):
    m = re.match(r"^第([一二三四五六七八九十百零〇]+)条$", cid)
    if m:
        return [(0, cn2int(m.group(1)))]
    parts = []
    for p in cid.split("."):
        parts.append((0, int(p)) if p.isdigit() else (1, p))
    return parts


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, errors="ignore").stdout


def normalize_pdf_text(txt):
    """NFKC 归一：全角数字/字母/标点转 ASCII（DB11 旧版标准常见）。
    旧版 PDF 常把小数点映射到私用区字符（如 U+E010 / U+1001B0）；
    仅当其紧邻数字时还原为 "."，其余私用区字符用空格替代。"""
    txt = unicodedata.normalize("NFKC", txt)

    def repl(m):
        i = m.start()
        prev = txt[i - 1] if i > 0 else ""
        nxt = txt[i + 1] if i + 1 < len(txt) else ""
        return "." if (prev.isdigit() or nxt.isdigit()) else " "

    txt = re.sub(r"[\ue000-\uf8ff\U000f0000-\U000ffffd\U00100000-\U0010fffd]", repl, txt)
    return tighten_number_dots(txt)


def tighten_number_dots(txt):
    """\u628a "2 . 0 . 1" \u8fd9\u7c7b\u88ab\u6392\u7248\u62c9\u5f00\u7684\u5c0f\u6570\u70b9/\u6761\u6587\u53f7\u6536\u7d27\u4e3a 2.0.1\u3002"""
    return re.sub(r"(?<=\d)[ \t]*\.[ \t]*(?=\d)", ".", txt)


def sidecar_path(pdf):
    return PROJECT / "data" / "standards_work" / "ocr_text" / (pdf.stem + ".txt")


def pdf_pages_text(pdf):
    """优先使用 OCR 旁车文本（data/standards_work/ocr_text/<stem>.txt）；
    旁车按 \f 分页，与 PDF 页序一致。"""
    sidecar = sidecar_path(pdf)
    if sidecar.exists():
        txt = sidecar.read_text(encoding="utf-8", errors="ignore")
    else:
        txt = run(["pdftotext", "-layout", "-enc", "UTF-8", str(pdf), "-"])
    return [normalize_pdf_text(p) for p in txt.split("\f")]


def clean_lines(page_text):
    # 先合并被拆行的条文号，再过滤页眉页码：旧版 PDF 的条文号可能拆成
    # 上一行只有章号 "2"，下一行以 ".1.1" 开头；章号行本身也符合页码形式。
    raw = page_text.splitlines()
    merged, i = [], 0
    while i < len(raw):
        s = raw[i].strip()
        nxt = raw[i + 1].strip() if i + 1 < len(raw) else ""
        if re.fullmatch(r"\d{1,2}", s) and re.match(r"^\.\d{1,2}(?:\.\d{1,2})?", nxt):
            merged.append(s + nxt)
            i += 2
            continue
        # 旧版 DB11 标准常把条文号按点拆成多行：“6.” / “2.3 ……”
        if re.fullmatch(r"\d{1,2}\.", s) and re.match(r"^\d{1,2}\.\d", nxt):
            merged.append(s + nxt)
            i += 2
            continue
        # “6.2.” / “3 ……” 形式
        if re.fullmatch(r"\d{1,2}(?:\.\d{1,2}){1,2}\.", s) and re.match(r"^\d", nxt):
            merged.append(s + nxt)
            i += 2
            continue
        merged.append(raw[i])
        i += 1

    lines = []
    for ln in merged:
        if HEADER_CODE.match(ln) or PAGE_NO.match(ln):
            continue
        lines.append(ln.rstrip())
    return lines


def find_body_start(pages):
    """跳过封面/前言/目次，返回正文起始页（0-based）与行号。"""
    toc_page = None
    for i, p in enumerate(pages[:12]):
        # 扫描件 OCR 后目次的点线常被识别成 "ee/oo"，不能只靠点线判断；
        # 前 12 页出现“目次/目录”即视为目次页。
        if re.search(r"目\s*次|目\s*录", p):
            toc_page = i
            break
    for i, p in enumerate(pages):
        if toc_page is not None and i <= toc_page:
            continue
        for ln in p.splitlines():
            if TOC_LINE.search(ln):
                continue
            m = re.match(r"^\s*1\s*总\s*则\s*$|^\s*1\s+范围\s*$|^\s*第[一二三四五六七八九十]+章\s*总\s*则\s*$", ln)
            # 扫描件 OCR 常把“总则”识别成“总 骨/总 贝”等，章标题匹配不到；
            # 用正文第一章第一条 1.0.1 作为兜底定位（目次页已跳过）。
            if m or re.match(r"^\s*1\s*[.．]\s*0\s*[.．]\s*1(?:\s|$)", ln):
                return i, ln
    return (toc_page + 1 if toc_page is not None else 0), None


def extract_metadata(pages, pdf):
    head = "\n".join(pages[:3])
    meta = {}
    for key, pats in META_PATTERNS.items():
        for pat in pats:
            m = re.search(pat, head, re.M)
            if m:
                if key in ("publish_date", "implement_date"):
                    meta[key] = "-".join(m.groups())
                else:
                    meta[key] = re.sub(r"\s+", " ", m.group(1)).strip()
                break
    info = run(["pdfinfo", str(pdf)])
    m = re.search(r"Pages:\s+(\d+)", info)
    meta["pages"] = int(m.group(1)) if m else None
    meta["file"] = pdf.name
    meta["file_size"] = pdf.stat().st_size
    return meta


def extract_structure(pages):
    start, _ = find_body_start(pages)
    clauses, chapters, tables = [], [], []
    cur = None
    in_explanation = False
    max_body_chapter = 0

    def note_body(cid):
        """记录正文已到达的最大章号，用于识别无标题的条文说明重启。"""
        nonlocal max_body_chapter
        if in_explanation:
            return
        head = cid.split(".")[0]
        if head.isdigit():
            max_body_chapter = max(max_body_chapter, int(head))

    # 先判断文档是否为“政策/法规体”（无 3.3.3 式条文号）。
    # 标准正文里也会出现“二、三级”“四、条文说明”等字样，
    # 若不分模式，会被误判成章节。
    # 旧标准（GB 50165-92 等）通篇用“第3.2.1条”编号，且 OCR 后
    # 偶有“3.2.1”样式的目录行；只要旧式条文号足够多，就按政策体解析。
    old_hits = 0
    for p in pages[start:]:
        for ln in clean_lines(p):
            if OLD_CLAUSE.match(ln):
                old_hits += 1
    old_style = old_hits >= 5
    if old_style:
        policy_mode = True
    else:
        policy_mode = True
        for p in pages[start:]:
            for ln in clean_lines(p):
                if CLAUSE.match(ln) or BRACKET_CLAUSE.match(ln):
                    policy_mode = False
                    break
            if not policy_mode:
                break

    def flush():
        nonlocal cur
        if cur:
            cur["text"] = re.sub(r"\n{3,}", "\n\n", "\n".join(cur.pop("_lines")).strip())
            if cur["text"]:
                clauses.append(cur)
        cur = None

    for pi in range(start, len(pages)):
        lines = clean_lines(pages[pi])
        nonempty_idx = [i for i, x in enumerate(lines) if x.strip()]
        for li, ln in enumerate(lines):
            s = ln.strip()
            if not s:
                if cur:
                    cur["_lines"].append("")
                continue
            if TOC_LINE.search(ln):
                continue
            # 不少标准的标题字之间带空格（如“条   文   说   明”），
            # 必须允许字间空白，否则条文说明会被误标为正文。
            if re.match(r"^(?:[一二三四五六七八九十]+、\s*)?条\s*文\s*说\s*明$|^修\s*订\s*说\s*明$", s) \
                    or re.match(r"^附\s*[：:]?\s*条\s*文\s*说\s*明", s):
                in_explanation = True
                flush()
                continue
            if re.match(r"^(本(标准|规范|规程)用词说明|引用标准名录|附加说明)", s):
                flush()
                continue

            # 政策/法规类：第X章 / 第X条 / 一、总则
            mps = POLICY_SECTION.match(ln)
            if policy_mode and not old_style and mps and not in_explanation and len(mps.group(2).strip()) <= 12 \
                    and "的" not in mps.group(2) \
                    and not re.search(r"[。；;，,.:：]$", mps.group(2).strip()):
                flush()
                chapters.append({"level": "chapter", "id": mps.group(1),
                                 "title": mps.group(2).strip(), "page": pi + 1, "part": "正文"})
                continue
            mp = POLICY_CHAPTER.match(ln)
            if policy_mode and mp and not in_explanation:
                flush()
                chapters.append({"level": "chapter", "id": f"第{mp.group(1)}章",
                                 "title": mp.group(2).strip(), "page": pi + 1, "part": "正文"})
                continue
            mos = OLD_SECTION.match(ln)
            if policy_mode and mos and not in_explanation:
                flush()
                chapters.append({"level": "section", "id": f"第{mos.group(1)}节",
                                 "title": mos.group(2).strip(), "page": pi + 1, "part": "正文"})
                continue
            mq = POLICY_CLAUSE.match(ln)
            if policy_mode and mq:
                flush()
                cid = f"第{mq.group(1)}条"
                cur = {"clause_id": cid, "heading": mq.group(2).strip(),
                       "page": pi + 1, "part": "条文说明" if in_explanation else "正文",
                       "chapter": "", "_lines": [mq.group(2).strip()]}
                note_body(cid)
                continue
            mo = OLD_CLAUSE.match(ln)
            if policy_mode and mo:
                flush()
                cid = re.sub(r"\s+", "", mo.group(1))
                cur = {"clause_id": cid, "heading": mo.group(2).strip(),
                       "page": pi + 1, "part": "条文说明" if in_explanation else "正文",
                       "chapter": cid.split(".")[0], "_lines": [mo.group(2).strip()]}
                note_body(cid)
                continue

            ma = APPENDIX.match(ln)
            if ma:
                flush()
                chapters.append({"level": "appendix", "id": ma.group(1),
                                 "title": ma.group(2).strip(), "page": pi + 1,
                                 "part": "条文说明" if in_explanation else "正文"})
                continue

            # chapter / section only in body, and only if line is a heading-like short line
            # 注意：条文中的编号列表 "1 达到设计使用年限..." 也很像章标题，
            # 用“标题很短 + 无句末标点”区分，避免把列表项误判为章。
            mc = CHAPTER.match(ln)
            if mc and not policy_mode and not in_explanation and len(mc.group(2).strip()) <= 12 \
                    and not re.search(r"[。；;，,.:：]$", s):
                flush()
                chapters.append({"level": "chapter", "id": mc.group(1),
                                 "title": mc.group(2).strip(), "page": pi + 1, "part": "正文"})
                continue
            mcd = CHAPTER_DOT.match(ln)
            if mcd and not policy_mode and not in_explanation and len(mcd.group(2).strip()) <= 12 \
                    and not re.search(r"[。；;，,.:：]$", s):
                flush()
                chapters.append({"level": "chapter", "id": mcd.group(1),
                                 "title": mcd.group(2).strip(), "page": pi + 1, "part": "正文"})
                continue
            # 部分标准的条文说明没有“条文说明”标题页（如 DB11/637-2015、
            # GB 50292-2015），表现为条文号在正文之后重新从 1.0.1 开始。
            # 仅在页面开头（前 3 个非空行）且上一行是“1 总则”时判定，
            # 避免把正文中的“第 1.0.1 条……”交叉引用误判为重启。
            if not in_explanation:
                m_restart = CLAUSE.match(ln) or BRACKET_CLAUSE.match(ln)
                if m_restart and m_restart.group(1) in ("1.0.1", "1.1") \
                        and max_body_chapter >= 2 and li in nonempty_idx:
                    rank = nonempty_idx.index(li)
                    prev = lines[nonempty_idx[rank - 1]].strip() if rank else ""
                    if rank <= 2 and (rank == 0 or re.match(r"^1\s*总\s*则$", prev)):
                        in_explanation = True
                        flush()

            mb = BRACKET_CLAUSE.match(ln)
            if mb and not TOC_LINE.search(ln):
                flush()
                cid = mb.group(1)
                head = f"【{mb.group(2)}】{(' ' + mb.group(3).strip()) if mb.group(3).strip() else ''}"
                cur = {"clause_id": cid, "heading": head, "page": pi + 1,
                       "part": "条文说明" if in_explanation else "正文",
                       "chapter": cid.split(".")[0], "_lines": [head]}
                note_body(cid)
                continue
            ms = SECTION.match(ln)
            if ms and not policy_mode and not in_explanation and len(ms.group(2).strip()) <= 20 \
                    and not re.search(r"[。；;，,.:：]$", s):
                flush()
                chapters.append({"level": "section", "id": ms.group(1),
                                 "title": ms.group(2).strip(), "page": pi + 1, "part": "正文"})
                continue

            mt = TABLE_CAP.match(ln)
            if mt:
                tables.append({"table_id": mt.group(1), "caption": mt.group(2).strip(), "page": pi + 1})
                if cur:
                    cur["_lines"].append(s)
                continue

            mcl = CLAUSE.match(ln) or APPX_CLAUSE.match(ln)
            if mcl:
                flush()
                cid = mcl.group(1)
                cur = {"clause_id": cid, "heading": mcl.group(2).strip(),
                       "page": pi + 1, "part": "条文说明" if in_explanation else "正文",
                       "chapter": cid.split(".")[0], "_lines": [mcl.group(2).strip()]}
                note_body(cid)
                continue
            if cur:
                cur["_lines"].append(s)
            else:
                # 正文前的引导段落，挂到 pseudo clause 0
                if s and len(s) > 8:
                    cur = {"clause_id": "0", "heading": "", "page": pi + 1,
                           "part": "条文说明" if in_explanation else "正文",
                           "chapter": "0", "_lines": [s]}
    flush()

    # 去重，保留首次出现（正文优先于条文说明）
    seen, out = set(), []
    for c in clauses:
        if c["clause_id"] == "0":
            continue
        key = (c["part"], c["clause_id"])
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    out.sort(key=lambda c: (0 if c["part"] == "正文" else 1, _clause_sort_key(c["clause_id"])))
    # 章节去重
    ch_seen, ch_out = set(), []
    for ch in chapters:
        key = (ch["level"], ch["id"], ch["part"])
        if key in ch_seen:
            continue
        ch_seen.add(key)
        ch_out.append(ch)
    # 丢弃正文第一章之前的目次残留
    body_pages = [ch["page"] for ch in ch_out if ch["level"] == "chapter"]
    if body_pages:
        first = min(body_pages)
        ch_out = [ch for ch in ch_out if ch["page"] >= first]
    return out, ch_out, tables


def extract_terms(clauses):
    terms = []
    for c in clauses:
        cid = c["clause_id"]
        if cid.startswith("2.1.") and c["part"] == "正文":
            head = c["heading"].strip()
            # 术语条文常见形式: "2.1.1 xxx" 或 "2.1.1 术语名 定义..."
            m = re.match(r"^([^\s，。；：]{2,20})\s+(.*)$", head)
            term = m.group(1) if m else head
            definition = (m.group(2) if m else "") + "\n" + c["text"]
            terms.append({"clause_id": cid, "term": term,
                          "definition": definition.strip(), "page": c["page"]})
    return terms


def extract_refs(pages, start):
    text = "\n".join(pages[start:])
    text = re.sub(r"[ \t]+", " ", text)
    refs = {}
    code_re = re.compile(r"((?:GB|JGJ|DB11|CECS|CJJ|JG)\s*/?\s*T?\s*[\d.]+\s*[-—–]\s*\d{2,4})")
    # 《名称》后跟标准号；允许跨行，先折叠空白但保留字符
    for m in re.finditer(r"《([^》]{2,60})》\s*((?:GB|JGJ|DB11|CECS|CJJ|JG)\s*/?\s*T?\s*[\d.]+\s*[-—–]\s*\d{2,4})", text):
        code = re.sub(r"\s+", "", m.group(2)).upper().replace("—", "-").replace("–", "-")
        code = code.replace("DB11/", "DB11/T ") if code.startswith("DB11/") and not code.startswith("DB11/T") else code
        refs[code] = re.sub(r"(?<=[一-鿿])\d{2,4}(?=[一-鿿])", "", re.sub(r"\s+", "", m.group(1)))
    return [{"code": k, "name": v} for k, v in refs.items()]


def parse_one(pdf):
    pages = pdf_pages_text(pdf)
    text = "\n".join(pages)
    text_len = sum(len(p.strip()) for p in pages)
    # 水印扫描件的文本层可能只有页眉水印（如“广州市房屋安全鉴定协会”），
    # 总字符数不少但每页有效字符极少、去重字符很少，按无文本层处理。
    avg_len = text_len / max(1, len(pages))
    uniq = len(set(re.sub(r"\s", "", text)))
    low_text = text_len < 200 or avg_len < 30 or uniq < 60
    meta = extract_metadata(pages, pdf)
    has_sidecar = sidecar_path(pdf).exists()
    meta["text_source"] = "ocr" if has_sidecar else "text_layer"
    if low_text and not has_sidecar:
        return {"metadata": meta, "needs_ocr": True, "clauses": [], "chapters": [],
                "terms": [], "tables": [], "referenced_standards": []}
    start, _ = find_body_start(pages)
    clauses, chapters, tables = extract_structure(pages)
    # 旧版“工程建设标准全文信息系统”PDF 的文本层常把数字整体丢失
    # （条文号、日期、限值全空），抽不到任何条文；有标准编号的按无文本层处理，
    # 交 OCR 旁车重抽。政策/导则文件名无标准编号，不在此列。
    if not clauses and not has_sidecar and re.search(r"(GB|JGJ|CECS|DB11)", pdf.stem, re.I):
        return {"metadata": meta, "needs_ocr": True, "clauses": [], "chapters": [],
                "terms": [], "tables": [], "referenced_standards": []}
    return {
        "metadata": meta,
        "needs_ocr": False,
        "body_start_page": start + 1,
        "chapters": chapters,
        "clauses": clauses,
        "terms": extract_terms(clauses),
        "tables": tables,
        "referenced_standards": extract_refs(pages, start),
    }


def main(argv):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pdfs = []
    if len(argv) >= 2 and argv[0] == "--dir":
        pdfs = sorted(Path(argv[1]).glob("*.pdf"))
    else:
        pdfs = [Path(a) for a in argv]
    index = []
    for pdf in pdfs:
        data = parse_one(pdf)
        sid = data["metadata"].get("standard_id") or pdf.stem
        safe = re.sub(r"[^\w一-鿿.-]+", "_", pdf.stem)
        out = OUT_DIR / f"{safe}.json"
        data["source_pdf"] = str(pdf.relative_to(PROJECT)) if pdf.is_absolute() else str(pdf)
        out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        index.append({"standard_id": sid, "name": data["metadata"].get("name_zh"),
                      "pages": data["metadata"].get("pages"),
                      "clauses": len(data["clauses"]), "terms": len(data["terms"]),
                      "needs_ocr": data["needs_ocr"],
                      "text_source": data["metadata"].get("text_source"),
                      "json": str(out.relative_to(PROJECT))})
        print(f"{sid:28s} clauses={len(data['clauses']):4d} terms={len(data['terms']):3d} "
              f"chapters={len(data['chapters']):3d} ocr={data['needs_ocr']}  {pdf.name}")
    (OUT_DIR / "_index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1:])

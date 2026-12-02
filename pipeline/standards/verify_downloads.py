#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
独立复核已下载的标准 PDF：不依赖下载 agent 的 manifest。

对每个 PDF：
  1. 文件是否真是 PDF、是否加密、页数；
  2. 首页/封面能否抽出标准号、名称、年份（文本层优先，失败则中文 OCR）；
  3. 与清单 依据文件清单.csv 的期望值比对；
  4. 按 SHA256 查重；
  5. 输出 PASS / WARN / FAIL 与原因。

用法:
  python pipeline/standards/verify_downloads.py [--dir data/standards/pdfs]
"""
import csv
import hashlib
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
DEFAULT_DIR = PROJECT / "data" / "standards" / "pdfs"
WORK = PROJECT / "data" / "standards_work"
TESS = PROJECT / "data" / "tessdata"
OCR_TMP = WORK / "_ocr_tmp"
OUT_CSV = WORK / "复核报告.csv"
OUT_MD = WORK / "复核报告.md"

CODE_RE = re.compile(
    r"(?i)(T/CECS|CECS|GBJ|GB/T|GB|JGJ/T|JGJ|DB11/T|DB11/|DB11|DBJ|CJJ/T|CJJ|JG/T|JG)\s*"
    r"(\d+(?:\.\d+)?)\s*(?:[-—–－−]\s*((?:19|20)?\d{2}))?")


def norm_text(s):
    return (s or "").replace("－", "-").replace("—", "-").replace("–", "-").replace("−", "-").replace("／", "/")


def canon_code(text):
    t = norm_text(text).upper()
    t = re.sub(r"\s+", "", t)
    t = t.replace("DB/11", "DB11").replace("D11/T", "DB11/T")
    m = re.match(r"^DB11\s*/?\s*(T)?\s*(\d+(?:\.\d+)?)(?:-((?:19|20)?\d{2}))?", t)
    if m:
        has_t, num, yr = m.group(1), m.group(2), m.group(3)
        return f"DB11/{'T ' if has_t else ''}{num}" + (f"-{yr}" if yr else "")
    m = CODE_RE.search(t)
    if not m:
        return None
    pfx, num, yr = m.group(1), m.group(2), m.group(3)
    if pfx == "GB/T" and num in {"50011", "50292", "50550", "50144"}:
        pfx = "GB"
    if pfx == "GB" and num in {"50344", "50784", "50621", "21086", "50152", "50261",
                               "51446", "14124", "11263", "709", "531.1", "20621"}:
        pfx = "GB/T"
    if pfx == "GB" and yr == "201":
        yr = "2010"
    return f"{pfx} {num}" + (f"-{yr}" if yr else "")


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, errors="ignore").stdout


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def code_from_filename(name):
    stem = re.sub(r"\.pdf$", "", name, flags=re.I)
    head = re.split(r"[一-鿿]", stem)[0].strip(" _-")
    head = head.replace("DB11_", "DB11/").replace("_T ", "/T ")
    head = head.replace("GB_T", "GB/T").replace("JGJ_T", "JGJ/T")
    if head.startswith("T_CECS"):
        head = head.replace("T_CECS", "T/CECS")
    return canon_code(head)


def extract_page_code(first):
    flat = norm_text(first)
    for m in re.finditer(r"(?:编\s*号|标准编号|标准号)[:：]?[ \t]*([A-Z][A-Za-z0-9./ \t\-]{2,32})", flat):
        c = canon_code(m.group(1))
        if c:
            return c
    for m in CODE_RE.finditer(flat):
        c = canon_code(m.group(0))
        if c:
            return c
    return None


def find_cover_code(pdf, expected_code, expected_name):
    """在前 8 页里找“封面页”：只含少量标准号且标准名称匹配度高的页。
    用于跳过公告/目录页（目录页会出现大量其他标准号），避免误判版本。"""
    best = None
    for pg in range(1, 9):
        t = run(["pdftotext", "-layout", "-enc", "UTF-8", "-f", str(pg), "-l", str(pg), str(pdf), "-"])
        codes = {c for c in (canon_code(m.group(0)) for m in CODE_RE.finditer(norm_text(t))) if c}
        if not codes:
            continue
        h = name_hit(expected_name, t) if expected_name else 0.0
        if len(codes) <= 3 and (best is None or h > best[1]):
            best = (codes, h, pg)
    if best and best[1] >= 0.4:
        codes, _, _ = best
        if expected_code and expected_code in codes:
            return expected_code
        if len(codes) == 1:
            return next(iter(codes))
    return None


OCR_CONFUSION = str.maketrans("OOSSLIZBGliszbg", "005512286115286")


def fix_ocr_codes(text):
    """修正 OCR 把标准号数字认成字母的常见错误（如 T/CECS 2S2-2019）。"""
    pat = re.compile(
        r"(?i)(T/CECS|CECS|GB/T|GB|JGJ/T|JGJ|DB11/T|DB11)\s*"
        r"([0-9OOSSLIZBGliszbg]{1,6}(?:\.[0-9]{1,2})?)\s*[-—–－−]\s*(\d{3,4})")

    def repl(m):
        num = m.group(2).translate(OCR_CONFUSION)
        if not re.search(r"\d", num):
            return m.group(0)
        # 仅当修正后确为数字时才替换，避免破坏正常编号
        if re.fullmatch(r"\d+(?:\.\d{1,2})?", num):
            return f"{m.group(1)} {num}-{m.group(3)}"
        return m.group(0)

    return pat.sub(repl, text)


def ocr_first_page(pdf):
    OCR_TMP.mkdir(parents=True, exist_ok=True)
    prefix = OCR_TMP / re.sub(r"[^\w.-]+", "_", pdf.stem)[:60]
    for old in OCR_TMP.glob(prefix.name + "*.png"):
        old.unlink()
    run(["pdftoppm", "-f", "1", "-l", "1", "-r", "200", "-png", str(pdf), str(prefix)])
    pngs = sorted(OCR_TMP.glob(prefix.name + "*.png"))
    if not pngs:
        return ""
    txt = run(["tesseract", str(pngs[0]), "stdout", "--tessdata-dir", str(TESS), "-l", "chi_sim"])
    return fix_ocr_codes(txt)


def load_inventory():
    path = WORK / "依据文件清单.csv"
    inv = {}
    for row in csv.DictReader(open(path, encoding="utf-8-sig")):
        c = canon_code(row["标准号/文号"])
        if c:
            inv[c] = row
    return inv


def norm_name(s):
    return re.sub(r"[\s《》（）()、,，.。:：\-—_/－]", "", norm_text(s))


def name_hit(expected, actual_text):
    exp = norm_name(expected)
    act = norm_name(actual_text)
    if not exp:
        return 1.0
    grams = [exp[i:i + 4] for i in range(0, max(1, len(exp) - 3))]
    if not grams:
        return 1.0 if exp in act else 0.0
    return sum(1 for g in grams if g in act) / len(grams)


def main(argv):
    d = Path(argv[argv.index("--dir") + 1]) if "--dir" in argv else DEFAULT_DIR
    d = d.resolve()
    inv = load_inventory()
    rows, hashes = [], defaultdict(list)
    for pdf in sorted(d.glob("*.pdf")):
        reasons, status = [], "PASS"
        info = run(["pdfinfo", str(pdf)])
        pages = re.search(r"Pages:\s+(\d+)", info)
        pages = int(pages.group(1)) if pages else 0
        encrypted = "Encrypted:        yes" in info
        first = run(["pdftotext", "-layout", "-enc", "UTF-8", "-f", "1", "-l", "6", str(pdf), "-"])
        first_flat = norm_name(first)
        fn_code = code_from_filename(pdf.name)
        expected = inv.get(fn_code)
        expected_name = expected["标准名称"] if expected else ""
        page_code = find_cover_code(pdf, fn_code, expected_name) or extract_page_code(first)
        used_ocr = False
        ocr_text = ""
        expected_year = re.search(r"-(\d{2,4})$", fn_code or "")
        expected_year = expected_year.group(1) if expected_year else ""

        # 文本层不可用/识别不到编号 → OCR 首页
        if (not first_flat or page_code is None) and pages:
            ocr_text = ocr_first_page(pdf)
            used_ocr = bool(ocr_text.strip())
            if ocr_text:
                ocr_flat = norm_name(ocr_text)
                if page_code is None:
                    page_code = extract_page_code(ocr_text)
                first_flat = first_flat + ocr_flat

        if pages == 0:
            status = "FAIL"; reasons.append("pdfinfo 无法识别页数（文件损坏或不是 PDF）")
        if pages and pages < 3:
            status = "FAIL"; reasons.append(f"页数异常({pages})")
        if encrypted:
            status = "WARN" if status == "PASS" else status
            reasons.append("PDF 加密")
        if not first_flat:
            status = "WARN" if status == "PASS" else status
            reasons.append("无文本层且 OCR 无结果")
        if used_ocr:
            reasons.append("文本层不可用，已用中文 OCR 核验")
        if fn_code is None:
            status = "WARN" if status == "PASS" else status
            reasons.append("文件名无法解析出标准号（可能是政策文件）")
        if page_code and fn_code:
            # 标准号主体必须一致；年份单独判断，首页常只印标准号不印年份
            fn_base, _, fn_yr = fn_code.partition("-")
            pg_base, _, pg_yr = page_code.partition("-")
            if fn_base != pg_base:
                # 扫描件 OCR 常在数字中段截断（如 "GB 5" / "GB/T 5"），
                # 若首页编号是文件名编号的前缀，判为 WARN 而非 FAIL。
                if len(pg_base.replace(" ", "")) >= 3 and \
                        fn_base.replace(" ", "").startswith(pg_base.replace(" ", "")):
                    status = "WARN" if status == "PASS" else status
                    reasons.append(f"首页编号 OCR 截断为 {page_code}，与文件名 {fn_code} 前缀一致，需目视复核")
                else:
                    status = "FAIL"; reasons.append(f"首页标准号 {page_code} ≠ 文件名 {fn_code}")
            elif fn_yr and pg_yr and fn_yr != pg_yr:
                status = "FAIL"; reasons.append(f"首页年份 {page_code} ≠ 文件名 {fn_code}")
            elif fn_yr and not pg_yr:
                if fn_yr in norm_text(first + ocr_text):
                    reasons.append(f"首页标准号未印年份，正文核到 {fn_yr}")
                else:
                    status = "WARN" if status == "PASS" else status
                    reasons.append(f"首页标准号未含年份，未核到 {fn_yr}")
        if page_code is None and (first_flat or ocr_text):
            status = "WARN" if status == "PASS" else status
            reasons.append("首页未识别到标准号")
        if expected is None and fn_code:
            status = "WARN" if status == "PASS" else status
            reasons.append("该标准号不在提取清单中")
        if expected_name and "?" not in expected_name and "待核" not in expected_name:
            hit = name_hit(expected_name, first + "\n" + ocr_text)
            if hit < 0.25:
                status = "WARN" if status == "PASS" else status
                reasons.append(f"首页名称与期望名称匹配度低({hit:.0%})")
        if expected_year and expected_year not in norm_text(first + ocr_text):
            status = "WARN" if status == "PASS" else status
            reasons.append(f"首页未出现期望年份 {expected_year}")

        h = sha256(pdf)
        hashes[h].append(pdf.name)
        rows.append({
            "文件名": pdf.name, "文件名标准号": fn_code or "", "首页标准号": page_code or "",
            "期望名称": expected_name, "页数": pages, "字节数": pdf.stat().st_size,
            "sha256": h, "核验结论": status, "原因": "；".join(reasons),
        })

    for r in rows:
        dup = hashes.get(r["sha256"], [])
        if len(dup) > 1:
            r["原因"] = (r["原因"] + "；" if r["原因"] else "") + "重复文件: " + " / ".join(dup)
            if r["核验结论"] == "PASS":
                r["核验结论"] = "WARN"

    WORK.mkdir(parents=True, exist_ok=True)
    with open(OUT_CSV, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["文件名"])
        w.writeheader(); w.writerows(rows)

    counts = defaultdict(int)
    for r in rows:
        counts[r["核验结论"]] += 1
    lines = ["# 标准文件独立复核报告", "",
             f"- 文件目录：`{d.relative_to(PROJECT) if PROJECT in d.parents else d}`",
             f"- 文件数：{len(rows)}",
             f"- PASS {counts['PASS']} / WARN {counts['WARN']} / FAIL {counts['FAIL']}", ""]
    for level in ("FAIL", "WARN", "PASS"):
        subset = [r for r in rows if r["核验结论"] == level]
        lines += [f"## {level}（{len(subset)}）", "", "| 文件 | 首页标准号 | 页数 | 原因 |", "|---|---|---|---|"]
        for r in subset:
            lines.append(f"| {r['文件名']} | {r['首页标准号']} | {r['页数']} | {r['原因']} |")
        lines.append("")
    OUT_MD.write_text("\n".join(lines), encoding="utf-8")
    print(f"checked {len(rows)} files -> {dict(counts)}")
    for r in rows:
        if r["核验结论"] != "PASS":
            print(f"  {r['核验结论']:4s} {r['文件名']} :: {r['原因']}")


if __name__ == "__main__":
    main(sys.argv[1:])

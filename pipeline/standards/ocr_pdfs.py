#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
对无文本层（或只有水印文本层）的标准 PDF 做逐页中文 OCR，
输出旁车文本 data/standards_work/ocr_text/<pdf stem>.txt（按 \\f 分页）。

用法:
  python pipeline/standards/ocr_pdfs.py                 # OCR 所有低文本 PDF
  python pipeline/standards/ocr_pdfs.py --only JGJ      # 只处理文件名含 JGJ 的
  python pipeline/standards/ocr_pdfs.py --list          # 只列出待 OCR 文件

设计:
  - 逐页渲染 + OCR，避免一次生成大量 PNG 占用磁盘；
  - 已有旁车文本则跳过（可断点续跑）；
  - 不做任何“修补/推断”，OCR 原文照录，供 element 抽取标注 text_source=ocr。
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
PDFS = PROJECT / "data" / "standards" / "pdfs"
OUT = PROJECT / "data" / "standards_work" / "ocr_text"
TMP = PROJECT / "data" / "standards_work" / "_ocr_pages"
TESS = PROJECT / "data" / "tessdata"


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, errors="ignore")


def pages(pdf):
    out = run(["pdfinfo", str(pdf)]).stdout
    m = re.search(r"Pages:\s+(\d+)", out)
    return int(m.group(1)) if m else 0


def pdf_text(pdf):
    return run(["pdftotext", "-layout", "-enc", "UTF-8", str(pdf), "-"]).stdout


def low_text(pdf, text):
    ps = pages(pdf)
    body = [p for p in text.split("\f")]
    avg = sum(len(p.strip()) for p in body) / max(1, ps)
    uniq = len(set(re.sub(r"\s", "", text)))
    return len(text.strip()) < 200 or avg < 30 or uniq < 60


def ocr_pdf(pdf, psm="6", force=False):
    dest = OUT / (pdf.stem + ".txt")
    if dest.exists() and not force:
        print(f"SKIP {pdf.name} (已有旁车)")
        return True
    n = pages(pdf)
    if not n:
        print(f"FAIL {pdf.name} (无法读取页数)")
        return False
    tmp = TMP / (re.sub(r"[^\w.-]+", "_", pdf.stem)[:80] + f"_{os.getpid()}_psm{psm}")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True, exist_ok=True)
    texts = []
    for i in range(1, n + 1):
        prefix = tmp / f"p{i:04d}"
        r = run(["pdftoppm", "-f", str(i), "-l", str(i), "-r", "250",
                 "-png", str(pdf), str(prefix)])
        pngs = sorted(tmp.glob(f"p{i:04d}*.png"))
        if not pngs:
            texts.append("")
            continue
        t = run(["tesseract", str(pngs[0]), "stdout",
                 "--tessdata-dir", str(TESS), "-l", "chi_sim", "--psm", psm])
        texts.append(t.stdout)
        for p in pngs:
            p.unlink()
        if i % 20 == 0:
            print(f"  {pdf.name}: {i}/{n}", flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    tmp_dest = dest.with_suffix(".txt.tmp")
    tmp_dest.write_text("\f".join(texts), encoding="utf-8")
    tmp_dest.replace(dest)
    shutil.rmtree(tmp, ignore_errors=True)
    chars = sum(len(t) for t in texts)
    print(f"DONE {pdf.name} pages={n} chars={chars}", flush=True)
    return True


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", action="append", default=[], help="只处理文件名包含该字符串的 PDF，可多次指定")
    ap.add_argument("--list", action="store_true", help="只列出待 OCR 文件")
    ap.add_argument("--jobs", type=int, default=1, help="并行 OCR 的 PDF 数")
    ap.add_argument("--force", action="store_true",
                    help="配合 --only 使用：指定文件即使文本层看似正常或已有旁车也强制 OCR")
    ap.add_argument("--psm", default="6", help="tesseract 页面分割模式（默认 6；双栏页用 3）")
    args = ap.parse_args(argv)
    OUT.mkdir(parents=True, exist_ok=True)
    todo = []
    for pdf in sorted(PDFS.glob("*.pdf")):
        if args.only and not any(s in pdf.name for s in args.only):
            continue
        if (OUT / (pdf.stem + ".txt")).exists() and not (args.force and args.only):
            continue
        if args.force and args.only:
            todo.append(pdf)
            continue
        txt = pdf_text(pdf)
        if low_text(pdf, txt):
            todo.append(pdf)
    if args.list:
        for p in todo:
            print(f"{pages(p):4d}  {p.name}")
        print(f"共 {len(todo)} 个待 OCR")
        return
    if args.jobs <= 1:
        ok = sum(1 for p in todo if ocr_pdf(p, args.psm, args.force))
    else:
        ok = 0
        with ProcessPoolExecutor(max_workers=args.jobs) as ex:
            futs = {ex.submit(ocr_pdf, p, args.psm, args.force): p for p in todo}
            for f in as_completed(futs):
                ok += 1 if f.result() else 0
    print(f"完成 {ok}/{len(todo)}")


if __name__ == "__main__":
    main(sys.argv[1:])

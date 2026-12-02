#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
按“页”并行 OCR 单个 PDF，用于大页数扫描件加速。

与 ocr_pdfs.py 的区别：ocr_pdfs.py 并行的是“文件”，单文件内部逐页串行；
本脚本把同一 PDF 的页分给多个 worker 同时 OCR，最后按页序合并。

用法:
  python pipeline/standards/ocr_pages_parallel.py <pdf> --psm 3 --jobs 6
  python pipeline/standards/ocr_pages_parallel.py <pdf> --out data/standards_work/ocr_text/x.txt

输出默认写入 data/standards_work/ocr_text/<pdf stem>.txt（按 \\f 分页）。
OCR 原文照录，不做修补。
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
OUT = PROJECT / "data" / "standards_work" / "ocr_text"
TMP = PROJECT / "data" / "standards_work" / "_ocr_pages"
TESS = PROJECT / "data" / "tessdata"


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, errors="ignore")


def page_count(pdf):
    m = re.search(r"Pages:\s+(\d+)", run(["pdfinfo", str(pdf)]).stdout)
    return int(m.group(1)) if m else 0


def ocr_page(pdf, page, psm, workdir, dpi):
    prefix = workdir / f"p{page:04d}"
    run(["pdftoppm", "-f", str(page), "-l", str(page), "-r", str(dpi),
         "-png", str(pdf), str(prefix)])
    pngs = sorted(workdir.glob(f"p{page:04d}*.png"))
    if not pngs:
        return page, ""
    r = run(["tesseract", str(pngs[0]), "stdout", "--tessdata-dir", str(TESS),
             "-l", "chi_sim", "--psm", str(psm)])
    for p in pngs:
        p.unlink(missing_ok=True)
    return page, r.stdout


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("--psm", default="6")
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--dpi", type=int, default=250)
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    pdf = Path(args.pdf)
    n = page_count(pdf)
    if not n:
        print(f"FAIL 无法读取页数: {pdf}")
        return 1
    out = Path(args.out) if args.out else OUT / (pdf.stem + ".txt")
    work = TMP / (re.sub(r"[^\w.-]+", "_", pdf.stem)[:70] + f"_par{os.getpid()}")
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)

    texts = {}
    done = 0
    with ThreadPoolExecutor(max_workers=args.jobs) as ex:
        futs = {ex.submit(ocr_page, pdf, i, args.psm, work, args.dpi): i
                for i in range(1, n + 1)}
        for f in as_completed(futs):
            page, txt = f.result()
            texts[page] = txt
            done += 1
            if done % 10 == 0:
                print(f"  {pdf.name}: {done}/{n}", flush=True)

    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".txt.part")
    tmp.write_text("\f".join(texts.get(i, "") for i in range(1, n + 1)), encoding="utf-8")
    tmp.replace(out)
    shutil.rmtree(work, ignore_errors=True)
    chars = sum(len(t) for t in texts.values())
    print(f"DONE {pdf.name} pages={n} chars={chars} psm={args.psm}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

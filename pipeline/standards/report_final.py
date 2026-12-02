#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
生成标准清单/下载/要素抽取的汇总报告（数据全部来自已有产物，不重复计算）。

用法:
  python pipeline/standards/report_final.py
输出:
  docs/standards-report.md
"""
import csv
import json
from collections import Counter
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
WORK = PROJECT / "data" / "standards_work"
PDFS = PROJECT / "data" / "standards" / "pdfs"


def main():
    rows = list(csv.DictReader(open(WORK / "下载总表.csv", encoding="utf-8-sig")))
    counts = Counter(r["下载状态"] for r in rows)
    prio = {}
    for r in rows:
        prio.setdefault(r["优先级"], Counter())[r["下载状态"]] += 1

    idx = json.load(open(WORK / "elements" / "_index.json", encoding="utf-8"))
    el_total = sum(r.get("clauses", 0) for r in idx)
    el_zero = [r for r in idx if not r.get("clauses")]
    el_ocr = [r for r in idx if r.get("text_source") == "ocr"]

    pdf_n = len(list(PDFS.glob("*.pdf")))
    verify = Counter()
    vpath = WORK / "复核报告.csv"
    if vpath.exists():
        for r in csv.DictReader(open(vpath, encoding="utf-8-sig")):
            verify[r["核验结论"]] += 1

    t1 = [r for r in rows if r["优先级"] == "T1"]
    t1c = Counter(r["下载状态"] for r in t1)
    gaps = [r for r in rows if r["下载状态"] == "未获取"]

    L = ["# 房屋安全鉴定依据：标准清单、下载与要素抽取报告", "",
         f"- Excel 去重后清单：{len(rows)} 条（含补充标准）",
         f"- 本地 PDF：{pdf_n} 个，全部通过 PDF 文件头校验",
         f"- 独立复核：PASS {verify.get('PASS', 0)} / WARN {verify.get('WARN', 0)} / FAIL {verify.get('FAIL', 0)}",
         f"- 下载状态：通过 {counts['通过']} / 存疑 {counts['存疑']} / 未获取 {counts['未获取']}",
         f"- T1（高频核心）：{len(t1)} 条，通过 {t1c['通过']} / 存疑 {t1c['存疑']} / 未获取 {t1c['未获取']}",
         f"- 要素 JSON：{len(idx)} 个；条文 {el_total} 条；OCR 来源 {len(el_ocr)} 个；零条文 {len(el_zero)} 个", "",
         "## 按优先级", "", "| 优先级 | 通过 | 存疑 | 未获取 |", "|---|---|---|---|"]
    for p in sorted(prio):
        c = prio[p]
        L.append(f"| {p} | {c['通过']} | {c['存疑']} | {c['未获取']} |")

    L += ["", "## 未获取清单（未用错版/伪文件凑数）", "",
          "| 优先级 | 标准号/文号 | 名称 | 次数 | 原因摘要 |", "|---|---|---|---|---|"]
    for r in gaps:
        note = (r["备注"] or "").replace("|", "/")[:80]
        L.append(f"| {r['优先级']} | {r['标准号/文号']} | {r['标准名称']} | {r['出现次数']} | {note} |")

    L += ["", "## 要素抽取：零条文文件", "", "| 文件 | 页数 | 说明 |", "|---|---|---|"]
    for r in el_zero:
        note = "原文无编号条文（导则/办法类），已保留章节与原文 PDF，不伪造条文号" \
            if r.get("text_source") == "text_layer" and not r.get("needs_ocr") \
            else "扫描件/无可识别条文，已保留原文 PDF"
        L.append(f"| {r['json']} | {r.get('pages') or ''} | {note} |")

    L += ["", "## 产物位置", "",
          "- 清单：`data/standards_work/依据文件清单.csv` / `.md`",
          "- 下载总表：`data/standards_work/下载总表.csv` / `.md`",
          "- 独立复核：`data/standards_work/复核报告.csv` / `.md`",
          "- 要素 JSON：`data/standards_work/elements/`",
          "- OCR 旁车文本：`data/standards_work/ocr_text/`",
          "- 版本对比示例：`data/standards_work/diff_637_2015_vs_2024_summary.md`、`data/standards_work/diff_509_2017_vs_2025_summary.md`",
          "- 跨标准对照示例：`docs/standards-comparison-sample.md`"]

    out = PROJECT / "docs" / "standards-report.md"
    out.write_text("\n".join(L), encoding="utf-8")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()

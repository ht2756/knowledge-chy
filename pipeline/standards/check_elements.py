#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
要素 JSON 质量门禁：结构完整性、页码范围、条文号重复、条款密度。

用法:
  python pipeline/standards/check_elements.py [--dir data/standards_work/elements]

输出:
  data/standards_work/elements/_quality.md
退出码 1 表示存在结构性问题（不代表条文内容正确）。
"""
import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
DEFAULT = PROJECT / "data" / "standards_work" / "elements"
REQUIRED = ("metadata", "clauses", "chapters", "terms", "tables", "referenced_standards")


def check_file(path):
    errs = []
    try:
        d = json.load(open(path, encoding="utf-8"))
    except Exception as e:
        return None, [f"JSON 解析失败: {e}"]
    for k in REQUIRED:
        if k not in d:
            errs.append(f"缺少字段 {k}")
    pages = (d.get("metadata") or {}).get("pages") or 0
    seen = set()
    for c in d.get("clauses", []):
        cid, part, page = c.get("clause_id"), c.get("part"), c.get("page")
        if not cid:
            errs.append("条文缺少 clause_id")
            continue
        key = (part, cid)
        if key in seen:
            errs.append(f"重复条文 {part}/{cid}")
        seen.add(key)
        if not isinstance(page, int) or page < 1 or (pages and page > pages):
            errs.append(f"条文 {cid} 页码越界: {page} (总页数 {pages})")
        if not (c.get("text") or "").strip():
            errs.append(f"条文 {cid} 正文为空")
    return d, errs


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=str(DEFAULT))
    args = ap.parse_args(argv)
    d = Path(args.dir)
    files = sorted(p for p in d.glob("*.json") if p.name != "_index.json")
    rows, total_err = [], 0
    for p in files:
        data, errs = check_file(p)
        if data is None:
            rows.append({"file": p.name, "clauses": 0, "src": "-", "errs": errs})
            total_err += len(errs)
            continue
        meta = data.get("metadata") or {}
        rows.append({
            "file": p.name,
            "clauses": len(data.get("clauses", [])),
            "src": meta.get("text_source", "-"),
            "needs_ocr": bool(data.get("needs_ocr")),
            "errs": errs,
        })
        total_err += len(errs)

    zero = [r for r in rows if r["clauses"] == 0]
    ocr = [r for r in rows if r["src"] == "ocr"]
    lines = ["# 要素 JSON 质量检查", "",
             f"- 文件数：{len(rows)}",
             f"- 条文总数：{sum(r['clauses'] for r in rows)}",
             f"- OCR 来源：{len(ocr)}",
             f"- 零条文：{len(zero)}",
             f"- 结构错误：{total_err}", ""]
    if zero:
        lines += ["## 零条文文件", "", "| 文件 | needs_ocr |", "|---|---|"]
        lines += [f"| {r['file']} | {r.get('needs_ocr', '')} |" for r in zero]
        lines.append("")
    bad = [r for r in rows if r["errs"]]
    if bad:
        lines += ["## 结构错误", "", "| 文件 | 错误 |", "|---|---|"]
        for r in bad:
            lines.append(f"| {r['file']} | {'；'.join(r['errs'][:5])} |")
        lines.append("")
    (d / "_quality.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"files={len(rows)} clauses={sum(r['clauses'] for r in rows)} "
          f"zero={len(zero)} ocr={len(ocr)} errors={total_err}")
    for r in bad:
        print(f"  {r['file']} :: {'；'.join(r['errs'][:3])}")
    return 1 if total_err else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

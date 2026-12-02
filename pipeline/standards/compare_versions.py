#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
对比两版标准的条文差异（基于 extract_elements.py 产出的 JSON）。

用法:
  python pipeline/standards/compare_versions.py <old.json> <new.json> <out_prefix>

输出:
  <out_prefix>_diff.csv   每条条文的差异类型/相似度/新旧原文
  <out_prefix>_summary.md 汇总报告

说明:
  - 只比较 part=正文 的条文；条文说明单独保留，不参与判级差异；
  - 先按 clause_id 对齐，未对齐的再按章节标题文本相似度二次匹配；
  - 相似度 < 0.90 记为“修改”，仅条款号变化记为“编号调整”。
"""
import csv
import json
import re
import sys
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]


def norm(s):
    s = re.sub(r"\s+", "", s or "")
    s = re.sub(r"[，。；：、,.;:（）()《》【】\[\]“”\"'—–\-]", "", s)
    return s


def load(path):
    d = json.load(open(path, encoding="utf-8"))
    body = {c["clause_id"]: c for c in d["clauses"] if c.get("part") == "正文"}
    return d, body


def sim(a, b):
    return SequenceMatcher(None, norm(a), norm(b)).ratio()


def compare(old, new):
    def ckey(cid):
        return [p.zfill(4) if p.isdigit() else p for p in re.split(r"[.]", cid)]

    old_list = sorted(old.values(), key=lambda c: ckey(c["clause_id"]))
    new_list = sorted(new.values(), key=lambda c: ckey(c["clause_id"]))
    used_new = set()
    matches = []

    # 贪心最佳匹配：先按正文全量找最相似条文，避免因新增/删除导致条款号整体错位
    for o in old_list:
        best_j, best_r = None, 0.0
        for j, n in enumerate(new_list):
            if j in used_new:
                continue
            r = sim(o.get("text", ""), n.get("text", ""))
            # 条款号相同则加权，减少重复模板文本误配
            if o["clause_id"] == n["clause_id"]:
                r += 0.05
            if r > best_r:
                best_j, best_r = j, r
        if best_j is not None and best_r >= 0.60:
            used_new.add(best_j)
            matches.append((o, new_list[best_j], min(best_r, 1.0)))

    matched_old = {id(o) for o, _, _ in matches}
    rows = []
    for o, n, r in matches:
        kind = "未变/微调" if r >= 0.90 else "修改"
        rows.append({"clause_id": f"{o['clause_id']}→{n['clause_id']}" if o["clause_id"] != n["clause_id"] else o["clause_id"],
                     "diff_type": kind, "similarity": round(r, 3),
                     "old_heading": o.get("heading", ""), "new_heading": n.get("heading", ""),
                     "old_page": o.get("page"), "new_page": n.get("page"),
                     "old_text": o.get("text", ""), "new_text": n.get("text", "")})
    for n in new_list:
        if id(n) in {id(x[1]) for x in matches}:
            continue
        rows.append({"clause_id": n["clause_id"], "diff_type": "新增", "similarity": 0,
                     "old_heading": "", "new_heading": n.get("heading", ""),
                     "old_page": "", "new_page": n.get("page"),
                     "old_text": "", "new_text": n.get("text", "")})
    for o in old_list:
        if id(o) in matched_old:
            continue
        rows.append({"clause_id": o["clause_id"], "diff_type": "删除", "similarity": 0,
                     "old_heading": o.get("heading", ""), "new_heading": "",
                     "old_page": o.get("page"), "new_page": "",
                     "old_text": o.get("text", ""), "new_text": ""})
    return rows


def main(argv):
    if len(argv) < 3:
        raise SystemExit(__doc__)
    old_path, new_path, prefix = argv[0], argv[1], argv[2]
    old_doc, old = load(old_path)
    new_doc, new = load(new_path)
    if "--main" in argv:
        old = {k: v for k, v in old.items() if k[:1].isdigit()}
        new = {k: v for k, v in new.items() if k[:1].isdigit()}
    rows = compare(old, new)
    counts = Counter(r["diff_type"] for r in rows)
    prefix = Path(prefix)
    prefix.parent.mkdir(parents=True, exist_ok=True)
    with open(str(prefix) + "_diff.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader(); w.writerows(rows)
    top = [r for r in rows if r["diff_type"] == "修改"][:30]
    lines = [
        f"# 版本对比：{old_path} → {new_path}", "",
        f"- 旧版正文条文：{len(old)}；新版正文条文：{len(new)}",
        f"- 新增 {counts['新增']}；删除 {counts['删除']}；修改 {counts['修改']}；"
        f"未变/微调 {counts['未变/微调']}", "",
        "> 相似度 < 0.90 视为修改；条款号变化时以“旧→新”标注。", "",
        "## 修改幅度最大的条文（前 30）", "",
        "| 条款 | 相似度 | 旧标题 | 新标题 | 页(旧→新) |", "|---|---|---|---|---|",
    ]
    for r in top:
        lines.append(f"| {r['clause_id']} | {r['similarity']:.2f} | {r['old_heading'][:40]} | "
                     f"{r['new_heading'][:40]} | {r['old_page']}→{r['new_page']} |")
    lines += ["", "## 新增条款（前 30）", "", "| 条款 | 标题 | 页 |", "|---|---|---|"]
    for r in [x for x in rows if x["diff_type"] == "新增"][:30]:
        lines.append(f"| {r['clause_id']} | {r['new_heading'][:50]} | {r['new_page']} |")
    lines += ["", "## 删除条款（前 30）", "", "| 条款 | 标题 | 页 |", "|---|---|---|"]
    for r in [x for x in rows if x["diff_type"] == "删除"][:30]:
        lines.append(f"| {r['clause_id']} | {r['old_heading'][:50]} | {r['old_page']} |")
    Path(str(prefix) + "_summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"{dict(counts)} -> {prefix}_diff.csv / _summary.md")


if __name__ == "__main__":
    main(sys.argv[1:])

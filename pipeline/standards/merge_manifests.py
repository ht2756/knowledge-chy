#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
合并各下载 agent 的 manifest，与《依据文件清单.csv》逐项对账，
输出下载总表与缺口清单。

用法:
  python pipeline/standards/merge_manifests.py
"""
import csv
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
WORK = PROJECT / "data" / "standards_work"
PDFS = PROJECT / "data" / "standards" / "pdfs"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_downloads import canon_code, norm_text  # noqa: E402

MANIFESTS = sorted(WORK.glob("manifest_*.csv"))


def norm_name(s):
    return re.sub(r"[\s《》（）()、,，.。:：\-—_/－]", "", norm_text(s))


def main():
    inventory = list(csv.DictReader(open(WORK / "依据文件清单.csv", encoding="utf-8-sig")))
    manifests = []
    for p in MANIFESTS:
        for r in csv.DictReader(open(p, encoding="utf-8-sig")):
            r["_manifest"] = p.name
            manifests.append(r)

    by_code, by_name = defaultdict(list), defaultdict(list)
    for r in manifests:
        c = canon_code(r.get("标准号", ""))
        if c:
            by_code[c].append(r)
        n = norm_name(r.get("标准号", "") + r.get("期望名称", ""))
        if n:
            by_name[n].append(r)

    rows, seen = [], set()
    for inv in inventory:
        code = canon_code(inv["标准号/文号"])
        name_key = norm_name(inv["标准号/文号"] + inv["标准名称"])
        cands = by_code.get(code, []) if code else []
        if not cands and code is None:
            # 政策文件无标准号，按名称/文号模糊匹配
            cands = [r for r in manifests
                     if norm_name(inv["标准名称"]) and
                     (norm_name(inv["标准名称"]) in norm_name(r.get("期望名称", "") + r.get("文件名", ""))
                      or norm_name(r.get("标准号", "")) in name_key)]
        best = None
        rank = {"通过": 2, "存疑": 1}

        # 候选排序：通过 > 存疑 > 未获取；同状态优先人工核验的 manifest_M。
        def score(r):
            return (rank.get(r.get("核验结论"), 0),
                    1 if r.get("_manifest", "").startswith("manifest_M") else 0)

        cands_sorted = sorted(cands, key=score, reverse=True)
        best = cands_sorted[0] if cands_sorted else None
        if best:
            seen.add(id(best))
            status = best.get("核验结论", "")
            fn = best.get("文件名", "")
            pages, src, note = best.get("页数", ""), best.get("来源类型", ""), best.get("备注", "")
        else:
            status, fn, pages, src, note = "未下载", "", "", "", ""
        rows.append({
            "标准号/文号": inv["标准号/文号"], "标准名称": inv["标准名称"],
            "出现次数": inv["出现次数"], "优先级": inv["优先级"], "类别": inv["类别"],
            "下载状态": status, "文件名": fn, "页数": pages, "来源类型": src,
            "备注": note, "manifest": best.get("_manifest", "") if best else "",
        })
    # manifest 中有、清单中没有的（补充标准）
    inv_codes = {canon_code(inv["标准号/文号"]) for inv in inventory}
    inv_codes.discard(None)
    sup = {}
    for r in manifests:
        if id(r) in seen:
            continue
        rc = canon_code(r.get("标准号", ""))
        if rc and rc in inv_codes:
            continue  # 已由清单条目代表，避免同一标准重复两行
        if rc and not re.search(r"(19|20)\d{2}", rc) and any(c.startswith(rc) for c in inv_codes):
            continue  # 无年份幻影行：清单已有带年份版本，不再补一行
        if rc:
            prev = sup.get(rc)
            if prev is None or score(prev) < score(r):
                sup[rc] = r
            continue
        rows.append({
            "标准号/文号": r.get("标准号", ""), "标准名称": r.get("期望名称", ""),
            "出现次数": "", "优先级": "补", "类别": "补充",
            "下载状态": r.get("核验结论", ""), "文件名": r.get("文件名", ""),
            "页数": r.get("页数", ""), "来源类型": r.get("来源类型", ""),
            "备注": r.get("备注", ""), "manifest": r.get("_manifest", ""),
        })
    for r in sup.values():
        rows.append({
            "标准号/文号": r.get("标准号", ""), "标准名称": r.get("期望名称", ""),
            "出现次数": "", "优先级": "补", "类别": "补充",
            "下载状态": r.get("核验结论", ""), "文件名": r.get("文件名", ""),
            "页数": r.get("页数", ""), "来源类型": r.get("来源类型", ""),
            "备注": r.get("备注", ""), "manifest": r.get("_manifest", ""),
        })

    out = WORK / "下载总表.csv"
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader(); w.writerows(rows)

    counts = Counter(r["下载状态"] for r in rows)
    prio = defaultdict(Counter)
    for r in rows:
        prio[r["优先级"]][r["下载状态"]] += 1
    lines = ["# 标准/文件下载总表", "",
             f"- 清单条目：{len(inventory)}；合并后条目：{len(rows)}",
             f"- 通过 {counts['通过']} / 存疑 {counts['存疑']} / 未获取 {counts['未获取']} / 未下载 {counts['未下载']}", "",
             "## 按优先级", "", "| 优先级 | 通过 | 存疑 | 未获取 | 未下载 |", "|---|---|---|---|---|"]
    for p in sorted(prio):
        c = prio[p]
        lines.append(f"| {p} | {c['通过']} | {c['存疑']} | {c['未获取']} | {c['未下载']} |")
    lines += ["", "## 缺口（T1/T2）", "", "| 标准号 | 名称 | 次数 | 优先级 | 状态 |", "|---|---|---|---|---|"]
    for r in rows:
        if r["下载状态"] in ("未获取", "未下载") and r["优先级"] in ("T1", "T2"):
            lines.append(f"| {r['标准号/文号']} | {r['标准名称'][:30]} | {r['出现次数']} | {r['优先级']} | {r['下载状态']} |")
    (WORK / "下载总表.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"rows={len(rows)} {dict(counts)} -> {out}")


if __name__ == "__main__":
    main()

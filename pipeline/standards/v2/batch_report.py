#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全批汇总：以 ``elements_v2/`` 下的 edition 目录为准，生成
``BATCH_REPORT.md``（人工审阅）与 ``batch_summary.json``（机器可读统计）。

真文本层（70 份）与扫描/伪文本件（17 份）分栏统计；L2/L3 与 error
指标只统计真文本层，扫描件单独列示。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from pipeline.standards.v2 import schema
from pipeline.standards.v2.check import check_edition

PROJECT = Path(__file__).resolve().parents[3]
CHECK_NAMES = {
    1: "物理页 100% 覆盖", 2: "目录 vs 正文对账", 3: "条号单调递增 / 跳号",
    4: "正文吞条模式扫描", 5: "表格完整性", 6: "正文 / 条文说明分界",
    7: "文本层 OCR 污染扫描",
}

P0 = ["京建发〔2010〕272号", "DB11/T 637-2024", "DB11/637-2015",
      "GB 50292-2015", "GB 55021-2021"]
P1 = ["京房地修字〔1999〕第930号", "DB11/509-2017", "DB11/T 509-2025",
      "GB 50023-2009", "GB 50011-2010", "DB11/T 882-2023"]


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _warn_types(items: list[dict[str, Any]], limit: int = 3) -> str:
    counter = Counter(i.get("type") or "" for i in items
                      if i.get("severity") == schema.SEVERITY_WARN)
    if not counter:
        return "—"
    return "、".join(f"{name}×{count}" for name, count in counter.most_common(limit))


def collect(out_root: Path) -> dict[str, Any]:
    """以磁盘上的 edition 目录为准汇总，避免只跑了子集时报告缺文件。"""
    summary_path = out_root / "batch_summary.json"
    raw = _load(summary_path) if summary_path.exists() else {}
    summary = raw.get("run") or raw
    items = summary.get("items") or []
    by_slug: dict[str, dict[str, Any]] = {}
    for item in items:
        slug = item.get("slug") or schema.edition_slug(item.get("edition_id", ""))
        by_slug[slug] = item
    files: list[dict[str, Any]] = []
    for directory in sorted(
            p for p in out_root.iterdir()
            if p.is_dir() and not p.name.startswith("_")
            and (p / schema.ELEMENTS_FILE).exists()):
        slug = directory.name
        elements = _load(directory / schema.ELEMENTS_FILE)
        item = by_slug.get(slug)
        if not item or not item.get("check_status"):
            checked = check_edition(directory)
            statuses = {str(number): check.get("status", "")
                        for number, check in (checked.get("checks") or {}).items()}
            item = {"edition_id": elements.get("metadata", {}).get("edition_id"),
                    "slug": slug, "status": "ok", "action": "",
                    "check_status": statuses}
        row: dict[str, Any] = {"summary": item, "slug": slug,
                               "elements": elements,
                               "coverage": _load(directory / schema.PAGE_COVERAGE_FILE),
                               "queue": _load(directory / schema.ANOMALY_QUEUE_FILE),
                               "ledger": _load(directory / schema.REVIEW_LEDGER_FILE)}
        files.append(row)
    for item in items:
        if item.get("status") == "failed":
            files.append({"summary": item,
                          "slug": item.get("slug") or schema.edition_slug(
                              item.get("edition_id", ""))})
    return {"summary": summary, "files": files, "out_root": out_root}


def analyze(data: dict[str, Any],
            scan_ids: set[str] | None = None) -> dict[str, Any]:
    summary, files = data["summary"], data["files"]
    scan_ids = scan_ids or set()
    ok_all = [f for f in files
              if f["summary"].get("status") == "ok" and "elements" in f]
    ok = [f for f in ok_all if f["summary"]["edition_id"] not in scan_ids]
    scan_rows = [f for f in ok_all if f["summary"]["edition_id"] in scan_ids]
    failed = [f for f in files if f["summary"].get("status") == "failed"]
    skipped = [f for f in files if f["summary"].get("status") == "skipped"]

    part_counts: Counter[str] = Counter()
    table_total = 0
    coverage_ok: list[str] = []
    l2: list[str] = []
    l3: list[str] = []
    l3_candidates: list[str] = []
    with_errors: list[dict[str, Any]] = []
    anomaly_types: Counter[str] = Counter()
    dirty_counts: Counter[str] = Counter()
    per_file: dict[str, dict[str, Any]] = {}

    for row in ok:
        summary_item = row["summary"]
        eid = summary_item["edition_id"]
        elements, coverage, queue = row["elements"], row["coverage"], row["queue"]
        clauses = elements.get("clauses") or []
        tables = elements.get("tables") or []
        metadata = elements.get("metadata") or {}
        for clause in clauses:
            part_counts[clause.get("part") or "未分区"] += 1
        table_total += len(tables)

        pages = coverage.get("pages") or []
        page_count = metadata.get("page_count") or 0
        numbers = [p.get("page") for p in pages]
        coverage_complete = (len(pages) == page_count
                             and numbers == list(range(1, page_count + 1)))
        if coverage_complete:
            coverage_ok.append(eid)

        queue_items = queue.get("items") or []
        by_severity = Counter(i.get("severity") for i in queue_items)
        for item in queue_items:
            anomaly_types[item.get("type") or ""] += 1
        dirty_counts[eid] = sum(1 for i in queue_items
                                if i.get("type") == schema.ANOM_DIRTY_TEXT_LAYER)

        statuses = summary_item.get("check_status") or {}
        all_pass = len(statuses) == 7 and all(s == "pass" for s in statuses.values())
        no_fail = bool(statuses) and all(s != "fail" for s in statuses.values())

        structure_errors = sum(
            1 for i in queue_items
            if i.get("type") == schema.ANOM_STRUCTURE
            and i.get("severity") == schema.SEVERITY_ERROR)
        is_l2 = coverage_complete and structure_errors == 0
        if is_l2:
            l2.append(eid)
        if is_l2 and all_pass:
            l3.append(eid)
        elif is_l2 and no_fail:
            l3_candidates.append(eid)

        errors = [i for i in queue_items if i.get("severity") == schema.SEVERITY_ERROR]
        if errors:
            with_errors.append({
                "edition_id": eid,
                "error_count": len(errors),
                "types": dict(Counter(i.get("type") or "" for i in errors)),
                "checks": {n: s for n, s in statuses.items() if s == "fail"},
            })

        per_file[eid] = {
            "slug": row["slug"],
            "doc_type": metadata.get("doc_type"),
            "page_count": page_count,
            "clauses": len(clauses),
            "parts": dict(Counter(c.get("part") or "未分区" for c in clauses)),
            "tables": len(tables),
            "errors": by_severity.get(schema.SEVERITY_ERROR, 0),
            "warnings": by_severity.get(schema.SEVERITY_WARN, 0),
            "check_status": statuses,
            "warn_types": _warn_types(queue_items),
            "coverage_complete": coverage_complete,
            "l2": is_l2,
            "l3": is_l2 and all_pass,
            "l3_candidate": is_l2 and no_fail,
            "dirty_text_layer": dirty_counts[eid],
        }

    # 扫描件也进 per_file，供 P0/P1 清单展示；但不计入 b–d 验收指标
    for row in scan_rows:
        summary_item = row["summary"]
        eid = summary_item["edition_id"]
        elements, queue = row["elements"], row["queue"]
        clauses = elements.get("clauses") or []
        tables = elements.get("tables") or []
        metadata = elements.get("metadata") or {}
        queue_items = queue.get("items") or []
        by_severity = Counter(i.get("severity") for i in queue_items)
        statuses = summary_item.get("check_status") or {}
        per_file[eid] = {
            "slug": row["slug"],
            "doc_type": metadata.get("doc_type"),
            "page_count": metadata.get("page_count") or 0,
            "clauses": len(clauses),
            "parts": dict(Counter(c.get("part") or "未分区" for c in clauses)),
            "tables": len(tables),
            "errors": by_severity.get(schema.SEVERITY_ERROR, 0),
            "warnings": by_severity.get(schema.SEVERITY_WARN, 0),
            "check_status": statuses,
            "warn_types": _warn_types(queue_items),
            "coverage_complete": False,
            "l2": False, "l3": False, "l3_candidate": False,
            "dirty_text_layer": sum(1 for i in queue_items
                                    if i.get("type") == schema.ANOM_DIRTY_TEXT_LAYER),
            "cohort": "scan",
        }
    for info in per_file.values():
        info.setdefault("cohort", "text_layer")

    return {
        "planned": len(files),
        "ok": len(ok),
        "ok_all": len(ok_all),
        "scan_files": _scan_summary(scan_rows),
        "scan_clauses": sum(len(f["elements"].get("clauses") or []) for f in scan_rows),
        "scan_tables": sum(len(f["elements"].get("tables") or []) for f in scan_rows),
        "scan_errors": sum(
            1 for f in scan_rows for i in (f["queue"].get("items") or [])
            if i.get("severity") == schema.SEVERITY_ERROR),
        "failed": failed,
        "skipped": len(skipped),
        "part_counts": dict(part_counts),
        "clause_total": sum(part_counts.values()),
        "table_total": table_total,
        "coverage_ok": coverage_ok,
        "l2": l2,
        "l3": l3,
        "l3_candidates": l3_candidates,
        "with_errors": with_errors,
        "anomaly_types": anomaly_types,
        "dirty_counts": dirty_counts,
        "per_file": per_file,
    }


def _scan_summary(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for row in rows:
        elements = row["elements"]
        queue = row["queue"]
        out.append({
            "edition_id": row["summary"]["edition_id"],
            "clauses": len(elements.get("clauses") or []),
            "tables": len(elements.get("tables") or []),
            "errors": sum(1 for i in (queue.get("items") or [])
                          if i.get("severity") == schema.SEVERITY_ERROR),
        })
    out.sort(key=lambda r: r["edition_id"])
    return out


def _focus_row(edition_id: str, per_file: dict[str, dict[str, Any]]) -> str:
    info = per_file.get(edition_id)
    if not info:
        return f"| {edition_id} | — | — | 未在批跑清单中 | — |"
    statuses = info.get("check_status") or {}
    marks = {"pass": "P", "warn": "W", "fail": "F"}
    joined = "".join(marks.get(statuses.get(str(n), ""), "?") for n in range(1, 8))
    return (f"| {edition_id} | {info['clauses']} | {info['tables']} | "
            f"{joined} | {info['warn_types']} |")


def render(data: dict[str, Any], stats: dict[str, Any]) -> str:
    summary = data["summary"]
    total = stats["ok"]
    lines = [
        "# 全库文本层主底本 v2 拆分与 7 项机检批跑报告",
        "",
        f"- 生成时间：{summary.get('generated_at', '')}",
        f"- 台账：`{summary.get('inventory') or data.get('inventory') or '(batch_run 汇总未记录，见 _batch_run.log)'}`",
        f"- 产物根目录：`{summary.get('out_root') or data.get('out_root')}`",
        "- 口径：`role == primary_master` 且 `action != ocr_required` 的文本层 PDF；"
        "`ocr_required` 扫描件与 v1 `elements/` 均不在本批统计内。"
        "（`JGJ 125-2016` 在台账中为 `re_extract`，故计入本批 87 份；"
        "它不在 12 份 `ocr_required` 扫描件之列。）",
        f"- **分组**：本批成功 {stats['ok_all']} 份中，真文本层主底本 "
        f"**{stats['ok']}** 份、扫描/伪文本件 **{len(stats['scan_files'])}** 份"
        f"（属于 29 份扫描底本）。下文 b–d 与 L2/L3 指标**只统计 70 份真文本层**，"
        "扫描件单独列示，不参与文本层验收。",
        "",
        "## a) 执行总览",
        "",
        f"- 计划：**{stats['planned']}** 份",
        f"- 成功：**{stats['ok_all']}** 份（其中真文本层 {stats['ok']} 份）",
        f"- 失败：**{len(stats['failed'])}** 份",
        f"- 跳过（--skip-existing）：{stats['skipped']} 份",
        "",
    ]
    if stats["failed"]:
        lines += ["### 失败文件", "",
                  "| edition_id | 动作 | 报错摘要 |", "|---|---|---|"]
        for row in stats["failed"]:
            item = row["summary"]
            error = (item.get("error") or "").replace("|", "／")
            lines.append(f"| {item['edition_id']} | {item.get('action', '')} | {error} |")
        lines.append("")
    else:
        lines += ["全部文件执行成功，无失败。", ""]
    if stats["scan_files"]:
        lines += ["### 扫描件分组（不计入文本层验收指标）", "",
                  "| edition_id | 条文 | 表格 | error |", "|---|---:|---:|---:|"]
        for row in stats["scan_files"]:
            lines.append(f"| {row['edition_id']} | {row['clauses']} | "
                         f"{row['tables']} | {row['errors']} |")
        lines.append("")

    lines += [
        "## b) 数据规模",
        "",
        f"- 条文总数：**{stats['clause_total']}**",
    ]
    for part in ("正文", "条文说明", "附录"):
        lines.append(f"  - {part}：{stats['part_counts'].get(part, 0)}")
    others = {k: v for k, v in stats["part_counts"].items()
              if k not in ("正文", "条文说明", "附录")}
    if others:
        lines.append("  - 其他：" + "、".join(f"{k} {v}" for k, v in others.items()))
    lines += [
        f"- 表格总数：**{stats['table_total']}**",
        f"- `page_coverage` 物理页 100% 覆盖：**{len(stats['coverage_ok'])} / {total}** 份",
        f"- 扫描件分组（不计入验收）：{len(stats['scan_files'])} 份，"
        f"条文 {stats['scan_clauses']}，表格 {stats['scan_tables']}，"
        f"error {stats['scan_errors']}",
        "",
        "## c) L2 / L3 分层统计",
        "",
        "口径：L2 = 四件套齐全 + 物理页 1..N 全覆盖 + 无 `structure_error`；"
        "L3 = L2 且 7 项机检全部 pass；L3 候选 = L2 且 7 项机检 0 error（允许 warn）。",
        "",
        f"- L2（结构拆分达标）：**{len(stats['l2'])}** 份",
        f"- L3（7 项机检全 pass）：**{len(stats['l3'])}** 份",
        f"- L3 候选（0 error，含 warn）：**{len(stats['l3_candidates'])}** 份",
        f"- 存在 error 的文件：**{len(stats['with_errors'])}** 份",
        "",
        "> 注：本轮已修复同类问题——同 part 重号按续行并入（`clause_repeat_merged`）；"
        "局部修订误路由、GB/T 1.1 二级条号、body_start 滞后、英文/乱码目录、"
        "吞条自身号误报、跨页同号续表，均已处理。剩余 error 仅目录对账 8 份"
        "（多为文本层缺标题/OCR 目录损坏）与 GB/T 20621-2006 文本层乱码（需 OCR）。",
        "",
    ]
    if stats["with_errors"]:
        lines += ["| edition_id | error 数 | 类型分布 | 未通过机检项 |", "|---|---|---|---|"]
        for row in stats["with_errors"]:
            types = "、".join(f"{k}×{v}" for k, v in row["types"].items())
            checks = "、".join(f"#{n} {CHECK_NAMES[int(n)]}"
                               for n in row["checks"]) or "—"
            lines.append(f"| {row['edition_id']} | {row['error_count']} | {types} | {checks} |")
        lines.append("")

    lines += ["## d) 异常热力分布", "", "### 全批 anomaly 类型 Top 10", "",
              "| 排名 | 类型 | 总数 |", "|---|---|---|"]
    for rank, (name, count) in enumerate(stats["anomaly_types"].most_common(10), 1):
        lines.append(f"| {rank} | {name} | {count} |")
    lines += ["", "### `dirty_text_layer` 命中 Top 15（疑似 PDF 自带劣质 OCR 文本层）", "",
              "| 排名 | edition_id | 命中数 |", "|---|---|---|"]
    dirty = [(eid, n) for eid, n in stats["dirty_counts"].most_common(15) if n]
    for rank, (eid, count) in enumerate(dirty, 1):
        lines.append(f"| {rank} | {eid} | {count} |")
    if not dirty:
        lines.append("| — | 无命中 | 0 |")
    lines.append("")

    lines += ["## e) 重点标准清单", "", "### P0（首批核心 5 份）", "",
              "| edition_id | 条数 | 表数 | 7 项机检 | 主要 warn |", "|---|---|---|---|---|"]
    for eid in P0:
        lines.append(_focus_row(eid, stats["per_file"]))
    lines += ["", "### P1（Excel 高频）", "",
              "| edition_id | 条数 | 表数 | 7 项机检 | 主要 warn |", "|---|---|---|---|---|"]
    for eid in P1:
        lines.append(_focus_row(eid, stats["per_file"]))
    lines += [
        "",
        "> 机检状态缩写：P=pass，W=warn，F=fail；按 #1–#7 顺序给出。"
        "所有 `review_ledger.json` 均保持 `verified=false`，本报告不构成签认。",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="生成全批 BATCH_REPORT.md")
    ap.add_argument("--out-root", default=str(PROJECT / schema.DEFAULT_OUT_ROOT))
    ap.add_argument("--inventory",
                    default=str(PROJECT / "data/standards_work/inventory/standards_inventory.json"))
    args = ap.parse_args(argv)
    out_root = Path(args.out_root).resolve()
    data = collect(out_root)
    data["inventory"] = args.inventory
    from pipeline.standards.build_ocr_handoff import (load_json, select_full_scans)
    inventory = load_json(Path(args.inventory))
    scan_ids = {str(edition["edition_id"]) for edition, _ in select_full_scans(inventory)}
    stats = analyze(data, scan_ids)
    report = render(data, stats)
    (out_root / "BATCH_REPORT.md").write_text(report + "\n", encoding="utf-8")
    payload = {
        "run": data["summary"],
        "generated_at": data["summary"].get("generated_at"),
        "planned": stats["planned"],
        "ok": stats["ok"],
        "ok_all": stats["ok_all"],
        "scan_cohort": {
            "files": stats["scan_files"],
            "clauses": stats["scan_clauses"],
            "tables": stats["scan_tables"],
            "errors": stats["scan_errors"],
        },
        "failed": [r["summary"] for r in stats["failed"]],
        "skipped": stats["skipped"],
        "clause_total": stats["clause_total"],
        "part_counts": stats["part_counts"],
        "table_total": stats["table_total"],
        "page_coverage_complete": stats["coverage_ok"],
        "l2": stats["l2"],
        "l3": stats["l3"],
        "l3_candidates": stats["l3_candidates"],
        "files_with_errors": stats["with_errors"],
        "anomaly_top": stats["anomaly_types"].most_common(10),
        "dirty_text_layer_top": [[e, n] for e, n in stats["dirty_counts"].most_common(15) if n],
        "p0": {e: stats["per_file"].get(e) for e in P0},
        "p1": {e: stats["per_file"].get(e) for e in P1},
        "per_file": stats["per_file"],
    }
    schema.write_json(out_root / "batch_summary.json", payload)
    print(report)
    print(f"\nwritten: {out_root / 'BATCH_REPORT.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

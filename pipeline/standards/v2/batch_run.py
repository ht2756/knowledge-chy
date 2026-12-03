#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""阶段 C/D/E 批跑入口：按台账把全部文本层主底本跑一遍 v2 拆分 + 机检。

清单完全由 ``standards_inventory.json`` 驱动：只取
``editions[].files[]`` 中 ``role == "primary_master"`` 且
``action != "ocr_required"`` 的文件，逐份调用
``extract_document(..., inventory=...)`` 与 ``check_and_write(...)``。

用法::

    python3 -m pipeline.standards.v2.batch_run
    python3 -m pipeline.standards.v2.batch_run --skip-existing --workers 4
    python3 -m pipeline.standards.v2.batch_run --only DB11_T_637 --force

单份文件抛异常时记录完整 traceback 后继续，最终写
``<out-root>/batch_summary.json``；退出码 1 表示有文件失败。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from pipeline.standards.v2 import schema
from pipeline.standards.v2.check import check_and_write
from pipeline.standards.v2.extract import extract_document

PROJECT = Path(__file__).resolve().parents[3]
DEFAULT_INVENTORY = "data/standards_work/inventory/standards_inventory.json"
SUMMARY_FILE = "batch_summary.json"

TARGET_ROLE = "primary_master"
OCR_ACTION = "ocr_required"


@dataclass(frozen=True)
class BatchItem:
    """一份待跑文件：版次 + 文件层信息。"""

    edition_id: str
    file_path: str
    file_sha256: str = ""
    action: str = ""
    page_count: int | None = None

    @property
    def slug(self) -> str:
        return schema.edition_slug(self.edition_id)


@dataclass
class ItemResult:
    edition_id: str
    slug: str
    file_path: str
    action: str
    status: str = "pending"  # ok / skipped / failed
    doc_type: str | None = None
    page_count: int | None = None
    clauses: int = 0
    tables: int = 0
    errors: int = 0
    warnings: int = 0
    check_status: dict[str, str] = field(default_factory=dict)
    seconds: float = 0.0
    error: str | None = None
    traceback: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "edition_id": self.edition_id,
            "slug": self.slug,
            "file_path": self.file_path,
            "action": self.action,
            "status": self.status,
            "doc_type": self.doc_type,
            "page_count": self.page_count,
            "clauses": self.clauses,
            "tables": self.tables,
            "errors": self.errors,
            "warnings": self.warnings,
            "check_status": self.check_status,
            "seconds": round(self.seconds, 2),
            "error": self.error,
            "traceback": self.traceback,
        }


# ---------------------------------------------------------------------------
# 清单筛选
# ---------------------------------------------------------------------------
def load_inventory(path: str | Path) -> dict[str, Any]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("editions"), list):
        raise ValueError(f"inventory 缺少 editions 列表：{path}")
    return payload


def select_items(payload: dict[str, Any], *, only: Iterable[str] = ()) -> list[BatchItem]:
    """从台账挑出文本层主底本。

    - ``role == primary_master`` 且 ``action != ocr_required``；
    - ``--only`` 为版次号片段，任一命中即保留（片段比较不区分大小写）；
    - 同一 ``edition_id`` 只保留第一份合格文件，避免重复覆盖同一目录。
    """
    needles = [str(n).strip().lower() for n in only if str(n).strip()]
    items: list[BatchItem] = []
    seen: set[str] = set()
    for edition in payload.get("editions") or []:
        edition_id = str(edition.get("edition_id") or "").strip()
        if not edition_id:
            continue
        if needles and not any(n in edition_id.lower() for n in needles):
            continue
        chosen: dict[str, Any] | None = None
        for entry in edition.get("files") or []:
            if entry.get("role") != TARGET_ROLE:
                continue
            if entry.get("action") == OCR_ACTION:
                continue
            if not entry.get("file_path"):
                continue
            chosen = entry
            break
        if chosen is None or edition_id in seen:
            continue
        seen.add(edition_id)
        items.append(BatchItem(
            edition_id=edition_id,
            file_path=str(chosen["file_path"]),
            file_sha256=str(chosen.get("file_sha256") or ""),
            action=str(chosen.get("action") or ""),
            page_count=chosen.get("page_count"),
        ))
    items.sort(key=lambda item: item.edition_id.lower())
    return items


def is_complete(out_dir: Path) -> bool:
    """断点续跑判据：四件套齐全且已有机检报告。"""
    if not out_dir.is_dir():
        return False
    if not all((out_dir / name).exists() for name in schema.OUTPUT_FILES):
        return False
    return (out_dir.parent / schema.CHECK_REPORT_DIR / f"{out_dir.name}.md").exists()


# ---------------------------------------------------------------------------
# 单份执行
# ---------------------------------------------------------------------------
def run_one(item: BatchItem, out_root: Path, inventory_path: Path,
            *, force: bool = False) -> ItemResult:
    result = ItemResult(edition_id=item.edition_id, slug=item.slug,
                        file_path=item.file_path, action=item.action)
    started = time.time()
    try:
        pdf = Path(item.file_path)
        if not pdf.is_absolute():
            pdf = PROJECT / pdf
        if not pdf.exists():
            raise FileNotFoundError(f"PDF 不存在：{pdf}")
        payload, out_dir = extract_document(
            pdf, item.edition_id, out_root=out_root, inventory=inventory_path,
            force=force)
        checked = check_and_write(Path(out_dir), out_root)
        metadata = payload["elements"]["metadata"]
        queue = checked.get("queue_written") or {}
        result.status = "ok"
        result.doc_type = payload["doc_type"]
        result.page_count = metadata.get("page_count")
        result.clauses = len(payload["elements"].get("clauses") or [])
        result.tables = len(payload["elements"].get("tables") or [])
        result.errors = sum(1 for it in queue.get("items") or []
                            if it.get("severity") == schema.SEVERITY_ERROR)
        result.warnings = sum(1 for it in queue.get("items") or []
                              if it.get("severity") == schema.SEVERITY_WARN)
        result.check_status = {
            str(number): check.get("status", "")
            for number, check in (checked.get("checks") or {}).items()
        }
    except Exception as exc:  # noqa: BLE001 —— 单份失败不得中断批跑
        result.status = "failed"
        result.error = f"{type(exc).__name__}: {exc}"
        result.traceback = traceback.format_exc()
    result.seconds = time.time() - started
    return result


def _run_one_star(args: tuple[BatchItem, str, str, bool]) -> ItemResult:
    item, out_root, inventory_path, force = args
    return run_one(item, Path(out_root), Path(inventory_path), force=force)


# ---------------------------------------------------------------------------
# 批跑
# ---------------------------------------------------------------------------
def run_batch(items: list[BatchItem], *, out_root: str | Path,
              inventory: str | Path, skip_existing: bool = False,
              force: bool = False, workers: int = 1,
              log=print) -> dict[str, Any]:
    out_root = Path(out_root).resolve()
    inventory_path = Path(inventory).resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    results: list[ItemResult] = []
    pending: list[BatchItem] = []
    for item in items:
        if skip_existing and not force and is_complete(out_root / item.slug):
            results.append(ItemResult(
                edition_id=item.edition_id, slug=item.slug,
                file_path=item.file_path, action=item.action, status="skipped"))
            log(f"[skip] {item.edition_id}")
        else:
            pending.append(item)

    total = len(pending)
    done = 0
    if workers > 1 and total > 1:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(_run_one_star, (item, str(out_root),
                                            str(inventory_path), force)): item
                for item in pending
            }
            for future in as_completed(futures):
                done += 1
                results.append(_report(future.result(), done, total, log))
    else:
        for item in pending:
            done += 1
            result = run_one(item, out_root, inventory_path, force=force)
            results.append(_report(result, done, total, log))

    results.sort(key=lambda r: r.edition_id.lower())
    summary = build_summary(items, results, out_root=out_root,
                            inventory=inventory)
    (out_root / SUMMARY_FILE).write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


def _report(result: ItemResult, done: int, total: int, log) -> ItemResult:
    if result.status == "failed":
        log(f"[{done}/{total}] FAIL {result.edition_id}  {result.error}")
    else:
        log(f"[{done}/{total}] ok   {result.edition_id}  "
            f"clauses={result.clauses} tables={result.tables} "
            f"err={result.errors} warn={result.warnings} "
            f"{result.seconds:.1f}s")
    return result


def build_summary(selected: list[BatchItem], results: list[ItemResult], *,
                  out_root: Path, inventory: str | Path) -> dict[str, Any]:
    ok = [r for r in results if r.status == "ok"]
    failed = [r for r in results if r.status == "failed"]
    skipped = [r for r in results if r.status == "skipped"]
    try:
        from pipeline.standards.build_ocr_handoff import (load_json,
                                                          select_full_scans)
        scan_ids = {str(edition["edition_id"])
                    for edition, _ in select_full_scans(load_json(Path(inventory)))}
    except Exception:  # noqa: BLE001 —— 汇总不应因台账口径失败
        scan_ids = set()
    items = []
    for result in results:
        row = result.to_dict()
        row["cohort"] = "scan" if result.edition_id in scan_ids else "text_layer"
        items.append(row)
    text_items = [row for row in items if row["cohort"] == "text_layer"]
    scan_items = [row for row in items if row["cohort"] == "scan"]
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "inventory": str(inventory),
        "out_root": str(out_root),
        "planned": len(selected),
        "processed": len(ok) + len(failed),
        "ok": len(ok),
        "failed": len(failed),
        "skipped": len(skipped),
        "cohorts": {
            "text_layer": {"files": len(text_items),
                           "errors": sum(row["errors"] for row in text_items)},
            "scan": {"files": len(scan_items),
                     "errors": sum(row["errors"] for row in scan_items)},
        },
        "items": items,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="v2 全库文本层主底本批跑")
    ap.add_argument("--inventory", default=str(PROJECT / DEFAULT_INVENTORY))
    ap.add_argument("--out-root", default=str(PROJECT / schema.DEFAULT_OUT_ROOT))
    ap.add_argument("--skip-existing", action="store_true",
                    help="四件套与机检报告齐全的文件跳过（断点续跑）")
    ap.add_argument("--force", action="store_true", help="覆盖已有输出")
    ap.add_argument("--only", action="append", default=[],
                    help="只跑 edition_id 含该片段的文件，可重复")
    ap.add_argument("--workers", type=int, default=1, help="并发进程数")
    args = ap.parse_args(argv)

    payload = load_inventory(args.inventory)
    items = select_items(payload, only=args.only)
    if not items:
        print("没有匹配的文本层主底本", file=sys.stderr)
        return 2
    print(f"计划 {len(items)} 份（inventory={args.inventory}）")
    summary = run_batch(items, out_root=args.out_root,
                        inventory=args.inventory,
                        skip_existing=args.skip_existing, force=args.force,
                        workers=max(1, args.workers))
    print(f"完成：ok={summary['ok']} failed={summary['failed']} "
          f"skipped={summary['skipped']} → {Path(args.out_root) / SUMMARY_FILE}")
    return 1 if summary["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())

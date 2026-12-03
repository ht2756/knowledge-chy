#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建外部 OCR / 版面解析团队移交包。

只读台账与 elements_v2，只写 ``data/standards_work/ocr_handoff_pack/`` 与
``data/standards_work/`` 下的两个 zip，不触碰 pdfs / elements / elements_v2。

用法::

    python3 -m pipeline.standards.build_ocr_handoff --force
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import shutil
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

from pipeline.standards.v2 import schema

PROJECT = Path(__file__).resolve().parents[2]
INVENTORY = PROJECT / "data/standards_work/inventory/standards_inventory.json"
ELEMENTS_V2 = PROJECT / "data/standards_work/elements_v2"
PACK = PROJECT / "data/standards_work/ocr_handoff_pack"
URGENT_ZIP = PROJECT / "data/standards_work/ocr_pack_batch1_urgent.zip"
FULL_ZIP = PROJECT / "data/standards_work/ocr_pack_full.zip"

BATCH1 = "batch1_p0_p1_top5"
BATCH2 = "batch2_mid_10"
BATCH3 = "batch3_low_14_and_revisions_2"
BATCH4 = "batch4_dirty_pages_only_15"

URGENT_DIRTY = {"GB 55021-2021", "GB 50204-2015", "GB/T 50784-2013", "GB 50550-2010"}
FIELDS = ["batch", "priority", "edition_id", "slug", "name_zh", "scope",
          "pages_to_ocr", "page_count", "excel_reference_count",
          "rel_pdf_path", "source_pdf_sha256", "file_size", "doc_kind"]

README = """# 外部 OCR / 版面解析移交执行规范

## 移交包概览

- 适用对象：建筑工程安全鉴定国家 / 行业 / 地方标准 PDF。
- 本包共 4 批：
  - `batch1_p0_p1_top5/`：核心 5 份整本扫描件（1,221 页），优先交付；
  - `batch2_mid_10/`：中频 10 份整本扫描件（938 页）；
  - `batch3_low_14_and_revisions_2/`：低频 14 份整本扫描件（1,604 页）+ 2 份局部修订扫描件（577 页）；
  - `batch4_dirty_pages_only_15/`：15 份自带脏文本层 PDF，**只跑** `manifest.json` 中 `pages_to_ocr` 指定的 406 个物理页。
- 机器清单：`manifest.json`；人工清单：`manifest.csv`；紧急版：`manifest_urgent.json/.csv`。
- 优先级：`P0_urgent`（batch4 中 4 份高频脏页，80 页）> `P0`（batch1）> `P1`（batch2）> `P2`（batch3）> `P3`（batch4 其余）。

---

## 1. 任务定位与交付优先级

- 本批为建筑工程安全鉴定国家/行业/地方标准 PDF，对条文号、比较符号（≥ ≤ > < ±）、小数点、等级代号（au/bu/cu/du、Asu/Bsu/Csu/Dsu、A/B/C/D）、表格结构与物理页码准确性要求极高。
- 推荐工具：MinerU（Magic-PDF）/ PaddleOCR PP-StructureV2-V3 / RapidOCR + RapidTable / 高精度多模态视觉模型（如 Qwen2.5-VL / Gemini / GPT-4o）；严禁使用纯 Tesseract 输出无表格结构的散乱文本。
- 分批回传顺序：优先跑完 `batch1_p0_p1_top5/`（5 份，1,221 页）+ `batch4` 高频 4 份的 80 个脏页并先行回传，随后再跑 `batch2`、`batch3` 和 `batch4` 剩余脏页。
- 重要提醒：`batch4_dirty_pages_only_15/` 严禁跑整本，只须按 `manifest.json` 中 `pages_to_ocr` 指定的物理页码（1-based，封面算第 1 页）执行 OCR。

## 2. 物理页锚定与原件绑定（红线，违反即退回）

- 严禁拆改、重排或重新导出原 PDF；每份输出必须原样回填 `manifest.json` 里的 `edition_id`、`slug`、`source_pdf_sha256`、`page_count`。
- 所有页码必须使用 PDF 物理页码（1-based，封面为第 1 页），不得用印刷书页码替代（印刷页码可作为可选字段 `book_page` 另存）。
- 遇到双页合扫页面，仍须绑定原 PDF 物理页号，并在块级标注 `side: "left" | "right"`。

## 3. 标准交付目录与 JSON 格式（按页落盘，供我方 v2 管线直接回灌）

- 每份标准输出到 `ocr_results/<slug>/pages.json`（如使用 MinerU/Paddle，可同时附带原始产物目录 `ocr_results/<slug>/raw/` 备查）。
- `pages.json` 结构示例：

```json
{
  "edition_id": "GB 50023-2009",
  "slug": "GB_50023-2009",
  "source_pdf_sha256": "<与manifest一致的64位hex>",
  "page_count": 218,
  "scope": "full_pdf",
  "ocr_engine": "MinerU-x.y / PP-StructureV3 / Qwen2.5-VL",
  "dpi": 300,
  "coord_unit": "px_300dpi 或 pdf_pt",
  "pages": [
    {
      "physical_page": 13,
      "width": 595.0,
      "height": 842.0,
      "markdown": "整页按阅读顺序排好的纯净 Markdown（含表格与公式）",
      "blocks": [
        {
          "type": "heading | text | table | formula | footnote | header | footer",
          "bbox": [0, 0, 0, 0],
          "text": "该块原文（text/heading/footnote 必填）",
          "table_html": "<table>...</table>（table 块强烈建议提供，保留 rowspan/colspan）",
          "table_markdown": "| 列1 | 列2 |...（table 块必填）",
          "confidence": 0.98
        }
      ]
    }
  ]
}
```

- 若使用视觉模型无法输出 `bbox`，填 `null`，不得伪造坐标。

## 4. 版面与表格专项要求（核心验收点）

- 表格必须结构化还原，不得拆成无分隔散文本；必须保留合并表头（`table_html` 保留 `colspan`/`rowspan`）、计量单位（mm、MPa、% 等）和紧随表后的表注（注：1...）。跨页续表（续表 X.X.X）在各自物理页照实输出，由我方管线按表号合并。
- 页眉标准号、页脚页码与斜向水印须标注为 `header`/`footer` 或剔除出正文 `markdown`，不要插进条文句子中间。
- 严禁摘要或改写原文，一字不改照实转写；公式尽量转 LaTeX（如 <= H/250），上下标（如 C_su、f_{cu,k}）保持准确。

## 5. 高危易错字符专项质检（交付前必查）

- 条文号严禁把 0/5/1 误识为 o/O/S/s/$/I/l（如 1.0.2 不得成 1.o.2，5.2.1 不得成 s$.2.1）。
- 比较符与公差严禁乱码（≥ 不得成 ~/诊/娑/多/;;，± 不得成 士/土，°C 不得成 飞）。
- 评级代号区分大小写（au/bu/cu/du vs Au/Bu/Cu/Du vs Asu/Bsu/Csu/Dsu，A/B/C/D 级不得漏字母或误识成 33级）。

## 6. 交付验收门槛

- 交付页码 100% 覆盖 `manifest.json` 指定范围，缺页数 = 0；
- 抽检关键章节（如 `JGJ 125-2016` 第 6.1–6.2 节、`GB 50023-2009` 表 5.2.1、`GB 50292-2015` 第 3.2/5.2 章、`GB 55021-2021` 附录 A/B 性能表）：正文字符准确率 >= 99%，关键数值/比较符/等级代号 0 系统性乱码，表格全部保留行列结构。
"""


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def edition_map(inventory: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(e.get("edition_id")): e for e in inventory.get("editions") or []}


def select_full_scans(inventory: dict[str, Any]) -> list[tuple[dict, dict]]:
    rows: list[tuple[dict, dict]] = []
    for edition in inventory.get("editions") or []:
        for entry in edition.get("files") or []:
            if entry.get("role") != "primary_master":
                continue
            page_count = entry.get("page_count") or 0
            low = (entry.get("text_layer_low_pages") or 0) > page_count / 2
            if (entry.get("action") == "ocr_required"
                    or (entry.get("text_layer_avg_chars") or 0) < 100 or low):
                rows.append((edition, entry))
    rows.sort(key=lambda row: (
        -(row[0].get("excel_reference_count") or 0),
        -(row[1].get("page_count") or 0),
        str(row[0].get("edition_id"))))
    return rows


def select_revisions(inventory: dict[str, Any]) -> list[tuple[dict, dict]]:
    return [(edition, entry)
            for edition in inventory.get("editions") or []
            for entry in edition.get("files") or []
            if entry.get("role") == "partial_revision"]


def dirty_pages(slug: str) -> tuple[list[int], int]:
    queue = load_json(ELEMENTS_V2 / slug / "anomaly_queue.json")
    items = [i for i in queue.get("items") or []
             if i.get("type") == schema.ANOM_DIRTY_TEXT_LAYER]
    pages = sorted({i["page"] for i in items if isinstance(i.get("page"), int)})
    return pages, len(items)


def select_dirty(scan_ids: set[str], inventory: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for edition in inventory.get("editions") or []:
        edition_id = str(edition.get("edition_id"))
        if edition_id in scan_ids:
            continue
        if not any(f.get("role") == "primary_master" for f in edition.get("files") or []):
            continue
        slug = schema.edition_slug(edition_id)
        if not (ELEMENTS_V2 / slug / "anomaly_queue.json").exists():
            continue
        pages, hits = dirty_pages(slug)
        if hits < 10:
            continue
        for entry in edition["files"]:
            if entry.get("role") == "primary_master":
                rows.append({"edition": edition, "entry": entry,
                             "slug": slug, "pages": pages, "hits": hits})
                break
    rows.sort(key=lambda r: (-len(r["pages"]), -r["hits"], r["edition"]["edition_id"]))
    return rows[:15]


def task_common(batch: str, priority: str, edition: dict, entry: dict, slug: str,
                *, scope: str, pages: list[int] | None, kind: str) -> dict[str, Any]:
    return {
        "batch": batch,
        "priority": priority,
        "edition_id": edition["edition_id"],
        "slug": slug,
        "name_zh": edition.get("name_zh") or "",
        "scope": scope,
        "pages_to_ocr": pages,
        "page_count": entry.get("page_count"),
        "excel_reference_count": edition.get("excel_reference_count") or 0,
        "rel_pdf_path": f"{batch}/{Path(entry['file_path']).name}",
        "source_pdf_sha256": entry.get("file_sha256"),
        "file_size": entry.get("file_size"),
        "doc_kind": kind,
    }


def build_tasks(inventory: dict[str, Any]) -> list[dict[str, Any]]:
    scans = select_full_scans(inventory)
    if len(scans) != 29:
        raise SystemExit(f"整本扫描主底本应为 29 份，实际 {len(scans)}")
    total = sum(e.get("page_count") or 0 for _, e in scans)
    if total != 3763:
        raise SystemExit(f"整本扫描总页数应为 3763，实际 {total}")
    if [e["edition_id"] for e, _ in scans[:5]] != [
            "GB 50023-2009", "JGJ 125-2016", "GB 50292-2015",
            "GB/T 50344-2019", "GB 50010-2010"]:
        raise SystemExit("Top5 顺序与约定不符")

    tasks: list[dict[str, Any]] = []
    for index, (edition, entry) in enumerate(scans):
        if index < 5:
            batch, priority = BATCH1, "P0"
        elif index < 15:
            batch, priority = BATCH2, "P1"
        else:
            batch, priority = BATCH3, "P2"
        tasks.append(task_common(batch, priority, edition, entry,
                                 schema.edition_slug(edition["edition_id"]),
                                 scope="full_pdf", pages=None, kind="full_scan"))

    revisions = select_revisions(inventory)
    if len(revisions) != 2 or sum(e.get("page_count") or 0 for _, e in revisions) != 577:
        raise SystemExit("局部修订应为 2 份、577 页")
    for edition, entry in revisions:
        year = "2024" if "2024" in entry["file_name"] else "2016"
        slug = f"{schema.edition_slug(edition['edition_id'])}_rev{year}"
        tasks.append(task_common(BATCH3, "P2", edition, entry, slug,
                                 scope="full_pdf", pages=None, kind="partial_revision"))

    scan_ids = {e["edition_id"] for e, _ in scans}
    dirty = select_dirty(scan_ids, inventory)
    if len(dirty) != 15 or sum(len(r["pages"]) for r in dirty) != 406:
        raise SystemExit(f"脏页文件应为 15 份、406 页，实际 {len(dirty)} / "
                         f"{sum(len(r['pages']) for r in dirty)}")
    for row in dirty:
        edition_id = row["edition"]["edition_id"]
        priority = "P0_urgent" if edition_id in URGENT_DIRTY else "P3"
        tasks.append(task_common(BATCH4, priority, row["edition"], row["entry"],
                                 row["slug"], scope="pages_only",
                                 pages=row["pages"], kind="dirty_pages"))
    return tasks


def write_manifest(path: Path, tasks: list[dict[str, Any]], totals: dict[str, Any]) -> None:
    payload = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "source_inventory": str(INVENTORY.relative_to(PROJECT)),
        "pack_root": str(PACK.relative_to(PROJECT)),
        "priority_scheme": {
            "P0_urgent": "batch4 中 4 份高频脏页，优先回传",
            "P0": "batch1 核心 5 份整本",
            "P1": "batch2 中频 10 份整本",
            "P2": "batch3 低频 14 份 + 2 份局部修订",
            "P3": "batch4 其余脏页",
        },
        "totals": totals,
        "tasks": tasks,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")


def write_csv(path: Path, tasks: list[dict[str, Any]]) -> None:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=FIELDS, extrasaction="ignore")
    writer.writeheader()
    for task in tasks:
        row = dict(task)
        row["pages_to_ocr"] = "" if task["pages_to_ocr"] is None else (
            " ".join(str(p) for p in task["pages_to_ocr"]))
        writer.writerow(row)
    path.write_text(buffer.getvalue(), encoding="utf-8-sig")


def build(force: bool) -> None:
    if PACK.exists():
        if not force:
            raise SystemExit(f"pack 已存在：{PACK}（用 --force 重建）")
        shutil.rmtree(PACK)
    inventory = load_json(INVENTORY)
    tasks = build_tasks(inventory)
    PACK.mkdir(parents=True)

    # 拷贝并逐文件复算 SHA-256
    for task in tasks:
        entry = next(f for e in inventory["editions"]
                     if e["edition_id"] == task["edition_id"]
                     for f in e.get("files") or []
                     if f.get("file_sha256") == task["source_pdf_sha256"]
                     and f.get("role") in ("primary_master", "partial_revision"))
        source = PROJECT / entry["file_path"]
        target = PACK / task["rel_pdf_path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        actual = sha256(target)
        if actual != task["source_pdf_sha256"]:
            raise SystemExit(f"SHA-256 不一致：{target} {actual}")

    totals = {
        "tasks": len(tasks),
        "pdfs": len(tasks),
        "full_scan": {"files": 29, "pages": 3763},
        "partial_revision": {"files": 2, "pages": 577},
        "dirty_pages": {"files": 15, "pages": 406},
        "batch1": {"files": 5, "pages": 1221},
        "batch2": {"files": 10, "pages": 938},
        "batch3": {"files": 16, "pages": 2181},
        "batch4": {"files": 15, "pages_to_ocr": 406},
    }
    write_manifest(PACK / "manifest.json", tasks, totals)
    write_csv(PACK / "manifest.csv", tasks)
    (PACK / "README_OCR_REQUIREMENTS.md").write_text(README, encoding="utf-8")

    urgent = [t for t in tasks
              if t["batch"] == BATCH1 or t["priority"] == "P0_urgent"]
    write_manifest(PACK / "manifest_urgent.json", urgent,
                   {"tasks": len(urgent), "pages": 1221 + 80})
    write_csv(PACK / "manifest_urgent.csv", urgent)

    write_zip_full(tasks)
    write_zip_urgent(urgent)
    report(tasks)


def write_zip_full(tasks: list[dict[str, Any]]) -> None:
    if FULL_ZIP.exists():
        FULL_ZIP.unlink()
    with zipfile.ZipFile(FULL_ZIP, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
        for path in sorted(PACK.rglob("*")):
            if path.is_file():
                arc = Path("ocr_handoff_pack") / path.relative_to(PACK)
                zf.write(path, arc.as_posix(),
                         compress_type=(zipfile.ZIP_STORED
                                        if path.suffix.lower() == ".pdf"
                                        else zipfile.ZIP_DEFLATED))


def write_zip_urgent(tasks: list[dict[str, Any]]) -> None:
    if URGENT_ZIP.exists():
        URGENT_ZIP.unlink()
    files = [PACK / "README_OCR_REQUIREMENTS.md",
             PACK / "manifest_urgent.json", PACK / "manifest_urgent.csv"]
    files += [PACK / t["rel_pdf_path"] for t in tasks]
    with zipfile.ZipFile(URGENT_ZIP, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
        for path in files:
            zf.write(path, path.relative_to(PACK).as_posix(),
                     compress_type=(zipfile.ZIP_STORED
                                    if path.suffix.lower() == ".pdf"
                                    else zipfile.ZIP_DEFLATED))


def report(tasks: list[dict[str, Any]]) -> None:
    print(f"pack: {PACK}")
    for batch in (BATCH1, BATCH2, BATCH3, BATCH4):
        rows = [t for t in tasks if t["batch"] == batch]
        pages = sum((t["page_count"] or 0) if t["scope"] == "full_pdf"
                    else len(t["pages_to_ocr"] or []) for t in rows)
        size = sum(t["file_size"] or 0 for t in rows)
        print(f"  {batch}: {len(rows)} 份, {pages} 页, {size / 1024 / 1024:.1f} MB")
    print(f"  total: {len(tasks)} 份, "
          f"{sum(t['file_size'] or 0 for t in tasks) / 1024 / 1024:.1f} MB")
    print(f"  {FULL_ZIP}: {FULL_ZIP.stat().st_size / 1024 / 1024:.1f} MB "
          f"sha256={sha256(FULL_ZIP)}")
    print(f"  {URGENT_ZIP}: {URGENT_ZIP.stat().st_size / 1024 / 1024:.1f} MB "
          f"sha256={sha256(URGENT_ZIP)}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="构建外部 OCR 移交包")
    ap.add_argument("--force", action="store_true", help="覆盖已存在的 pack 与 zip")
    args = ap.parse_args(argv)
    build(args.force)
    return 0


if __name__ == "__main__":
    sys.exit(main())

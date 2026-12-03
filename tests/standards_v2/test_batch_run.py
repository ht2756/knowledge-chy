from __future__ import annotations

import json
from pathlib import Path

from pipeline.standards.v2 import batch_run, schema


def _inventory(editions):
    return {"editions": editions}


def test_select_items_keeps_only_text_layer_primary_master():
    payload = _inventory([
        {"edition_id": "GB 55021-2021", "files": [
            {"role": "primary_master", "action": "reuse_and_audit",
             "file_path": "data/a.pdf", "page_count": 10},
            {"role": "alt_source", "action": "reuse_and_audit",
             "file_path": "data/b.pdf"},
        ]},
        {"edition_id": "JGJ 125-2016", "files": [
            {"role": "primary_master", "action": "ocr_required",
             "file_path": "data/scan.pdf"},
        ]},
        {"edition_id": "建村函〔2019〕200号", "files": [
            {"role": "primary_master", "action": "first_extract",
             "file_path": "data/g.pdf"},
        ]},
    ])
    items = batch_run.select_items(payload)
    assert [i.edition_id for i in items] == ["GB 55021-2021", "建村函〔2019〕200号"]
    assert items[0].file_path == "data/a.pdf"
    assert items[0].slug == "GB_55021-2021"


def test_select_items_only_filter_and_dedupe():
    payload = _inventory([
        {"edition_id": "DB11/T 637-2024", "files": [
            {"role": "primary_master", "action": "reuse_and_audit",
             "file_path": "data/x.pdf"},
            {"role": "primary_master", "action": "re_extract",
             "file_path": "data/y.pdf"},
        ]},
        {"edition_id": "DB11/637-2015", "files": [
            {"role": "primary_master", "action": "reuse_and_audit",
             "file_path": "data/z.pdf"},
        ]},
    ])
    # 同一版次只取第一份合格文件；结果按 edition_id 排序
    assert [i.file_path for i in batch_run.select_items(payload)] == [
        "data/z.pdf", "data/x.pdf"]
    only = batch_run.select_items(payload, only=["637-2015"])
    assert [i.edition_id for i in only] == ["DB11/637-2015"]
    assert batch_run.select_items(payload, only=["不存在"]) == []


def test_is_complete_requires_four_files_and_check_report(workdir):
    out_root = workdir / "elements_v2"
    item = batch_run.BatchItem(edition_id="GB 55021-2021",
                               file_path="data/a.pdf", action="reuse_and_audit")
    out_dir = out_root / item.slug
    out_dir.mkdir(parents=True)
    for name in schema.OUTPUT_FILES[:-1]:
        (out_dir / name).write_text("{}", encoding="utf-8")
    assert not batch_run.is_complete(out_dir)  # 缺第 4 件套
    (out_dir / schema.OUTPUT_FILES[-1]).write_text("{}", encoding="utf-8")
    assert not batch_run.is_complete(out_dir)  # 缺机检报告
    report_dir = out_root / schema.CHECK_REPORT_DIR
    report_dir.mkdir()
    (report_dir / f"{item.slug}.md").write_text("ok", encoding="utf-8")
    assert batch_run.is_complete(out_dir)


def test_run_batch_continues_after_failure_and_writes_summary(workdir, monkeypatch):
    for name in ("a.pdf", "b.pdf"):
        (workdir / name).write_bytes(b"%PDF-1.4 stub")
    items = [
        batch_run.BatchItem(edition_id="A-1", file_path=str(workdir / "a.pdf")),
        batch_run.BatchItem(edition_id="B-2", file_path=str(workdir / "b.pdf")),
    ]

    def fake_extract(pdf, edition_id, *, out_root, inventory, force=False):
        if edition_id == "A-1":
            raise RuntimeError("boom")
        out_dir = Path(out_root) / schema.edition_slug(edition_id)
        out_dir.mkdir(parents=True)
        return {"doc_type": "engineering_standard", "elements": {
            "metadata": {"page_count": 1}, "clauses": [], "tables": []}}, out_dir

    monkeypatch.setattr(batch_run, "extract_document", fake_extract)
    monkeypatch.setattr(batch_run, "check_and_write", lambda d, root: {
        "checks": {}, "queue_written": {"items": []}})

    summary = batch_run.run_batch(items, out_root=workdir / "out",
                                  inventory=workdir / "inv.json", workers=1,
                                  log=lambda *a, **k: None)
    assert summary["planned"] == 2
    assert summary["ok"] == 1 and summary["failed"] == 1
    failed = next(i for i in summary["items"] if i["status"] == "failed")
    assert failed["edition_id"] == "A-1"
    assert "RuntimeError: boom" in failed["error"]
    assert "Traceback" in failed["traceback"]
    written = json.loads((workdir / "out" / batch_run.SUMMARY_FILE).read_text("utf-8"))
    assert written["failed"] == 1

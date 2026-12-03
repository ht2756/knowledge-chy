from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import fitz
import pytest

from pipeline.standards.v2 import schema
from pipeline.standards.v2.check import check_and_write, check_edition
from pipeline.standards.v2.extract import extract_document


def test_three_page_extract_check_e2e(workdir, make_pdf):
    pdf = make_pdf("three_pages.pdf", [
        ["GB 55021-2021", "既有建筑鉴定与加固通用规范"],
        ["1 总则", "1.0.1 为保障既有建筑质量、安全，制定本规范。",
         "1. o. 2 既有建筑的检测、鉴定和加固必须执行本规范。",
         "1.0.3 既有建筑的鉴定与加固，应遵循先检测、鉴定，后加固设计、施工与验收的原则。"],
        ["2 基本规定", "2.0.1 既有建筑应定期进行安全性检查，并应依据检查结果，及时采取相应措施。"],
    ])
    result, out_dir = extract_document(pdf, "GB 55021-2021",
                                       out_root=workdir / "out")
    assert out_dir is not None and out_dir.is_dir()
    for filename in schema.OUTPUT_FILES:
        assert (out_dir / filename).exists(), filename

    coverage = json.loads((out_dir / schema.PAGE_COVERAGE_FILE).read_text("utf-8"))
    assert [p["page"] for p in coverage["pages"]] == [1, 2, 3]
    assert coverage["pages"][1]["clause_nos"] == ["1.0.1", "1.0.2", "1.0.3"]
    assert coverage["pages"][0]["role"] == schema.ROLE_COVER
    # 阶段 B 的 page_profile 双轨文本必须落盘
    assert coverage["page_profiles"]
    assert any("1. o. 2" in profile["clean_text"]
               for profile in coverage["page_profiles"])
    assert any(profile["raw_text"] for profile in coverage["page_profiles"])

    elements = json.loads((out_dir / schema.ELEMENTS_FILE).read_text("utf-8"))
    assert elements["metadata"]["extractor_version"] == schema.EXTRACTOR_VERSION
    assert {c["clause_no"] for c in elements["clauses"]} >= {
        "1.0.1", "1.0.2", "1.0.3", "2.0.1"}
    ledger = json.loads((out_dir / schema.REVIEW_LEDGER_FILE).read_text("utf-8"))
    assert ledger["verified_count"] == 0
    assert all(not clause["verified"] for clause in ledger["clauses"])

    checked = check_and_write(out_dir)
    assert checked["errors"] == 0
    assert checked["report_path"].exists()
    # 目录缺失与污染条号只告警，不阻断 L3 导航态
    assert checked["checks"][1]["status"] == "pass"
    assert checked["checks"][4]["status"] == "warn"


def test_extract_refuses_overwrite_without_force(workdir, make_pdf):
    pdf = make_pdf("twice.pdf", [["1 总则", "1.0.1 测试条文。"]])
    extract_document(pdf, "GB 55021-2021", out_root=workdir / "out")
    with pytest.raises(FileExistsError):
        extract_document(pdf, "GB 55021-2021", out_root=workdir / "out")
    _, out_dir = extract_document(pdf, "GB 55021-2021",
                                  out_root=workdir / "out", force=True)
    assert out_dir.exists()


def test_cli_extract_and_check(workdir, make_pdf, repo_root):
    pdf = make_pdf("cli.pdf", [
        ["GB 55021-2021", "既有建筑鉴定与加固通用规范"],
        ["1 总则", "1.0.1 为保障既有建筑质量、安全，制定本规范。",
         "1. o. 2 既有建筑的检测、鉴定和加固必须执行本规范。"],
        ["2 基本规定", "2.0.1 既有建筑应定期进行安全性检查。"],
    ])
    out_root = workdir / "cli_out"
    command = [sys.executable, "-m", "pipeline.standards.v2.extract",
               "--pdf", str(pdf), "--edition-id", "GB 55021-2021",
               "--out-root", str(out_root)]
    first = subprocess.run(command, cwd=str(repo_root), capture_output=True,
                           text=True, timeout=180)
    assert first.returncode == 0, first.stderr + first.stdout
    edition_dir = out_root / "GB_55021-2021"
    assert (edition_dir / schema.ELEMENTS_FILE).exists()

    check = subprocess.run(
        [sys.executable, "-m", "pipeline.standards.v2.check",
         "--dir", str(edition_dir)],
        cwd=str(repo_root), capture_output=True, text=True, timeout=180)
    assert check.returncode == 0, check.stderr + check.stdout
    assert (out_root / "_check" / "GB_55021-2021.md").exists()

    root_check = subprocess.run(
        [sys.executable, "-m", "pipeline.standards.v2.check",
         "--root", str(out_root)],
        cwd=str(repo_root), capture_output=True, text=True, timeout=180)
    assert root_check.returncode == 0, root_check.stderr + root_check.stdout

    again = subprocess.run(command, cwd=str(repo_root), capture_output=True,
                           text=True, timeout=180)
    assert again.returncode == 2
    assert "force" in (again.stderr + again.stdout)


def test_ocr_runs_from_repo_local_png(workdir):
    if shutil.which("tesseract") is None:
        pytest.skip("tesseract not installed")
    from pipeline.standards.v2.page_profile import TESSDATA, run_tesseract

    if not TESSDATA.exists():
        pytest.skip("tessdata not found")
    path = workdir / "ocr_source.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 200), "既有建筑 总则", fontname="china-s", fontsize=40)
    doc.save(str(path))
    doc.close()
    doc = fitz.open(str(path))
    png = workdir / "ocr_page.png"
    doc[0].get_pixmap(matrix=fitz.Matrix(300 / 72, 300 / 72), alpha=False).save(
        str(png))
    doc.close()
    assert png.exists()
    text = run_tesseract(png)
    assert text.strip()
    assert any("一" <= ch <= "鿿" for ch in text)

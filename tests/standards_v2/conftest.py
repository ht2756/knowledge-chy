"""v2 测试公共夹具：所有临时 PDF/PNG 都放在仓库内（tesseract 读不了 /tmp）。"""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import fitz
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture
def workdir() -> Path:
    base = REPO_ROOT / "data" / "standards_work" / "_pytest_tmp"
    base.mkdir(parents=True, exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix="case_", dir=base))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def make_pdf(workdir):
    """按行生成合成 PDF：pages = [[line, ...], ...]。"""

    def _make(name: str = "sample.pdf", pages=None, *, width: float = 595,
              height: float = 842, font: str = "china-s", size: float = 12,
              leading: float = 28, start_y: float = 90) -> Path:
        pages = pages or []
        path = workdir / name
        doc = fitz.open()
        for lines in pages:
            page = doc.new_page(width=width, height=height)
            y = start_y
            for line in lines:
                page.insert_text((72, y), line, fontname=font, fontsize=size)
                y += leading
        doc.save(str(path))
        doc.close()
        return path

    return _make

"""Real Browser E2E gate verification across all 3 Vue pages + FastAPI + Vite + report-worker."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from pypdf import PdfReader

REPO_ROOT = Path(__file__).resolve().parents[2]


def _resolve_artifact_dir() -> Path:
    env_dir = (os.environ.get("G3_ARTIFACT_DIR") or "").strip()
    if env_dir:
        p = Path(env_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p
    return Path(tempfile.mkdtemp(prefix="g3_e2e_artifacts_"))


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_http_ok(url: str, *, timeout_s: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_s
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            r = httpx.get(url, timeout=2.0)
            if r.status_code < 500:
                return
        except Exception as exc:
            last_err = exc
        time.sleep(0.3)
    raise AssertionError(f"Service {url} did not become ready in {timeout_s}s: {last_err}")


def _extract_pdf_text(pdf_path: Path) -> tuple[list[str], str]:
    reader = PdfReader(str(pdf_path))
    pages = [(p.extract_text() or "").strip() for p in reader.pages]
    return pages, "\n".join(pages)


def test_g3_browser_e2e_three_pages_and_pdf_retry() -> None:
    """Run real Chromium Playwright E2E for Case A (S0-A) & Case B (S0-B + emergency + retry)."""
    artifact_dir = _resolve_artifact_dir()
    api_port = _find_free_port()
    web_port = _find_free_port()

    env_api = os.environ.copy()
    env_api.pop("DEEPSEEK_API_KEY", None)
    env_api["LLM_BASE_URL"] = "http://127.0.0.1:19999/v1"
    env_api["TEI_BASE_URL"] = "http://127.0.0.1:19998"

    api_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(api_port),
        ],
        cwd=str(REPO_ROOT),
        env=env_api,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    env_web = os.environ.copy()
    env_web["VITE_API_PROXY_TARGET"] = f"http://127.0.0.1:{api_port}"
    web_proc = subprocess.Popen(
        [
            "npm",
            "run",
            "dev",
            "--",
            "--host",
            "127.0.0.1",
            "--port",
            str(web_port),
            "--strictPort",
        ],
        cwd=str(REPO_ROOT / "web"),
        env=env_web,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    try:
        _wait_http_ok(f"http://127.0.0.1:{api_port}/health", timeout_s=25.0)
        _wait_http_ok(f"http://127.0.0.1:{web_port}/login", timeout_s=25.0)

        env_pw = os.environ.copy()
        env_pw["E2E_BASE_URL"] = f"http://127.0.0.1:{web_port}"
        env_pw["E2E_ARTIFACT_DIR"] = str(artifact_dir)

        proc = subprocess.run(
            ["node", str(REPO_ROOT / "tests" / "wave02" / "browser_e2e.mjs")],
            cwd=str(REPO_ROOT),
            env=env_pw,
            capture_output=True,
            text=True,
            timeout=240,
            check=False,
        )
        if proc.returncode != 0:
            raise AssertionError(
                f"Browser E2E failed (exit={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )
        summary = json.loads(proc.stdout.strip().splitlines()[-1])
        assert summary["status"] == "ok"
        assert len(list(artifact_dir.glob("*.png"))) >= 9

        # P2-01: Verify Case A browser-downloaded PDF belongs to Case A with 4 sections, 8 cells, 272 p1/2/4
        case_a_pdf = artifact_dir / "case_a.pdf"
        assert case_a_pdf.is_file()
        case_a_pages, case_a_text = _extract_pdf_text(case_a_pdf)
        assert len(case_a_pages) >= 2
        assert f"事项 #{summary['case_a_id']}" in case_a_text
        for required in (
            "仅历史记录",
            "一、历史事实回放",
            "二、风险与缺证判断",
            "三、依据条文定位",
            "四、建议与免责边界",
            "K9",
            "AD9",
            "W9",
            "AO9",
            "H9",
            "AH9",
            "AF9",
            "C9",
            "第 1 页",
            "第 2 页",
            "第 4 页",
            "4.5.1",
            "4.5.3",
        ):
            assert required in case_a_text, f"Missing '{required}' in Case A browser PDF"
        assert "紧急避险" not in case_a_pages[0]

        # Verify Case B browser-downloaded PDFs
        case_b_rev1 = artifact_dir / "case_b_rev1.pdf"
        case_b_rev2 = artifact_dir / "case_b_rev2_emergency.pdf"
        assert case_b_rev1.is_file() and case_b_rev2.is_file()
        rev1_pages, rev1_text = _extract_pdf_text(case_b_rev1)
        rev2_pages, rev2_text = _extract_pdf_text(case_b_rev2)
        assert f"事项 #{summary['case_b_id']}" in rev1_text
        assert f"事项 #{summary['case_b_id']}" in rev2_text
        assert "紧急避险" not in rev1_pages[0]
        assert "紧急避险" in rev2_pages[0]
    finally:
        for p in (web_proc, api_proc):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()

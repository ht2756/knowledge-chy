"""Render S3 report_json into DOCX via docxtpl and PDF via headless LibreOffice."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from copy import deepcopy
from pathlib import Path
from typing import Any

from docxtpl import DocxTemplate
from pypdf import PdfReader

TEMPLATES_DIR = Path(__file__).resolve().parents[2] / "templates" / "report"
DEFAULT_TEMPLATE_PATH = TEMPLATES_DIR / "s3_repair_fund_v1.docx"
TEMPLATE_PATHS: dict[str, Path] = {
    "s3_repair_fund_v1": TEMPLATES_DIR / "s3_repair_fund_v1.docx",
    "s7_multitrack_v1": TEMPLATES_DIR / "s7_multitrack_v1.docx",
}
DEFAULT_DISCLAIMER = "辅助分析，未经专业鉴定，需现场复核"
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


class ReportRenderError(RuntimeError):
    """Raised when DOCX rendering, LibreOffice conversion, or PDF validation fails."""


def resolve_template_path(template_version: str | None) -> Path:
    """Resolve an authorized template path strictly from TEMPLATE_PATHS without fallback."""
    if not template_version or str(template_version) not in TEMPLATE_PATHS:
        raise ReportRenderError(f"Unsupported template_version: {template_version}")
    return TEMPLATE_PATHS[str(template_version)]


def _validate_relative_path(output_dir: Path, rel_path: str | Path) -> Path:
    """Resolve a relative artifact path safely within output_dir."""
    rel = Path(rel_path)
    if rel.is_absolute():
        raise ReportRenderError(f"Output path must be relative, got absolute path: {rel_path}")
    resolved_root = output_dir.resolve()
    resolved_target = (resolved_root / rel).resolve()
    try:
        resolved_target.relative_to(resolved_root)
    except ValueError as exc:
        raise ReportRenderError(f"Output path escapes output_dir: {rel_path}") from exc
    return resolved_target


def _normalize_report_context(report_json: dict[str, Any]) -> dict[str, Any]:
    """Build a safe docxtpl context from frozen report_json without mutating input."""
    if not isinstance(report_json, dict):
        raise ReportRenderError("report_json must be a JSON object")

    ctx = deepcopy(report_json)
    ctx.setdefault("building_alias", "试点楼幢")
    ctx.setdefault("track", "repair_fund")
    ctx.setdefault("track_label", "住宅专项维修资金（repair_fund）")
    ctx.setdefault("selected_editions", ["京建发〔2010〕272号"])
    ctx.setdefault("case_id", "")
    ctx.setdefault("revision_no", 1)
    ctx.setdefault("generated_at", "")
    ctx["review_status"] = ctx.get("review_status") or "unreviewed"
    ctx["disclaimer"] = ctx.get("disclaimer") or DEFAULT_DISCLAIMER
    ctx["emergency_active"] = bool(ctx.get("emergency_active", False))
    ctx["emergency_warning"] = str(ctx.get("emergency_warning") or "")
    ctx.setdefault("facts_summary", [])

    is_s7 = (
        ctx.get("template_version") == "s7_multitrack_v1"
        or ctx.get("schema_version") == "s7-multitrack-v1"
    )

    sections = ctx.get("sections")
    if not isinstance(sections, dict):
        sections = {}
    ctx["sections"] = sections

    if is_s7:
        ctx.setdefault("schema_version", "s7-multitrack-v1")
        ctx.setdefault("template_version", "s7_multitrack_v1")
        ctx.setdefault("fact_version", 1)
        ctx.setdefault("tracks", ["repair_fund"])
        ctx.setdefault("abolished_edition_warnings", [])

        normalized_ts: list[dict[str, Any]] = []
        for raw_ts in ctx.get("track_sections") or []:
            if not isinstance(raw_ts, dict):
                continue
            ts = dict(raw_ts)
            ts.setdefault("track", "")
            ts.setdefault("track_label", ts["track"])
            ts.setdefault("selected_editions", [])
            ts.setdefault("diagnostic_mode", "rule_only")
            ts.setdefault("backtest_status", "unverified")
            ts.setdefault("conclusion_summary", "")
            dist = ts.get("distribution")
            if isinstance(dist, dict) and dist:
                parts = []
                for k, v in dist.items():
                    if isinstance(v, (int, float)):
                        parts.append(f"{k}: {float(v):.1%}")
                    else:
                        parts.append(f"{k}: {v}")
                ts["distribution_text"] = "，".join(parts)
            else:
                ts["distribution_text"] = ""
            normalized_ts.append(ts)
        ctx["track_sections"] = normalized_ts

        cf = sections.get("current_facts") if isinstance(sections.get("current_facts"), dict) else {}
        cf.setdefault("title", "本次确认事实与缺口")
        cf.setdefault("items", [])
        sections["current_facts"] = cf

        nr = (
            sections.get("neighbor_references")
            if isinstance(sections.get("neighbor_references"), dict)
            else {}
        )
        nr.setdefault("title", "邻楼历史参考（仅作参考）")
        nr.setdefault("summary", "本次报告未引用邻楼参考案例。")
        nr.setdefault("items", [])
        sections["neighbor_references"] = nr

    hp = sections.get("history_playback") if isinstance(sections.get("history_playback"), dict) else {}
    hp.setdefault("title", "一、历史事实回放")
    hp.setdefault("summary", "")
    hp.setdefault("items", [])
    sections["history_playback"] = hp

    rg = sections.get("risk_and_gaps") if isinstance(sections.get("risk_and_gaps"), dict) else {}
    rg.setdefault("title", "二、风险与缺证判断")
    rg.setdefault("conclusions", [])
    rg.setdefault("missing_materials", [])
    rg.setdefault("boundary_notes", [])
    sections["risk_and_gaps"] = rg

    cr = sections.get("clause_references") if isinstance(sections.get("clause_references"), dict) else {}
    cr.setdefault("title", "三、依据条文定位")
    cr.setdefault("intro", "")
    cr.setdefault("items", [])
    sections["clause_references"] = cr

    rd = (
        sections.get("recommendations_and_disclaimer")
        if isinstance(sections.get("recommendations_and_disclaimer"), dict)
        else {}
    )
    rd.setdefault("title", "四、建议与免责边界")
    rd.setdefault("recommendations", [])
    rd.setdefault("disclaimer", ctx["disclaimer"])
    rd.setdefault("review_status_note", "无现场复核人确认时保持未复核状态，严禁系统或模型代签。")
    sections["recommendations_and_disclaimer"] = rd

    return ctx


def _sha256_file(path: Path) -> str:
    """Compute hex SHA-256 of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_pdf(pdf_path: Path) -> int:
    """Validate PDF exists, has %PDF header, >=1 page, and extractable CJK text."""
    if not pdf_path.exists() or not pdf_path.is_file():
        raise ReportRenderError(f"LibreOffice did not produce PDF file: {pdf_path.name}")
    size = pdf_path.stat().st_size
    if size <= 0:
        raise ReportRenderError("Produced PDF is empty (0 bytes)")
    with pdf_path.open("rb") as fh:
        header = fh.read(5)
    if header != b"%PDF-":
        raise ReportRenderError("Produced file does not start with %PDF- signature")

    try:
        reader = PdfReader(str(pdf_path))
    except Exception as exc:
        raise ReportRenderError(f"pypdf failed to parse produced PDF: {exc}") from exc

    page_count = len(reader.pages)
    if page_count < 1:
        raise ReportRenderError("Produced PDF has 0 pages")

    extracted_parts = [(page.extract_text() or "").strip() for page in reader.pages]
    combined_text = "\n".join(part for part in extracted_parts if part)
    if not combined_text:
        raise ReportRenderError("Produced PDF contains no extractable text")
    if not _CJK_RE.search(combined_text):
        raise ReportRenderError("Produced PDF extractable text contains no CJK characters")

    return page_count


def _atomic_publish(src: Path, dest: Path) -> None:
    """Atomically write src bytes to dest using temp file + fsync + os.replace."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(dest.parent),
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_fh:
            tmp_path = Path(tmp_fh.name)
            with src.open("rb") as src_fh:
                shutil.copyfileobj(src_fh, tmp_fh)
            tmp_fh.flush()
            os.fsync(tmp_fh.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def render_report_pdf(
    report_json: dict[str, Any],
    output_dir: str | Path,
    rel_docx_path: str | Path,
    rel_pdf_path: str | Path,
    *,
    template_path: str | Path | None = None,
    job_id: int | str | None = None,
    timeout_seconds: int = 60,
) -> tuple[str, str, int]:
    """Render DOCX and PDF into temp dir, validate PDF, publish atomically.

    Returns:
        Tuple of ``(docx_sha256, pdf_sha256, page_count)``.
    """
    out_root = Path(output_dir)
    dest_docx = _validate_relative_path(out_root, rel_docx_path)
    dest_pdf = _validate_relative_path(out_root, rel_pdf_path)

    if template_path is not None:
        tpl_path = Path(template_path)
    elif isinstance(report_json, dict) and report_json.get("template_version"):
        tpl_path = resolve_template_path(str(report_json["template_version"]))
    else:
        tpl_path = DEFAULT_TEMPLATE_PATH
    if not tpl_path.exists():
        raise ReportRenderError(f"Report template not found: {tpl_path}")

    context = _normalize_report_context(report_json)
    job_tag = str(job_id) if job_id is not None else uuid.uuid4().hex[:12]
    lo_profile_dir = Path(f"/tmp/lo_profile_{job_tag}")

    with tempfile.TemporaryDirectory(prefix=f"report_render_{job_tag}_") as tmp_str:
        tmp_dir = Path(tmp_str)
        tmp_docx = tmp_dir / "report.docx"
        tmp_pdf = tmp_dir / "report.pdf"

        try:
            doc = DocxTemplate(str(tpl_path))
            doc.render(context)
            doc.save(str(tmp_docx))
        except Exception as exc:
            raise ReportRenderError(f"docxtpl rendering failed: {exc}") from exc

        if not tmp_docx.exists() or tmp_docx.stat().st_size == 0:
            raise ReportRenderError("Rendered DOCX file is missing or empty")

        docx_sha256 = _sha256_file(tmp_docx)

        shutil.rmtree(lo_profile_dir, ignore_errors=True)
        lo_profile_dir.mkdir(parents=True, exist_ok=True)

        cmd = [
            "soffice",
            "--headless",
            "--norestore",
            f"-env:UserInstallation=file://{lo_profile_dir}",
            "--convert-to",
            "pdf",
            "--outdir",
            str(tmp_dir),
            str(tmp_docx),
        ]
        env = os.environ.copy()
        env["HOME"] = str(tmp_dir)
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
                env=env,
            )
        except subprocess.TimeoutExpired as exc:
            raise ReportRenderError(
                f"LibreOffice conversion timed out after {timeout_seconds}s"
            ) from exc
        except FileNotFoundError as exc:
            raise ReportRenderError("soffice binary not found in PATH") from exc
        finally:
            shutil.rmtree(lo_profile_dir, ignore_errors=True)

        if proc.returncode != 0:
            stderr = (proc.stderr or proc.stdout or "").strip()
            raise ReportRenderError(
                f"LibreOffice exited with code {proc.returncode}: {stderr[:500]}"
            )

        page_count = _validate_pdf(tmp_pdf)
        pdf_sha256 = _sha256_file(tmp_pdf)

        _atomic_publish(tmp_docx, dest_docx)
        _atomic_publish(tmp_pdf, dest_pdf)

    return docx_sha256, pdf_sha256, page_count

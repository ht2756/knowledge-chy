"""PostgreSQL polling worker that renders frozen S3 reports to DOCX and PDF."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import tempfile
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from app.services.report_renderer import ReportRenderError, render_report_pdf

logger = logging.getLogger("report_worker")

TEMPLATES_DIR = Path(__file__).resolve().parents[2] / "templates" / "report"
SUPPORTED_TEMPLATES: dict[str, Path] = {
    "s3_repair_fund_v1": TEMPLATES_DIR / "s3_repair_fund_v1.docx",
    "s7_multitrack_v1": TEMPLATES_DIR / "s7_multitrack_v1.docx",
}

_STOP_REQUESTED = False


def _handle_signal(signum: int, _frame: Any) -> None:
    global _STOP_REQUESTED
    logger.info("Received signal %s; shutting down after current job.", signum)
    _STOP_REQUESTED = True


def resolve_database_url() -> str:
    """Resolve SQLAlchemy database URL from environment (loading .env without override)."""
    load_dotenv(override=False)
    url = os.environ.get("DATABASE_URL")
    if not url:
        user = os.environ.get("POSTGRES_USER", "house_safety")
        password = os.environ.get("POSTGRES_PASSWORD", "house_safety_dev")
        host = os.environ.get("POSTGRES_HOST", "localhost")
        port = os.environ.get("POSTGRES_PORT", "5432")
        db = os.environ.get("POSTGRES_DB", "house_safety_kb")
        url = f"postgresql+psycopg://{user}:{password}@{host}:{port}/{db}"
    return url


def resolve_output_dir() -> Path:
    """Resolve report output root directory from REPORT_OUTPUT_DIR."""
    load_dotenv(override=False)
    return Path(os.environ.get("REPORT_OUTPUT_DIR", "./data/reports"))


def _resolve_template_path(template_version: str | None) -> Path:
    if not template_version or str(template_version) not in SUPPORTED_TEMPLATES:
        raise ReportRenderError(f"Unsupported template_version: {template_version}")
    return SUPPORTED_TEMPLATES[str(template_version)]


def resolve_stale_after_seconds(timeout_seconds: int, stale_after_seconds: int | None) -> int:
    """Resolve stale rendering timeout in seconds from arg or REPORT_JOB_STALE_SECONDS."""
    if stale_after_seconds is not None:
        return max(int(stale_after_seconds), 0)
    default_stale = max(int(timeout_seconds) + 30, 90)
    raw = os.environ.get("REPORT_JOB_STALE_SECONDS")
    if raw is None or not raw.strip():
        return default_stale
    return max(int(raw), 0)


def process_next_job(
    engine: Engine,
    output_dir: Path,
    *,
    timeout_seconds: int = 60,
    stale_after_seconds: int | None = None,
) -> bool:
    """Claim and process one pending or stale-rendering report_render_job.

    Returns True if a job was claimed (whether it succeeded or failed), False if queue was empty.
    """
    claimed: dict[str, Any] | None = None
    stale_secs = resolve_stale_after_seconds(timeout_seconds, stale_after_seconds)

    with engine.begin() as conn:
        row = conn.execute(
            text(
                """
                SELECT j.job_id,
                       j.revision_id,
                       j.status AS previous_job_status,
                       r.case_id,
                       r.revision_no,
                       r.template_version,
                       r.report_json,
                       r.docx_path,
                       r.pdf_path,
                       r.pdf_sha256 AS existing_pdf_sha256,
                       r.status AS revision_status
                FROM report_render_job j
                JOIN report_revision r ON r.revision_id = j.revision_id
                WHERE j.status = 'pending'
                   OR (
                       j.status = 'rendering'
                       AND j.updated_at < now() - make_interval(secs => :stale_after_seconds)
                   )
                ORDER BY (j.status != 'pending') ASC, j.job_id ASC
                LIMIT 1
                FOR UPDATE OF j SKIP LOCKED
                """
            ),
            {"stale_after_seconds": stale_secs},
        ).mappings().first()

        if row is None:
            return False

        claimed = dict(row)
        attempt = conn.execute(
            text(
                """
                UPDATE report_render_job
                SET status = 'rendering',
                    attempt_count = attempt_count + 1,
                    updated_at = now()
                WHERE job_id = :job_id
                RETURNING attempt_count
                """
            ),
            {"job_id": claimed["job_id"]},
        ).scalar_one()
        if claimed.get("previous_job_status") == "rendering":
            logger.warning(
                "Reclaiming stale rendering job_id=%s revision_id=%s (stale_after_seconds=%s)",
                claimed["job_id"],
                claimed["revision_id"],
                stale_secs,
            )

    job_id = claimed["job_id"]
    revision_id = claimed["revision_id"]
    case_id = claimed["case_id"]
    revision_no = claimed["revision_no"]

    rel_docx_path = claimed.get("docx_path") or f"case_{case_id}/rev_{revision_no}.docx"
    rel_pdf_path = claimed.get("pdf_path") or f"case_{case_id}/rev_{revision_no}.pdf"
    staging = None

    try:
        if claimed.get("revision_status") != "frozen":
            raise ReportRenderError(
                f"Refusing to render revision {revision_id} with status={claimed.get('revision_status')}"
            )

        dest_pdf = (output_dir / rel_pdf_path).resolve()
        if claimed.get("existing_pdf_sha256") and dest_pdf.exists():
            raise ReportRenderError(
                f"Refusing to overwrite existing frozen PDF for revision {revision_id}"
            )

        template_path = _resolve_template_path(claimed.get("template_version"))
        report_json = claimed["report_json"]
        if isinstance(report_json, str):
            report_json = json.loads(report_json)
        if (
            isinstance(report_json, dict)
            and report_json.get("template_version")
            and str(report_json["template_version"]) != str(claimed.get("template_version"))
        ):
            raise ReportRenderError(
                f"Template mismatch between revision ({claimed.get('template_version')}) and report_json ({report_json.get('template_version')})"
            )
        output_dir.mkdir(parents=True, exist_ok=True)
        staging = tempfile.TemporaryDirectory(dir=output_dir, prefix='.render-')
        docx_sha256, pdf_sha256, page_count = render_report_pdf(
            report_json=report_json,
            output_dir=Path(staging.name),
            rel_docx_path=rel_docx_path,
            rel_pdf_path=rel_pdf_path,
            template_path=template_path,
            job_id=f'{job_id}_{attempt}',
            timeout_seconds=timeout_seconds,
        )

        with engine.begin() as conn:
            case_row = conn.execute(
                text(
                    """
                    SELECT case_id, status, fact_version
                    FROM assessment_case
                    WHERE case_id = :case_id
                    FOR UPDATE
                    """
                ),
                {"case_id": case_id},
            ).mappings().first()

            owner = conn.scalar(
                text(
                    """
                    SELECT job_id FROM report_render_job
                    WHERE job_id = :job AND attempt_count = :attempt AND status = 'rendering'
                    FOR UPDATE
                    """
                ),
                {"job": job_id, "attempt": attempt},
            )
            if owner is None:
                return True

            rev_row = conn.execute(
                text(
                    """
                    SELECT revision_id, status, fact_version, pdf_sha256
                    FROM report_revision
                    WHERE revision_id = :revision_id
                    FOR UPDATE
                    """
                ),
                {"revision_id": revision_id},
            ).mappings().first()
            if rev_row is None or str(rev_row["status"]) != "frozen":
                raise ReportRenderError(
                    f"Refusing to finalize non-frozen revision {revision_id}"
                )
            if rev_row.get("pdf_sha256"):
                raise ReportRenderError(
                    f"Refusing to overwrite already finalized PDF for revision {revision_id}"
                )

            for relative in (rel_docx_path, rel_pdf_path):
                destination = output_dir / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                os.replace(Path(staging.name) / relative, destination)
            conn.execute(
                text(
                    """
                    UPDATE report_revision
                    SET docx_path = :docx_path,
                        pdf_path = :pdf_path,
                        pdf_sha256 = :pdf_sha256
                    WHERE revision_id = :revision_id
                    """
                ),
                {
                    "revision_id": revision_id,
                    "docx_path": rel_docx_path,
                    "pdf_path": rel_pdf_path,
                    "pdf_sha256": pdf_sha256,
                },
            )
            conn.execute(
                text(
                    """
                    UPDATE report_render_job
                    SET status = 'ready',
                        docx_sha256 = :docx_sha256,
                        pdf_sha256 = :pdf_sha256,
                        error_message = NULL,
                        updated_at = now()
                    WHERE job_id = :job_id
                    """
                ),
                {
                    "job_id": job_id,
                    "docx_sha256": docx_sha256,
                    "pdf_sha256": pdf_sha256,
                },
            )

            if case_row is not None and str(case_row["status"]) == "report_ready":
                latest_rev_id = conn.scalar(
                    text(
                        """
                        SELECT revision_id
                        FROM report_revision
                        WHERE case_id = :case_id
                          AND status = 'frozen'
                        ORDER BY revision_no DESC
                        LIMIT 1
                        """
                    ),
                    {"case_id": case_id},
                )
                already_exported = conn.scalar(
                    text(
                        """
                        SELECT 1
                        FROM case_event
                        WHERE case_id = :case_id
                          AND to_status = 'exported'
                          AND detail->>'revision_id' = :rev_id_str
                        LIMIT 1
                        """
                    ),
                    {"case_id": case_id, "rev_id_str": str(revision_id)},
                )
                if (
                    int(rev_row["fact_version"]) == int(case_row["fact_version"])
                    and latest_rev_id is not None
                    and int(latest_rev_id) == int(revision_id)
                    and not already_exported
                ):
                    updated = conn.execute(
                        text(
                            """
                            UPDATE assessment_case
                            SET status = 'exported',
                                updated_at = now()
                            WHERE case_id = :case_id
                              AND status = 'report_ready'
                              AND fact_version = :fact_version
                            RETURNING case_id
                            """
                        ),
                        {
                            "case_id": case_id,
                            "fact_version": int(rev_row["fact_version"]),
                        },
                    ).first()
                    if updated is not None:
                        conn.execute(
                            text(
                                """
                                INSERT INTO case_event (case_id, from_status, to_status, actor, detail)
                                VALUES (:case_id, 'report_ready', 'exported', 'report_worker', CAST(:detail AS JSONB))
                                """
                            ),
                            {
                                "case_id": case_id,
                                "detail": json.dumps(
                                    {
                                        "revision_id": revision_id,
                                        "revision_no": revision_no,
                                        "fact_version": int(rev_row["fact_version"]),
                                        "job_id": job_id,
                                        "pdf_sha256": pdf_sha256,
                                    },
                                    ensure_ascii=False,
                                ),
                            },
                        )

        logger.info(
            "job_id=%s revision_id=%s ready pages=%s pdf_sha256=%s",
            job_id,
            revision_id,
            page_count,
            pdf_sha256[:12],
        )
    except Exception as exc:
        err_msg = str(exc)[:2000]
        logger.error("job_id=%s revision_id=%s failed: %s", job_id, revision_id, err_msg)
        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE report_render_job
                    SET status = 'failed',
                        error_message = :error_message,
                        updated_at = now()
                    WHERE job_id = :job_id AND attempt_count = :attempt AND status = 'rendering'
                    """
                ),
                {"job_id": job_id, "attempt": attempt, "error_message": err_msg},
            )
    finally:
        if staging is not None:
            staging.cleanup()

    return True


def run_worker(
    *,
    once: bool = False,
    poll_interval: float = 1.0,
    timeout_seconds: int = 60,
    stale_after_seconds: int | None = None,
    database_url: str | None = None,
    output_dir: Path | None = None,
) -> int:
    """Run the report render worker in --once or continuous polling mode."""
    db_url = database_url or resolve_database_url()
    out_dir = output_dir or resolve_output_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    stale_secs = resolve_stale_after_seconds(timeout_seconds, stale_after_seconds)

    engine = create_engine(db_url, pool_pre_ping=True, future=True)
    logger.info(
        "report_worker started (once=%s, output_dir=%s, stale_after_seconds=%s)",
        once,
        out_dir,
        stale_secs,
    )

    try:
        if once:
            process_next_job(
                engine,
                out_dir,
                timeout_seconds=timeout_seconds,
                stale_after_seconds=stale_secs,
            )
            return 0

        while not _STOP_REQUESTED:
            try:
                worked = process_next_job(
                    engine,
                    out_dir,
                    timeout_seconds=timeout_seconds,
                    stale_after_seconds=stale_secs,
                )
            except Exception:
                logger.exception("Unexpected error during poll iteration")
                worked = False

            if not worked and not _STOP_REQUESTED:
                time.sleep(poll_interval)
    finally:
        engine.dispose()

    return 0


def main() -> int:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(description="Wave-02 S3 LibreOffice report worker")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Claim and process at most one pending or stale rendering job, then exit.",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=float(os.environ.get("REPORT_POLL_INTERVAL", "1.0")),
        help="Seconds to sleep between empty polls in daemon mode (default: 1.0).",
    )
    parser.add_argument(
        "--render-timeout",
        type=int,
        default=int(os.environ.get("REPORT_RENDER_TIMEOUT", "60")),
        help="LibreOffice conversion timeout in seconds (default: 60).",
    )
    parser.add_argument(
        "--stale-after",
        type=int,
        default=None,
        help="Seconds after which a 'rendering' job is reclaimed as stale.",
    )
    args = parser.parse_args()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
    return run_worker(
        once=args.once,
        poll_interval=args.poll_interval,
        timeout_seconds=args.render_timeout,
        stale_after_seconds=args.stale_after,
    )


if __name__ == "__main__":
    raise SystemExit(main())
